"""Bounded JSONL bridge to a trusted Pi SDK process; tools execute only in Python."""

import json
import os
import select
import selectors
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from sandboxcoder.runtime import Cancelled

MAX_RECORD = 2 * 1024 * 1024
PI_ROOT = Path(__file__).resolve().parents[2]


def node_command():
    local = PI_ROOT / "node_modules/node/bin/node"
    node = str(local) if local.is_file() else shutil.which("node")
    if not node:
        raise RuntimeError("pi_runtime_missing: run npm ci in the SandboxCoder checkout")
    return [node, str(Path(__file__).parent / "pi/runner.mjs")]


def tool_schema(name, properties, required=()):
    return {
        "name": name,
        "description": name.replace("_", " ") + " in the isolated project workspace",
        "parameters": {
            "type": "object",
            "properties": {key: {"type": kind} for key, kind in properties.items()},
            "required": list(required),
            "additionalProperties": False,
        },
    }


def run_pi(
    settings, prompt, system, tools, execute, trajectory_path, event, abort, *, native_mode=None
):
    if abort():
        raise Cancelled("Task interrupted before Pi startup")
    if not settings.api_key:
        raise RuntimeError("model_key_missing")
    trajectory_path = Path(trajectory_path)
    trajectory_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    trajectory = {
        "engine": "pi-coding-agent",
        "engine_version": "1.5.2",
        "messages": [],
        "calls": [],
    }
    started, record_bytes = time.monotonic(), 0
    allowed = {tool["name"] for tool in tools}
    if native_mode is not None:
        from sandboxcoder.docker_operations import OPERATIONS

        if native_mode not in ("code", "plan"):
            raise ValueError("Invalid agent mode")
        allowed = OPERATIONS

    def check_abort():
        if abort():
            raise Cancelled("Task interrupted during Pi execution")
        if time.monotonic() - started >= settings.task_timeout:
            raise Cancelled("Task timed out during Pi execution")

    def redact(value):
        if isinstance(value, str):
            return value.replace(settings.api_key, "[redacted]")
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, dict):
            return {redact(key): redact(item) for key, item in value.items()}
        return value

    def save():
        trajectory_path.write_text(
            json.dumps(redact(trajectory), ensure_ascii=False, indent=2) + "\n"
        )

    # An empty cwd and a restricted environment also prevent accidental discovery of
    # user credentials/config. No candidate repository is mounted in this process.
    env = {
        key: os.environ[key]
        for key in ("PATH", "LANG", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS")
        if key in os.environ
    }
    env.update(PI_SKIP_VERSION_CHECK="1", NO_COLOR="1")
    process = None
    try:
        with tempfile.TemporaryDirectory(prefix="sandboxcoder-pi-") as cwd:
            process = subprocess.Popen(
                node_command(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=cwd,
                env={**env, "TMPDIR": cwd},
                start_new_session=True,
            )
            os.set_blocking(process.stdin.fileno(), False)
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ, "stdout")
                selector.register(process.stderr, selectors.EVENT_READ, "stderr")

                def send(record):
                    check_abort()
                    data = (json.dumps(record, ensure_ascii=False) + "\n").encode()
                    if len(data) > MAX_RECORD:
                        raise RuntimeError("pi_record_limit_exceeded")
                    try:
                        remaining = memoryview(data)
                        while remaining:
                            check_abort()
                            if process.poll() is not None:
                                raise RuntimeError("pi_runner_disconnected")
                            if not select.select([], [process.stdin], [], 0.1)[1]:
                                continue
                            try:
                                count = os.write(process.stdin.fileno(), remaining)
                            except BlockingIOError:
                                continue
                            remaining = remaining[count:]
                    except (BrokenPipeError, OSError):
                        raise RuntimeError("pi_runner_disconnected") from None

                send(
                    {
                        "type": "start",
                        "prompt": prompt,
                        "system": system,
                        "tools": tools,
                        "native_mode": native_mode,
                        "base_url": settings.base_url,
                        "api_key": settings.api_key,
                        "model": settings.model,
                        "step_limit": settings.step_limit,
                        "token_limit": settings.token_limit,
                    }
                )
                buffer = b""
                while True:
                    check_abort()
                    ready = selector.select(timeout=0.1)
                    if not ready and process.poll() is not None:
                        raise RuntimeError("pi_runner_exited: check Node 22.19+ and npm ci")
                    for key, _ in ready:
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        if key.data == "stderr":
                            # SDK/provider errors may contain credentials or request bodies.
                            # Consume the pipe without exposing raw diagnostics as artifacts.
                            continue
                        buffer += chunk
                        if len(buffer) > MAX_RECORD:
                            raise RuntimeError("pi_record_limit_exceeded")
                        while b"\n" in buffer:
                            line, buffer = buffer.split(b"\n", 1)
                            try:
                                record = json.loads(line)
                                kind = record["type"]
                            except (ValueError, KeyError, TypeError):
                                raise RuntimeError("pi_protocol_error") from None
                            check_abort()
                            if kind == "operation" and native_mode:
                                if record.get("name") not in allowed or not isinstance(
                                    record.get("args"), dict
                                ):
                                    raise RuntimeError("pi_operation_not_allowed")

                                def output(text, operation_id=record["id"]):
                                    send(
                                        {
                                            "type": "operation_output",
                                            "id": operation_id,
                                            "text": text,
                                        }
                                    )

                                result = execute(
                                    {**record["args"], "op": record["name"], "_on_output": output}
                                )
                                send({"type": "tool_result", "id": record["id"], "result": result})
                            elif kind == "tool" and not native_mode:
                                if record.get("name") not in allowed or not isinstance(
                                    record.get("args"), dict
                                ):
                                    raise RuntimeError("pi_tool_not_allowed")
                                result = execute({**record["args"], "tool": record["name"]})
                                send({"type": "tool_result", "id": record["id"], "result": result})
                            elif kind == "event":
                                payload = redact(record["payload"])
                                event(record["kind"], payload)
                                if record["kind"] == "model.call":
                                    trajectory["calls"].append(payload)
                            elif kind == "message":
                                record_bytes += len(line)
                                if record_bytes > 8 * 1024 * 1024:
                                    raise RuntimeError("pi_trajectory_limit_exceeded")
                                trajectory["messages"].append(redact(record["message"]))
                            elif kind == "error":
                                raise RuntimeError(redact(record.get("error", "pi_agent_failed")))
                            elif kind == "result":
                                result = redact(record["result"])
                                if result.get("exit_status") != "Submitted":
                                    raise RuntimeError("pi_invalid_result")
                                trajectory["result"] = result
                                return result
                            else:
                                raise RuntimeError("pi_protocol_error")
    finally:
        if process is not None:
            # Kill the process group even when the leader has exited; a child must
            # never outlive the owning task. The execution container is managed separately.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=3)
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()
        save()
