import os

import pytest


def test_context_keeps_latest_request_and_discloses_truncation():
    from sandboxcoder.chat_agent import conversation_prompt

    project = {"name": "demo", "files": {"app.py": "pass"}, "revision": 2, "test_command": ""}
    history = [{"role": "user", "content": "old" * 10000}, {"role": "user", "content": "latest"}]
    prompt = conversation_prompt(project, history, "code")
    assert "latest" in prompt and "omitted" in prompt
    assert len(prompt) < 40000


@pytest.fixture
def sandbox(tmp_path):
    if os.getenv("RUN_DOCKER_TESTS") != "1":
        pytest.skip("Docker opt-in")
    from sandboxcoder.config import Settings
    from sandboxcoder.runtime import DockerManager

    manager = DockerManager(Settings(data_dir=tmp_path))
    with manager.create("chat-tools", "repair") as sandbox:
        yield sandbox
    manager.cleanup_all()
    manager.client.close()


@pytest.mark.docker
def test_plan_tools_enforce_read_only_and_block_links(sandbox):
    from sandboxcoder.docker_operations import DockerOperations
    from sandboxcoder.project_runtime import put_tree

    put_tree(sandbox, {"app.py": "x = 1\n"})
    tools = DockerOperations(sandbox, "plan", lambda *args: None)
    assert "value" in tools.execute({"op": "read", "path": "app.py"})
    for action in (
        {"tool": "write", "path": "app.py", "content": "x = 2\n"},
        {"op": "bash", "command": "rm app.py"},
        {"op": "mkdir", "path": "forbidden"},
    ):
        assert "error" in tools.execute(action)
    assert sandbox.run("cat app.py")["output"] == "x = 1\n"


@pytest.mark.docker
def test_actual_pi_chat_loop_uses_tools_and_returns_natural_reply(sandbox, tmp_path, pi_provider):
    from sandboxcoder.chat_agent import run_chat_agent
    from sandboxcoder.config import Settings
    from sandboxcoder.project_runtime import export_tree

    pi_provider.replies = [
        {
            "tool": "write",
            "args": {"path": "src/app.py", "content": "print(42)\n"},
        },
        {"tool": "bash", "args": {"command": "python src/app.py"}},
        "已创建程序并验证输出 42。",
    ]
    result = run_chat_agent(
        Settings(data_dir=tmp_path, api_key="test", base_url=pi_provider.url, model="test-model"),
        sandbox,
        {"name": "demo", "files": {}, "revision": 0, "test_command": ""},
        [{"role": "user", "content": "创建程序"}],
        "code",
        tmp_path / "trajectory.json",
        lambda *args: None,
        lambda: False,
    )
    assert result["engine"] == "pi-coding-agent"
    assert result["reply"] == "已创建程序并验证输出 42。"
    assert result["api_calls"] == 3
    assert export_tree(sandbox)["src/app.py"] == "print(42)\n"


def test_pi_plan_only_exposes_read_tools(tmp_path, pi_provider):
    from sandboxcoder.chat_agent import run_chat_agent
    from sandboxcoder.config import Settings

    pi_provider.replies = ["建议增加测试。"]
    result = run_chat_agent(
        Settings(data_dir=tmp_path, api_key="test", base_url=pi_provider.url, model="test-model"),
        None,
        {"name": "demo", "files": {}, "revision": 0, "test_command": ""},
        [{"role": "user", "content": "分析项目"}],
        "plan",
        tmp_path / "trajectory.json",
        lambda *args: None,
        lambda: False,
    )
    assert result["reply"] == "建议增加测试。"
    names = {item["function"]["name"] for item in pi_provider.requests[0]["tools"]}
    assert names == {"ls", "read", "grep", "find"}


@pytest.mark.docker
def test_native_edit_read_search_and_streaming(sandbox, tmp_path, pi_provider):
    from sandboxcoder.chat_agent import run_chat_agent
    from sandboxcoder.config import Settings
    from sandboxcoder.project_runtime import export_tree, put_tree

    put_tree(
        sandbox,
        {
            "src/app.py": "alpha = 1\nbeta = 2\n",
            ".gitignore": "ignored.py\n",
            "ignored.py": "alpha = 99\n",
        },
    )
    pi_provider.replies = [
        {"tool": "ls", "args": {}},
        {"tool": "read", "args": {"path": "src/app.py", "offset": 2, "limit": 1}},
        {
            "tool": "edit",
            "args": {
                "path": "src/app.py",
                "edits": [
                    {"oldText": "alpha = 1", "newText": "alpha = 3"},
                    {"oldText": "beta = 2", "newText": "beta = 4"},
                ],
            },
        },
        {"tool": "grep", "args": {"pattern": "alpha\\s*=\\s*3", "glob": "*.py"}},
        {"tool": "find", "args": {"pattern": "**/*.py"}},
        {
            "tool": "bash",
            "args": {"command": "printf 'stream-one\\n'; sleep 0.2; printf 'stream-two\\n'"},
        },
        "修改完成",
    ]
    events = []
    result = run_chat_agent(
        Settings(data_dir=tmp_path, api_key="test", base_url=pi_provider.url, model="test-model"),
        sandbox,
        {"name": "demo", "files": {"src/app.py": ""}, "revision": 0, "test_command": ""},
        [{"role": "user", "content": "修改两个变量并搜索验证"}],
        "code",
        tmp_path / "trajectory.json",
        lambda *args: events.append(args),
        lambda: False,
    )
    assert result["api_calls"] == 7
    assert export_tree(sandbox)["src/app.py"] == "alpha = 3\nbeta = 4\n"
    observations = [
        m["content"] for m in pi_provider.requests[-1]["messages"] if m["role"] == "tool"
    ]
    assert "src/" in observations[0]
    assert "beta = 2" in observations[1] and "alpha = 1" not in observations[1]
    assert "2 block(s)" in observations[2]
    assert "alpha = 3" in observations[3]
    assert "src/app.py" in observations[4] and "ignored.py" not in observations[4]
    assert any(k == "tool.output" and "stream-one" in v["text"] for k, v in events)
    assert any(k == "tool.finished" and v.get("details", {}).get("diff") for k, v in events)


