import threading

import pytest

from sandboxcoder.chat_store import ChatStore
from sandboxcoder.project_runtime import put_tree
from sandboxcoder.worker import Worker


@pytest.mark.docker
@pytest.mark.parametrize(
    "test_command,expected",
    [("python app.py", "passed"), ('python -c "exit(1)"', "failed"), ("", "not_configured")],
)
def test_chat_publishes_and_reports_tests(settings, test_command, expected):
    store = ChatStore(settings.db_path)
    project = store.create_project("demo", {}, test_command)
    session = store.create_session(project["id"])
    task = store.submit_turn(session["id"], "create an app")

    def agent(config, sandbox, project, messages, mode, path, event, abort):
        assert messages[-1]["content"] == "create an app"
        put_tree(sandbox, {"app.py": "print(42)\n"})
        return {"exit_status": "Submitted", "reply": "已完成", "api_calls": 0}

    with Worker(settings, chat_agent_runner=agent) as worker:
        worker.run_once()
        result = store.get(task["id"])
        assert result["status"] == "succeeded", result
        assert result["result"]["verification"]["status"] == expected
        assert store.project(project["id"])["files"] == {"app.py": "print(42)\n"}
        assert store.messages(session["id"])[-1]["role"] == "assistant"
        assert not worker.manager.owned_containers()


@pytest.mark.docker
def test_cancel_chat_rolls_back(settings):
    store = ChatStore(settings.db_path)
    project = store.create_project("demo", {"original.py": "x=1\n"})
    session = store.create_session(project["id"])
    task = store.submit_turn(session["id"], "change")
    entered = threading.Event()

    def agent(config, sandbox, project, messages, mode, path, event, abort):
        sandbox.run("echo changed > original.py")
        entered.set()
        sandbox.run("sleep 60")

    with Worker(settings, chat_agent_runner=agent) as worker:
        thread = threading.Thread(target=worker.run_once)
        thread.start()
        assert entered.wait(15)
        store.cancel(task["id"])
        thread.join(10)
        assert not thread.is_alive()
        assert store.get(task["id"])["status"] == "cancelled"
        assert store.project(project["id"])["files"] == {"original.py": "x=1\n"}
        assert not worker.manager.owned_containers()


@pytest.fixture
def settings(tmp_path):
    import os

    if os.getenv("RUN_DOCKER_TESTS") != "1":
        pytest.skip("Docker opt-in")
    from sandboxcoder.config import Settings

    return Settings(data_dir=tmp_path)
