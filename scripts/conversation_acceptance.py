"""Opt-in real HTTP/model/Docker acceptance, no model or execution mocks."""

import argparse
import json
import time
from pathlib import Path

import httpx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:58102")
    parser.add_argument("--output", default=".data/conversation-acceptance.json")
    args = parser.parse_args()
    report = {"kind": "real_provider_http_docker", "started_at": time.time(), "turns": []}
    with httpx.Client(base_url=args.url, timeout=30, trust_env=False) as client:

        def request(method, url, **kwargs):
            response = client.request(method, url, **kwargs)
            response.raise_for_status()
            return response.json()

        project = request(
            "POST",
            "/api/projects",
            json={
                "name": "真实多轮验收 · 文本统计",
                "test_command": "python -m unittest discover -s tests -v",
            },
        )
        session = request(
            "POST",
            f"/api/projects/{project['id']}/sessions",
            json={"title": "从创建到修改、Plan与取消"},
        )
        report.update(project_id=project["id"], session_id=session["id"])

        def turn(content, mode="code"):
            task = request(
                "POST",
                f"/api/sessions/{session['id']}/messages",
                json={"content": content, "mode": mode},
            )
            print("Started", task["id"], mode, flush=True)
            deadline = time.monotonic() + 660
            cursor = 0
            while True:
                task = request("GET", f"/api/tasks/{task['id']}")
                events = request("GET", f"/api/tasks/{task['id']}/events", params={"after": cursor})
                for event in events:
                    cursor = event["id"]
                    if event["kind"] in {
                        "status",
                        "tool.started",
                        "model.call",
                        "verification.finished",
                    }:
                        print(
                            event["kind"],
                            json.dumps(event["payload"], ensure_ascii=False)[:250],
                            flush=True,
                        )
                if task["status"] in {"succeeded", "failed", "cancelled"}:
                    break
                assert time.monotonic() < deadline, "Turn timeout"
                time.sleep(0.5)
            report["turns"].append(task)
            Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2))
            assert task["status"] == "succeeded", task.get("error")
            assert task["cleanup_status"] == "clean"
            assert task["result"]["agent"]["api_calls"] > 0
            return task

        first = turn(
            "创建一个纯 Python 标准库项目。textstats.py 中实现 summarize(text)，返回字典 chars（原始字符串长度）、words（按空白分隔词数）、lines（splitlines 的行数）。cli.py 使用 argparse 接受一个位置参数 text 并输出 JSON。tests/test_textstats.py 用 unittest 测试普通文本、空字符串和多行文本，至少3个测试。加中文 README.md。不要引入第三方包。完成文件后实际运行测试并说明结果。以后对这个项目的说明统一叫它“松果统计器”，记住这个约定。"
        )
        assert first["result"]["verification"]["status"] == "passed"
        snapshot = request("GET", f"/api/projects/{project['id']}")
        assert {"textstats.py", "cli.py", "README.md", "tests/test_textstats.py"} <= snapshot[
            "files"
        ].keys()
        second = turn(
            "继续修改这个项目：summarize 新增 nonempty_lines 字段，表示 strip 后非空的行数。保持之前的三个字段不变，新增含空白行的 unittest 用例，更新 README，并执行测试。最后沿用上一轮约定的项目称呼。"
        )
        assert second["result"]["verification"]["status"] == "passed"
        snapshot = request("GET", f"/api/projects/{project['id']}")
        assert "nonempty_lines" in snapshot["files"]["textstats.py"]
        assert "松果" in second["result"]["agent"]["reply"]
        before = snapshot["revision"]
        third = turn(
            "先不要改代码。查看当前代码，说明如果增加 JSON 文件批处理入口应该改哪些文件、如何测试。沿用我们约定的称呼。",
            "plan",
        )
        assert request("GET", f"/api/projects/{project['id']}")["revision"] == before
        assert third["result"]["changes"] == []
        plan_events = request("GET", f"/api/tasks/{third['id']}/events")
        assert any(
            e["kind"] == "tool.finished"
            and e["payload"].get("tool") == "read_file"
            and e["payload"].get("output")
            for e in plan_events
        ), "Plan must actually read project code"
        # Cancel an actual running provider/tool turn and prove revision rollback.
        task = request(
            "POST",
            f"/api/sessions/{session['id']}/messages",
            json={
                "content": "读取当前项目，然后新建 cancelled.txt，内容是临时草稿；接着执行 sleep 30，再回答。"
            },
        )
        deadline = time.monotonic() + 90
        while True:
            events = request("GET", f"/api/tasks/{task['id']}/events")
            if any(
                e["kind"] == "tool.finished"
                and e["payload"].get("tool") == "write_file"
                and e["payload"].get("returncode") == 0
                for e in events
            ):
                break
            current = request("GET", f"/api/tasks/{task['id']}")
            assert current["status"] not in {"failed", "succeeded", "cancelled"}, current
            assert time.monotonic() < deadline
            time.sleep(0.1)
        request("POST", f"/api/tasks/{task['id']}/cancel")
        while True:
            final = request("GET", f"/api/tasks/{task['id']}")
            if final["status"] in {"cancelled", "failed"}:
                break
            assert time.monotonic() < deadline
            time.sleep(0.1)
        assert final["status"] == "cancelled", final
        assert final["cleanup_status"] == "clean"
        assert request("GET", f"/api/projects/{project['id']}")["revision"] == before
        report["cancel"] = final
        report["passed"] = True
        report["completed_at"] = time.time()
        Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(
            json.dumps(
                {
                    "passed": True,
                    "project_id": project["id"],
                    "session_id": session["id"],
                    "real_api_calls": sum(
                        t["result"]["agent"]["api_calls"] for t in report["turns"]
                    ),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