@pytest.mark.docker
def test_docker_operations_enforce_paths_links_and_large_text(sandbox, tmp_path):
    import base64

    from sandboxcoder.docker_operations import DockerOperations
    from sandboxcoder.project_runtime import put_tree

    backend = DockerOperations(sandbox, "code", lambda *args: None)
    put_tree(sandbox, {"ok.py": "original\n"})
    canary = tmp_path / "host-only.txt"
    canary.write_text("host-secret")
    for path in (str(canary), "../outside", "/workspace/../etc/passwd", ".env", "x/../../escape"):
        for op in ("read", "write", "mkdir", "grep"):
            assert "error" in backend.execute(
                {"op": op, "path": path, "content": "bad", "pattern": "."}
            )
    assert canary.read_text() == "host-secret"
    assert (
        sandbox.run("ln -s /etc/passwd linked; ln -s /tmp linked-dir; mkfifo pipe")["returncode"]
        == 0
    )
    for path in ("linked", "linked-dir/escape", "pipe"):
        assert "error" in backend.execute({"op": "read", "path": path})
        assert "error" in backend.execute({"op": "write", "path": path, "content": "bad"})
    text = "中文'`$()\\\n" * 8000
    assert "error" not in backend.execute({"op": "write", "path": "large.txt", "content": text})
    result = backend.execute({"op": "read", "path": "large.txt"})
    assert base64.b64decode(result["value"]["data"]).decode() == text
    assert "error" in backend.execute({"op": "write", "path": "large.txt", "content": "x" * 262145})


@pytest.mark.docker
def test_pi_plan_cannot_invoke_write_or_bash(sandbox, tmp_path, pi_provider):
    from sandboxcoder.chat_agent import run_chat_agent
    from sandboxcoder.config import Settings
    from sandboxcoder.project_runtime import export_tree, put_tree

    put_tree(sandbox, {"app.py": "original\n"})
    pi_provider.replies = [
        {"tool": "write", "args": {"path": "app.py", "content": "modified"}},
        {"tool": "bash", "args": {"command": "rm app.py"}},
        {"tool": "read", "args": {"path": "app.py"}},
        "仅分析",
    ]
    run_chat_agent(
        Settings(data_dir=tmp_path, api_key="test", base_url=pi_provider.url, model="test-model"),
        sandbox,
        {"name": "demo", "files": {}, "revision": 0, "test_command": ""},
        [{"role": "user", "content": "分析"}],
        "plan",
        tmp_path / "trajectory.json",
        lambda *args: None,
        lambda: False,
    )
    assert export_tree(sandbox) == {"app.py": "original\n"}
    observations = [
        m["content"] for m in pi_provider.requests[-1]["messages"] if m["role"] == "tool"
    ]
    assert all("not found" in text.lower() for text in observations[:2])
    assert "original" in observations[2]


@pytest.mark.docker
def test_native_bash_cancel_terminates_container(sandbox, tmp_path, pi_provider):
    import threading
    import time

    from sandboxcoder.chat_agent import run_chat_agent
    from sandboxcoder.config import Settings
    from sandboxcoder.runtime import Cancelled

    stopped = threading.Event()
    sandbox.abort = stopped.is_set

    def event(kind, payload):
        if kind == "tool.output" and "started" in payload["text"]:
            stopped.set()

    pi_provider.replies = [{"tool": "bash", "args": {"command": "printf started; sleep 30"}}]
    start = time.monotonic()
    with pytest.raises(Cancelled):
        run_chat_agent(
            Settings(
                data_dir=tmp_path, api_key="test", base_url=pi_provider.url, model="test-model"
            ),
            sandbox,
            {"name": "demo", "files": {}, "revision": 0, "test_command": ""},
            [{"role": "user", "content": "等待"}],
            "code",
            tmp_path / "trajectory.json",
            event,
            stopped.is_set,
        )
    assert time.monotonic() - start < 8
    assert sandbox.closed


