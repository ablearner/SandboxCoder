"""Pi operation backend: policy in Python, file/command execution in Docker."""

import base64
import json
import math
import shlex
from pathlib import Path
from uuid import uuid4

from sandboxcoder.runtime import Cancelled
from sandboxcoder.workspace import (
    EXCLUDED,
    EXCLUDED_PREFIXES,
    EXCLUDED_SUFFIXES,
    MAX_FILE_BYTES,
    excluded_path,
    valid_path,
)

OPERATIONS = {
    "read",
    "access",
    "stat",
    "exists",
    "readdir",
    "mkdir",
    "write",
    "bash",
    "grep",
    "glob",
}
READ_OPERATIONS = OPERATIONS - {"mkdir", "write", "bash"}


def workspace_path(value):
    if not isinstance(value, str):
        raise TypeError("Path must be a string")
    if value in ("", ".", "/workspace", "/workspace/"):
        return ""
    value = value.removeprefix("/workspace/")
    valid_path(value)
    if excluded_path(value):
        raise ValueError("Credential or generated paths are not allowed")
    return value


class DockerOperations:
    def __init__(self, sandbox, mode, event):
        if mode not in ("code", "plan"):
            raise ValueError("Invalid agent mode")
        self.sandbox, self.mode, self.event = sandbox, mode, event
        self.helper = Path(__file__).with_name("container_fs.py").read_text()

    def execute(self, action):
        try:
            op = action.get("op")
            if op not in OPERATIONS:
                raise ValueError("Unknown Docker operation")
            if self.mode == "plan" and op not in READ_OPERATIONS:
                raise ValueError("Plan mode only allows read operations")
            if op == "bash":
                command = action.get("command")
                if not isinstance(command, str) or not command.strip() or len(command) > 16000:
                    raise ValueError("Command must be 1..16000 characters")
                if workspace_path(action.get("cwd", "/workspace")):
                    raise ValueError("Shell must start at /workspace")
                timeout = action.get("timeout")
                maximum = self.sandbox.manager.settings.command_timeout
                if timeout is not None and (
                    type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0
                ):
                    raise ValueError("Invalid command timeout")

                def output(text):
                    self.event("tool.output", {"tool": "bash", "text": text})
                    action["_on_output"](text)

                return self.sandbox.run(
                    command, timeout=min(timeout or maximum, maximum), on_output=output
                )
            path = workspace_path(action.get("path", ""))
            payload = {"op": "stat" if op == "exists" else op, "path": path}
            if op == "write":
                content = action.get("content")
                if (
                    not isinstance(content, str)
                    or "\x00" in content
                    or len(content.encode()) > MAX_FILE_BYTES
                ):
                    raise ValueError("Only bounded UTF-8 text is supported")
                payload["content"] = content
            if op in ("grep", "glob"):
                pattern = action.get("pattern")
                if (
                    not isinstance(pattern, str)
                    or not pattern
                    or len(pattern) > 2000
                    or "\x00" in pattern
                ):
                    raise ValueError("Invalid search pattern")
                payload["pattern"] = pattern
                for field, default, maximum in (
                    ("limit", 1000 if op == "glob" else 100, 4096 if op == "glob" else 2000),
                    ("context", 0, 50),
                ):
                    value = action.get(field, default)
                    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                        raise ValueError("Invalid search " + field)
                    payload[field] = min(maximum, max(1 if field == "limit" else 0, int(value)))
                for field in ("ignoreCase", "literal"):
                    if field in action:
                        if type(action[field]) is not bool:
                            raise ValueError("Invalid search flag")
                        payload[field] = action[field]
                glob = action.get("glob")
                if glob is not None:
                    if not isinstance(glob, str) or len(glob) > 2000 or "\x00" in glob:
                        raise ValueError("Invalid search glob")
                    payload["glob"] = glob
            response = self._call(payload)
            if op == "exists":
                if response.get("error") and "No such file" in response["error"]:
                    return {"value": False}
                if "error" not in response:
                    return {"value": True}
            return response
        except Cancelled:
            self.sandbox.close()
            raise
        except (ValueError, TypeError, KeyError) as error:
            return {"error": str(error)[:1000]}

    def _call(self, payload):
        payload.update(
            policy=[sorted(EXCLUDED), EXCLUDED_PREFIXES, EXCLUDED_SUFFIXES], max_file=MAX_FILE_BYTES
        )
        encoded = json.dumps(payload, ensure_ascii=True)
        program = self.helper
        # Large writes use a bounded private staging file, never a shell-interpolated payload.
        staging = None
        try:
            if len(encoded) > 24000:
                staging = "/tmp/sc-operation-" + uuid4().hex
                for offset in range(0, len(encoded), 24000):
                    chunk = base64.b64encode(encoded[offset : offset + 24000].encode()).decode()
                    flags = (
                        "os.O_WRONLY|os.O_CREAT|os.O_EXCL"
                        if offset == 0
                        else "os.O_WRONLY|os.O_APPEND"
                    )
                    script = f"import os,base64; fd=os.open({staging!r},{flags}|os.O_NOFOLLOW,0o600); os.write(fd,base64.b64decode({chunk!r})); os.close(fd)"
                    result = self.sandbox.run("python -I -c " + shlex.quote(script), timeout=10)
                    if result["returncode"]:
                        raise RuntimeError("operation_staging_failed")
                program = (
                    "import sys,os\nwith open("
                    + repr(staging)
                    + ") as f: sys.argv.append(f.read())\nos.unlink("
                    + repr(staging)
                    + ")\n"
                    + program
                )
                command = "python -I -c " + shlex.quote(program)
            else:
                command = "python -I -c " + shlex.quote(program) + " " + shlex.quote(encoded)
            result = self.sandbox.run(command, timeout=20, output_limit=MAX_FILE_BYTES * 6 + 65536)
            if result["returncode"] or result.get("truncated"):
                raise RuntimeError("docker_operation_failed")
            return json.loads(result["output"])
        finally:
            if staging and not self.sandbox.closed:
                self.sandbox.run("rm -f -- " + shlex.quote(staging), timeout=5)
