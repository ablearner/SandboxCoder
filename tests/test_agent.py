import json

import pytest


def test_model_uses_real_http_protocol_without_serializing_credentials(tmp_path):
    import httpx

    from sandboxcoder.agent import RemoteModel
    from sandboxcoder.config import Settings

    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"command":"cat source.py"}'}}],
                "usage": {"total_tokens": 35, "prompt_tokens": 20, "completion_tokens": 15},
            },
        )

    model = RemoteModel(
        Settings(data_dir=tmp_path, api_key="secret-credential"),
        transport=httpx.MockTransport(respond),
    )
    response = model.query([{"role": "user", "content": "fix it", "extra": {}}])
    assert response["extra"]["actions"] == [{"command": "cat source.py"}]
    body = json.loads(requests[0].content)
    assert body["messages"] == [{"role": "user", "content": "fix it"}]
    assert model.calls[0]["status"] == 200 and model.total_tokens == 35
    assert "secret-credential" not in json.dumps(model.serialize())


def test_model_rejects_unstructured_actions(tmp_path):
    import httpx
    from minisweagent.exceptions import FormatError

    from sandboxcoder.agent import RemoteModel
    from sandboxcoder.config import Settings

    model = RemoteModel(
        Settings(data_dir=tmp_path, api_key="test"),
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "oops"}}]})
        ),
    )
    with pytest.raises(FormatError):
        model.query([{"role": "user", "content": "fix"}])


def test_upstream_agent_executes_tools_and_finishes(tmp_path):
    import httpx

    from sandboxcoder.agent import run_agent
    from sandboxcoder.config import Settings

    replies = iter(['{"command":"cat source.py"}', '{"done":true}'])

    class FakeSandbox:
        def run(self, command):
            assert command == "cat source.py"
            return {"output": "def f(): pass", "returncode": 0}

    result = run_agent(
        Settings(data_dir=tmp_path, api_key="test"),
        FakeSandbox(),
        "fix f",
        tmp_path / "trajectory.json",
        lambda *a: None,
        lambda: False,
        transport=httpx.MockTransport(
            lambda r: httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": next(replies)}}],
                    "usage": {"total_tokens": 10},
                },
            )
        ),
    )
    assert result["exit_status"] == "Submitted"
    assert result["api_calls"] == 2
    trajectory = json.loads((tmp_path / "trajectory.json").read_text())
    assert trajectory["info"]["mini_version"] == "2.4.6"
