"""CLI HTTP client; original project directories are never modified."""

import json
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx

from sandboxcoder.workspace import import_directory, validate_files


class ProductClient:
    def __init__(self, url="http://127.0.0.1:58100", *, transport=None):
        self.http = httpx.Client(base_url=url, timeout=30, transport=transport, trust_env=False)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.http.close()

    def request(self, method, path, **kwargs):
        response = self.http.request(method, path, **kwargs)
        if response.is_error:
            try:
                detail = response.json().get("detail", response.reason_phrase)
            except ValueError:
                detail = response.reason_phrase
            raise RuntimeError(f"HTTP {response.status_code}: {detail}")
        return response.json()

    def import_project(self, directory, name=None, test_command=""):
        files, skipped = import_directory(directory)
        project = self.request(
            "POST",
            "/api/projects",
            json={
                "name": name or Path(directory).resolve().name,
                "files": files,
                "test_command": test_command,
            },
        )
        return project, skipped

    def export_project(self, project_id, destination):
        project = self.request("GET", f"/api/projects/{project_id}")
        files = validate_files(project["files"])
        root = Path(destination)
        root.mkdir(parents=True, exist_ok=False)
        for path, content in files.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("x", encoding="utf-8", newline="") as stream:
                stream.write(content)
        return root

    def turn(self, session_id, content, mode="code"):
        task = self.request(
            "POST",
            f"/api/sessions/{session_id}/messages",
            json={"content": content, "mode": mode},
            headers={"Idempotency-Key": str(uuid4())},
        )
        cursor = 0
        try:
            while True:
                events = self.request(
                    "GET", f"/api/tasks/{task['id']}/events", params={"after": cursor}
                )
                for event in events:
                    cursor = event["id"]
                    payload = event["payload"]
                    if event["kind"] == "assistant.progress":
                        print(payload["text"], file=sys.stderr)
                    elif event["kind"] == "tool.started":
                        print("→ " + payload["tool"], file=sys.stderr)
                    elif event["kind"] in {"tool.output", "verification.output"}:
                        print(payload.get("text", ""), end="", file=sys.stderr)
                task = self.request("GET", f"/api/tasks/{task['id']}")
                if task["status"] in {"succeeded", "failed", "cancelled"}:
                    session = self.request("GET", f"/api/sessions/{session_id}")
                    answer = next(
                        (
                            m["content"]
                            for m in reversed(session["messages"])
                            if m["task_id"] == task["id"] and m["role"] == "assistant"
                        ),
                        "",
                    )
                    print(answer or task.get("error") or task["status"])
                    return task
                time.sleep(0.4)
        except KeyboardInterrupt:
            self.request("POST", f"/api/tasks/{task['id']}/cancel")
            print("\n已请求停止；服务端清理沙箱后结束本轮。", file=sys.stderr)
            return {"status": "cancelled"}


def run_client(args):
    with ProductClient(args.url) as client:
        if args.command == "projects":
            for project in client.request("GET", "/api/projects"):
                print(f"{project['id']}  r{project['revision']}  {project['name']}")
        elif args.command == "import":
            project, skipped = client.import_project(args.directory, args.name, args.test_command)
            print(
                json.dumps(
                    {"project_id": project["id"], "name": project["name"], "skipped": skipped},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        elif args.command == "export":
            print(client.export_project(args.project, args.destination))
        elif args.command == "chat":
            if args.session:
                session = client.request("GET", f"/api/sessions/{args.session}")
                if args.project and session["project_id"] != args.project:
                    raise ValueError("Session belongs to another project")
            elif args.project:
                session = client.request("POST", f"/api/projects/{args.project}/sessions", json={})
            else:
                raise ValueError("chat requires --project or --session")
            print("Session: " + session["id"], file=sys.stderr)
            mode = args.mode
            if args.message:
                task = client.turn(session["id"], args.message, mode)
                if task["status"] != "succeeded":
                    raise SystemExit(1)
                return
            print("输入需求；/plan、/code 切换模式，/exit 退出，Ctrl+C 停止当前执行。")
            while True:
                try:
                    prompt = input(f"{mode}> ").strip()
                except (EOFError, KeyboardInterrupt):
                    break
                if prompt == "/exit":
                    break
                if prompt in {"/plan", "/code"}:
                    mode = prompt[1:]
                elif prompt:
                    try:
                        client.turn(session["id"], prompt, mode)
                    except RuntimeError as exc:
                        print(str(exc), file=sys.stderr)
