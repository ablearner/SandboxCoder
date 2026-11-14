"""Structured coding tools; all mutations and command execution stay in Docker."""

import json
import shlex

from minisweagent.exceptions import Submitted

from sandboxcoder.project_runtime import export_tree
from sandboxcoder.workspace import MAX_FILE_BYTES, excluded_path, valid_path

READ_TOOLS = {"list_files", "read_file", "search"}
WRITE_TOOLS = {"write_file", "edit_file", "delete_file", "shell"}


class ChatEnvironment:
    def __init__(self, sandbox, mode, event):
        self.sandbox, self.mode, self.event = sandbox, mode, event

    def execute(self, action, cwd=""):
        if "answer" in action:
            raise Submitted(
                {
                    "role": "exit",
                    "content": action["answer"],
                    "extra": {"exit_status": "Submitted", "submission": action["answer"]},
                }
            )
        name = action["tool"]
        if action.get("message"):
            self.event("assistant.progress", {"text": action["message"]})
        safe_input = {
            k: v for k, v in action.items() if k not in {"content", "old", "new", "message"}
        }
        self.event("tool.started", {"tool": name, "input": safe_input})
        if self.mode == "plan" and name not in READ_TOOLS:
            result = {
                "error": "Plan mode only allows list_files, read_file and search. Explain changes without executing them."
            }
        else:
            try:
                result = self._execute(name, action)
            except (ValueError, KeyError) as exc:
                result = {"error": str(exc)[:500]}
        self.event("tool.finished", {"tool": name, **result})
        return result

    def _execute(self, name, action):
        if name == "shell":
            command = action.get("command")
            if not isinstance(command, str) or not command.strip() or len(command) > 16000:
                raise ValueError("Command must be 1..16000 characters")
            return self.sandbox.run(
                command,
                on_output=lambda text: self.event("tool.output", {"tool": "shell", "text": text}),
            )
        if name in READ_TOOLS:
            prefix = action.get("path", "")
            if not isinstance(prefix, str):
                raise ValueError("Path must be a string")
            files = export_tree(self.sandbox)
            if name == "list_files":
                prefix = action.get("path", "")
                prefix = "" if prefix == "." else prefix
                if prefix:
                    valid_path(prefix.rstrip("/"))
                paths = [
                    p
                    for p in files
                    if not prefix or p.startswith(prefix.rstrip("/") + "/") or p == prefix
                ]
                return {"output": "\n".join(paths)[:24000], "file_count": len(paths)}
            if name == "search":
                query = action.get("query")
                if not isinstance(query, str) or not query or len(query) > 2000:
                    raise ValueError("Search query must be 1..2000 characters")
                prefix = action.get("path", "")
                matches = []
                for path, content in files.items():
                    if prefix and not (path == prefix or path.startswith(prefix.rstrip("/") + "/")):
                        continue
                    for number, line in enumerate(content.splitlines(), 1):
                        if query in line:
                            matches.append(f"{path}:{number}: {line[:300]}")
                            if len(matches) >= 50:
                                return {"output": "\n".join(matches), "truncated": True}
                return {"output": "\n".join(matches), "truncated": False}
            path = valid_path(action.get("path"))
            if path not in files:
                raise ValueError("File not found")
            start, end = action.get("start_line", 1), action.get("end_line", 200)
            if (
                type(start) is not int
                or type(end) is not int
                or start < 1
                or end < start
                or end - start >= 200
            ):
                raise ValueError("Read at most 200 lines, using positive line numbers")
            lines = files[path].splitlines()
            text = "\n".join(f"{n}: {line}" for n, line in enumerate(lines, 1) if start <= n <= end)
            return {
                "output": text[:24000],
                "total_lines": len(lines),
                "truncated": len(text) > 24000 or end < len(lines),
            }
        if name not in WRITE_TOOLS:
            raise ValueError("Unknown tool")
        path = valid_path(action.get("path"))
        if excluded_path(path):
            raise ValueError("Credential and generated paths cannot be edited")
        content = action.get("content", "")
        if name == "edit_file":
            files = export_tree(self.sandbox)
            if path not in files:
                raise ValueError("File not found")
            old, new = action.get("old"), action.get("new")
            if not isinstance(old, str) or not old or not isinstance(new, str):
                raise ValueError("edit_file needs a nonempty old string and a new string")
            if files[path].count(old) != 1:
                raise ValueError(
                    "old must match exactly once; read the file and use a unique block"
                )
            content = files[path].replace(old, new, 1)
        if (
            not isinstance(content, str)
            or "\x00" in content
            or len(content.encode()) > MAX_FILE_BYTES
        ):
            raise ValueError("Only bounded UTF-8 text is supported")
        # Traverse directories using descriptors and O_NOFOLLOW, then atomically replace
        # only the named file. Candidate symlinks cannot redirect these operations.
        parameters = {"path": path, "content": content, "delete": name == "delete_file"}
        program = (
            "import os,json,stat,uuid\n"
            + f"args=json.loads({json.dumps(parameters)!r})\n"
            + """
parts = args['path'].split('/')
fd = os.open('/workspace', os.O_RDONLY|os.O_DIRECTORY)
try:
    for part in parts[:-1]:
        if not args['delete']:
            try:
                os.mkdir(part, 0o755, dir_fd=fd)
            except FileExistsError:
                pass
        child = os.open(part, os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW, dir_fd=fd)
        os.close(fd)
        fd = child
    name = parts[-1]
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('Target must be a regular file')
    except FileNotFoundError:
        pass
    if args['delete']:
        os.unlink(name, dir_fd=fd)
    else:
        temp = '.sc-write-' + uuid.uuid4().hex
        target = os.open(temp, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o644, dir_fd=fd)
        with os.fdopen(target, 'w', encoding='utf-8', newline='') as stream:
            stream.write(args['content'])
        os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
    print('File deleted' if args['delete'] else 'File saved')
finally:
    os.close(fd)
"""
        )
        if len(program.encode()) > 60000:
            raise ValueError("Write is too large for one tool call; use smaller edits")
        result = self.sandbox.run("python -I -c " + shlex.quote(program), timeout=10)
        return result

    def get_template_vars(self):
        return {}

    def serialize(self):
        return {"environment": {"kind": "project_docker", "mode": self.mode, "cwd": "/workspace"}}
