import json
import subprocess
import time

import pytest

from sandboxcoder.agent import run_agent
from sandboxcoder.config import Settings
from sandboxcoder.pi_bridge import node_command
from sandboxcoder.runtime import Cancelled


class RecordingSandbox:
    def __init__(self):
        self.commands = []

    def run(self, command, **kwargs):
        self.commands.append(command)
        return {"output": "42\n", "returncode": 0}


def run(tmp_path, provider, sandbox=None, event=None, abort=None, **overrides):
    return run_agent(
        Settings(
            data_dir=tmp_path,
            api_key="secret-credential",
            base_url=provider.url,
            model="test-model",
            **overrides,
        ),
        sandbox or RecordingSandbox(),
        "fix source.py",
        tmp_path / "trajectory.json",
        event or (lambda *a: None),
        abort or (lambda: False),
    )


def test_pi_sdk_executes_native_tools_and_records_redacted_trajectory(tmp_path, pi_provider):
    sandbox, events = RecordingSandbox(), []
    pi_provider.replies = [
        {"tool": "shell", "args": {"command": "cat source.py"}},
        "完成\u2028中文",
    ]
    result = run(tmp_path, pi_provider, sandbox, lambda *a: events.append(a))
    assert result["engine"] == "pi-coding-agent"
    assert result["exit_status"] == "Submitted"
    assert result["api_calls"] == 2 and result["total_tokens"] == 60
    assert sandbox.commands == ["cat source.py"]
    assert any(m["role"] == "tool" for m in pi_provider.requests[1]["messages"])
    assert any(kind == "assistant.delta" for kind, _ in events)
    trajectory = (tmp_path / "trajectory.json").read_text()
    assert "secret-credential" not in trajectory
    assert json.loads(trajectory)["engine"] == "pi-coding-agent"


def test_pi_token_budget_stops_before_tool_execution(tmp_path, pi_provider):
    sandbox = RecordingSandbox()
    pi_provider.replies = [{"tool": "shell", "args": {"command": "touch forbidden"}}]
    with pytest.raises(RuntimeError, match="model_token_budget_exceeded"):
        run(tmp_path, pi_provider, sandbox, token_limit=25)
    assert sandbox.commands == []
    assert len(pi_provider.requests) == 1


def test_pi_step_budget_bounds_model_calls(tmp_path, pi_provider):
    pi_provider.replies = [{"tool": "shell", "args": {"command": "true"}}] * 3
    with pytest.raises(RuntimeError, match="agent_step_limit_exceeded"):
        run(tmp_path, pi_provider, step_limit=1)
    assert len(pi_provider.requests) == 1


def test_pi_cancel_interrupts_pending_http(tmp_path, pi_provider):
    pi_provider.delay = 5
    started = time.monotonic()
    with pytest.raises(Cancelled):
        run(tmp_path, pi_provider, abort=pi_provider.called.is_set)
    assert time.monotonic() - started < 4


def test_pi_provider_error_fails_without_leaking_key(tmp_path, pi_provider):
    pi_provider.status = 401
    with pytest.raises(RuntimeError) as error:
        run(tmp_path, pi_provider)
    assert len(pi_provider.requests) == 1
    assert "secret-credential" not in str(error.value)
    assert "secret-credential" not in (tmp_path / "trajectory.json").read_text()


def test_pi_key_missing_fails_before_starting_provider(tmp_path, pi_provider):
    with pytest.raises(RuntimeError, match="model_key_missing"):
        run_agent(
            Settings(data_dir=tmp_path),
            RecordingSandbox(),
            "fix",
            tmp_path / "trajectory.json",
            lambda *a: None,
            lambda: False,
        )
    assert not pi_provider.requests


def test_pi_deadline_interrupts_stalled_provider(tmp_path, pi_provider):
    pi_provider.delay = 5
    started = time.monotonic()
    with pytest.raises(Cancelled):
        run(tmp_path, pi_provider, task_timeout=2)
    assert time.monotonic() - started < 4


def test_pi_unknown_host_tool_is_not_executed(tmp_path, pi_provider):
    sandbox = RecordingSandbox()
    pi_provider.replies = [
        {"tool": "bash", "args": {"command": "touch /tmp/should-not-exist"}},
        "Done",
    ]
    result = run(tmp_path, pi_provider, sandbox)
    assert result["exit_status"] == "Submitted"
    assert not sandbox.commands
    assert {t["function"]["name"] for t in pi_provider.requests[0]["tools"]} == {"shell"}
    assert any(
        m["role"] == "tool" and "not found" in m["content"].lower()
        for m in pi_provider.requests[1]["messages"]
    )


def test_pi_deadline_covers_blocked_stdin(tmp_path, monkeypatch):
    import sys

    import sandboxcoder.pi_bridge as bridge

    monkeypatch.setattr(
        bridge, "node_command", lambda: [sys.executable, "-c", "import time; time.sleep(30)"]
    )
    started = time.monotonic()
    with pytest.raises(Cancelled):
        bridge.run_pi(
            Settings(data_dir=tmp_path, api_key="test", task_timeout=1),
            "x" * 100000,
            "system",
            [],
            lambda _: {},
            tmp_path / "trajectory.json",
            lambda *a: None,
            lambda: False,
        )
    assert time.monotonic() - started < 3


@pytest.mark.parametrize(
    "usage",
    [
        None,
        {"prompt_tokens": -20, "completion_tokens": 10},
        {"prompt_tokens": "invalid", "completion_tokens": 10},
        {"completion_tokens": 1, "total_tokens": 100000},
        {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 100000},
    ],
)
def test_pi_rejects_invalid_usage_before_tool_execution(tmp_path, pi_provider, usage):
    pi_provider.usage = usage
    pi_provider.replies = [{"tool": "shell", "args": {"command": "touch forbidden"}}]
    sandbox = RecordingSandbox()
    with pytest.raises(RuntimeError, match="model_usage_invalid"):
        run(tmp_path, pi_provider, sandbox)
    assert sandbox.commands == []


def test_pi_exact_token_limit_blocks_tools(tmp_path, pi_provider):
    sandbox = RecordingSandbox()
    pi_provider.replies = [{"tool": "shell", "args": {"command": "touch forbidden"}}]
    with pytest.raises(RuntimeError, match="model_token_budget_exceeded"):
        run(tmp_path, pi_provider, sandbox, token_limit=30)
    assert sandbox.commands == []


def test_pi_parent_pipe_closure_terminates_pending_request(tmp_path, pi_provider):
    pi_provider.delay = 5
    process = subprocess.Popen(
        node_command(),
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=tmp_path,
    )
    try:
        process.stdin.write(
            (
                json.dumps(
                    {
                        "type": "start",
                        "api_key": "test",
                        "base_url": pi_provider.url,
                        "model": "test-model",
                        "step_limit": 5,
                        "token_limit": 1000,
                        "tools": [],
                        "system": "Answer briefly",
                        "prompt": "Hello",
                    }
                )
                + "\n"
            ).encode()
        )
        process.stdin.flush()
        assert pi_provider.called.wait(5)
        process.stdin.close()
        assert process.wait(timeout=3) != 0
    finally:
        if not process.stdin.closed:
            process.stdin.close()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=3)
