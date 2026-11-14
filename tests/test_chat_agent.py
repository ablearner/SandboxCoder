import json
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
    from sandboxcoder.chat_agent import ChatEnvironment
    from sandboxcoder.project_runtime import put_tree

    put_tree(sandbox, {"app.py": "x = 1\n"})
    tools = ChatEnvironment(sandbox, "plan", lambda *args: None)
    assert "x = 1" in tools.execute({"tool": "read_file", "path": "app.py"})["output"]
    for action in (
        {"tool": "write_file", "path": "app.py", "content": "x = 2\n"},
        {"tool": "shell", "command": "rm app.py"},
        {"tool": "delete_file", "path": "app.py"},
    ):
        assert "error" in tools.execute(action)
    assert sandbox.run("cat app.py")["output"] == "x = 1\n"


@pytest.mark.docker
def test_actual_mini_chat_loop_uses_tools_and_returns_natural_reply(sandbox, tmp_path):
    import httpx

    from sandboxcoder.chat_agent import run_chat_agent
    from sandboxcoder.config import Settings
    from sandboxcoder.project_runtime import export_tree

    replies = iter(
        [
            {
                "tool": "write_file",
                "path": "src/app.py",
                "content": "print(42)\n",
                "message": "创建文件",
            },
            {"tool": "shell", "command": "python src/app.py"},
            {"answer": "已创建程序并验证输出 42。"},
        ]
    )
    result = run_chat_agent(
        Settings(data_dir=tmp_path, api_key="test"),
        sandbox,
        {"name": "demo", "files": {}, "revision": 0, "test_command": ""},
        [{"role": "user", "content": "创建程序"}],
        "code",
        tmp_path / "trajectory.json",
        lambda *args: None,
        lambda: False,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps(next(replies))}}],
                    "usage": {"total_tokens": 100},
                },
            )
        ),
    )
    assert result["reply"] == "已创建程序并验证输出 42。"
    assert result["api_calls"] == 3
    assert export_tree(sandbox)["src/app.py"] == "print(42)\n"


def test_chat_request_has_enough_output_budget_and_action_feedback(tmp_path):
    import httpx
    from minisweagent.exceptions import FormatError

    from sandboxcoder.chat_agent import ChatModel
    from sandboxcoder.config import Settings

    def handler(request):
        payload = json.loads(request.content)
        assert payload["max_tokens"] == 8192
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"tool":"list_files"} {"tool":"list_files"}'}}]
            },
        )

    model = ChatModel(
        Settings(data_dir=tmp_path, api_key="test", token_limit=60000),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(FormatError) as error:
        model.query([{"role": "user", "content": "make a project"}])
    assert "Extra data" in error.value.messages[0]["content"]


def test_native_function_arguments_are_parsed(tmp_path):
    import httpx

    from sandboxcoder.chat_agent import ChatModel
    from sandboxcoder.config import Settings

    def handler(request):
        payload = json.loads(request.content)
        assert payload["tools"][0]["function"]["name"] == "list_files"
        assert "response_format" not in payload
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {
                                        "name": "write_file",
                                        "arguments": json.dumps(
                                            {
                                                "tool": "write_file",
                                                "path": "app.py",
                                                "content": 'print("ok")\n',
                                            }
                                        ),
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    model = ChatModel(
        Settings(data_dir=tmp_path, api_key="test"), transport=httpx.MockTransport(handler)
    )
    assert (
        model.query([{"role": "user", "content": "create app"}])["extra"]["actions"][0]["content"]
        == 'print("ok")\n'
    )
