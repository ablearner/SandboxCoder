import os
import threading
import time

import pytest


def test_only_one_worker_per_installation(tmp_path):
    from sandboxcoder.config import Settings
    from sandboxcoder.worker import WorkerLock

    settings = Settings(data_dir=tmp_path)
    with WorkerLock(settings), pytest.raises(RuntimeError, match="already"), WorkerLock(settings):
        pass


@pytest.fixture
def settings(tmp_path):
    if os.getenv("RUN_DOCKER_TESTS") != "1":
        pytest.skip("Docker opt-in")
    from sandboxcoder.config import Settings

    return Settings(data_dir=tmp_path)


@pytest.mark.docker
def test_worker_publishes_independently_verified_result(settings):
    import shlex

    from sandboxcoder.catalog import CASES
    from sandboxcoder.store import Store
    from sandboxcoder.worker import Worker

    case = next(iter(CASES.values()))

    def fixture_agent(config, sandbox, prompt, path, event, abort):
        # Reference agent is explicitly a test double; real API acceptance is separate.
        sandbox.run(
            "python -c " + shlex.quote(f"open('source.py','w').write({case.reference_source!r})")
        )
        return {"exit_status": "Submitted", "api_calls": 0}

    store = Store(settings.db_path)
    task = store.submit(case.id)
    with Worker(settings, agent_runner=fixture_agent) as worker:
        assert worker.run_once()
        final = store.get(task["id"])
        assert final["status"] == "succeeded", final
        assert final["result"]["verification"]["passed"]
        assert final["result"]["baseline_commit"]
        assert final["cleanup_status"] == "clean"
        assert not worker.manager.owned_containers()
        assert (settings.data_dir / "tasks" / task["id"] / "patch.diff").read_text()


@pytest.mark.docker
def test_cancel_running_task_removes_processes(settings):
    from sandboxcoder.catalog import CASES
    from sandboxcoder.store import Store
    from sandboxcoder.worker import Worker

    entered = threading.Event()

    def blocked(config, sandbox, prompt, path, event, abort):
        entered.set()
        sandbox.run("sleep 60 & wait")

    store = Store(settings.db_path)
    task = store.submit(next(iter(CASES)))
    with Worker(settings, agent_runner=blocked) as worker:
        thread = threading.Thread(target=worker.run_once)
        thread.start()
        assert entered.wait(15)
        start = time.monotonic()
        store.cancel(task["id"])
        thread.join(8)
        assert not thread.is_alive()
        assert time.monotonic() - start < 8
        assert store.get(task["id"])["status"] == "cancelled"
        assert not worker.manager.owned_containers()


@pytest.mark.docker
def test_recovery_only_reaps_owned_sandboxes(settings):
    from sandboxcoder.catalog import CASES
    from sandboxcoder.config import Settings
    from sandboxcoder.runtime import DockerManager
    from sandboxcoder.store import Store
    from sandboxcoder.worker import Worker

    store = Store(settings.db_path)
    task = store.submit(next(iter(CASES)))
    store.claim()
    manager = DockerManager(settings)
    manager.create(task["id"], "repair")  # Simulated former worker's surviving container.
    other = DockerManager(Settings(data_dir=settings.data_dir / "other-installation"))
    with other.create("unrelated", "repair"), Worker(settings) as worker:
        assert store.get(task["id"])["error"] == "worker_interrupted"
        assert store.get(task["id"])["cleanup_status"] == "clean"
        assert not worker.manager.owned_containers()
        assert len(other.owned_containers()) == 1


@pytest.mark.docker
def test_actual_sigkill_recovery(settings):
    import subprocess
    import sys

    from sandboxcoder.catalog import CASES
    from sandboxcoder.store import Store
    from sandboxcoder.worker import Worker

    store = Store(settings.db_path)
    task = store.submit(next(iter(CASES)))
    code = f"""
from sandboxcoder.config import Settings
from sandboxcoder.worker import Worker
def blocked(config, sandbox, prompt, path, event, abort):
    sandbox.run('sleep 60 & wait')
with Worker(Settings(data_dir={str(settings.data_dir)!r}), agent_runner=blocked) as worker:
    worker.run_once()
"""
    process = subprocess.Popen([sys.executable, "-c", code])
    try:
        deadline = time.monotonic() + 20
        while store.get(task["id"])["status"] != "running":
            assert process.poll() is None
            assert time.monotonic() < deadline
            time.sleep(0.05)
        process.kill()
        process.wait(timeout=10)
        with Worker(settings) as worker:
            final = store.get(task["id"])
            assert final["status"] == "failed"
            assert final["error"] == "worker_interrupted"
            assert final["cleanup_status"] == "clean"
            assert not worker.manager.owned_containers()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


@pytest.mark.docker
def test_command_timeout_persists_failure(settings):
    from sandboxcoder.catalog import CASES
    from sandboxcoder.store import Store
    from sandboxcoder.worker import Worker

    def blocked(config, sandbox, prompt, path, event, abort):
        sandbox.run("sleep 60 & wait", timeout=0.2)

    store = Store(settings.db_path)
    task = store.submit(next(iter(CASES)))
    with Worker(settings, agent_runner=blocked) as worker:
        worker.run_once()
        final = store.get(task["id"])
        assert final["status"] == "failed"
        assert final["error"] == "command_timeout"
        assert final["cleanup_status"] == "clean"
        assert not worker.manager.owned_containers()