@pytest.mark.docker
def test_native_tools_never_read_host_and_budget_blocks_mutation(sandbox, tmp_path, pi_provider):
    from sandboxcoder.chat_agent import run_chat_agent
    from sandboxcoder.config import Settings
    from sandboxcoder.project_runtime import export_tree

    canary = tmp_path / "host-canary.txt"
    canary.write_text("HOST_ONLY_SECRET")
    pi_provider.replies = [
        {"tool": "read", "args": {"path": str(canary)}},
        {"tool": "write", "args": {"path": str(canary), "content": "overwritten"}},
        "已拒绝越界操作",
    ]
    settings = Settings(
        data_dir=tmp_path, api_key="test", base_url=pi_provider.url, model="test-model"
    )
    args = [
        settings,
        sandbox,
        {"name": "demo", "files": {}, "revision": 0, "test_command": ""},
        [{"role": "user", "content": "读写文件"}],
        "code",
        tmp_path / "trajectory.json",
        lambda *a: None,
        lambda: False,
    ]
    run_chat_agent(*args)
    assert canary.read_text() == "HOST_ONLY_SECRET"
    assert "HOST_ONLY_SECRET" not in (tmp_path / "trajectory.json").read_text()
    observations = [
        m["content"] for m in pi_provider.requests[-1]["messages"] if m["role"] == "tool"
    ]
    assert all("outside workspace" in text for text in observations)
    settings.token_limit = 30
    pi_provider.replies = [{"tool": "write", "args": {"path": "budget.txt", "content": "bad"}}]
    with pytest.raises(RuntimeError, match="model_token_budget_exceeded"):
        run_chat_agent(*args)
    assert export_tree(sandbox) == {}


@pytest.mark.docker
def test_native_bash_reports_truncation_without_unreadable_host_paths(
    sandbox, tmp_path, pi_provider
):
    from sandboxcoder.chat_agent import run_chat_agent
    from sandboxcoder.config import Settings

    pi_provider.replies = [
        {"tool": "bash", "args": {"command": "python -c 'print(\"x\" * 50000)'"}},
        {"tool": "bash", "args": {"command": "python -c 'print(\"line\\n\" * 2500)'"}},
        "输出较长",
    ]
    run_chat_agent(
        Settings(data_dir=tmp_path, api_key="test", base_url=pi_provider.url, model="test-model"),
        sandbox,
        {"name": "demo", "files": {}, "revision": 0, "test_command": ""},
        [{"role": "user", "content": "运行输出"}],
        "code",
        tmp_path / "trajectory.json",
        lambda *a: None,
        lambda: False,
    )
    observations = [
        m["content"] for m in pi_provider.requests[-1]["messages"] if m["role"] == "tool"
    ]
    assert "truncated" in observations[0].lower()
    assert "/tmp/pi-bash" not in observations[1] and "/tmp/sandboxcoder-pi" not in observations[1]
    assert "narrower" in observations[1].lower()


@pytest.mark.docker
def test_search_preserves_content_context_and_native_glob_semantics(sandbox, tmp_path, pi_provider):
    from sandboxcoder.chat_agent import run_chat_agent
    from sandboxcoder.config import Settings
    from sandboxcoder.project_runtime import put_tree

    put_tree(
        sandbox,
        {
            "app.py": 'before1\nbefore2\nROOT = "/workspace/src"\nafter\n',
            "README.md": "hello\n",
            "lib/src/test.spec.ts": "test\n",
            "long.txt": "needle" + "x" * 70000 + "\n",
        },
    )
    pi_provider.replies = [
        {"tool": "grep", "args": {"pattern": "/workspace/", "context": 2, "limit": 1}},
        {"tool": "find", "args": {"pattern": "readme.md"}},
        {"tool": "find", "args": {"pattern": "src/**/*.spec.ts"}},
        {"tool": "grep", "args": {"pattern": "needle", "path": "long.txt"}},
        "检查完成",
    ]
    run_chat_agent(
        Settings(data_dir=tmp_path, api_key="test", base_url=pi_provider.url, model="test-model"),
        sandbox,
        {"name": "demo", "files": {}, "revision": 0, "test_command": ""},
        [{"role": "user", "content": "搜索"}],
        "plan",
        tmp_path / "trajectory.json",
        lambda *a: None,
        lambda: False,
    )
    observations = [
        m["content"] for m in pi_provider.requests[-1]["messages"] if m["role"] == "tool"
    ]
    assert 'ROOT = "/workspace/src"' in observations[0]
    assert "before1" in observations[0] and "after" in observations[0]
    assert "README.md" in observations[1]
    assert "lib/src/test.spec.ts" in observations[2]
    assert "needle" in observations[3] and "line truncated" in observations[3]
    assert "No matches found" not in observations[3]
