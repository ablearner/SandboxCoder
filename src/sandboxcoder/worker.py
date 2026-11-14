"""Single-worker durable lifecycle with cancellation, restart recovery and cleanup."""

import fcntl
import json
import os
import subprocess
import threading
import time
from pathlib import Path

from sandboxcoder.agent import run_agent
from sandboxcoder.catalog import get_case
from sandboxcoder.chat_agent import run_chat_agent
from sandboxcoder.chat_store import ChatStore
from sandboxcoder.chat_worker import execute_chat
from sandboxcoder.runtime import Cancelled, CommandTimeout, DockerManager, InvalidPatch
from sandboxcoder.verifier import verify_source


def atomic_json(path, value):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    os.replace(tmp, path)


class WorkerLock:
    def __init__(self, settings):
        self.path = settings.data_dir / "worker.lock"
        self.file = None

    def __enter__(self):
        self.file = self.path.open("a+")
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.file.close()
            raise RuntimeError("A Worker is already running for this installation") from None
        self.file.seek(0)
        self.file.truncate()
        self.file.write(str(os.getpid()))
        self.file.flush()
        return self

    def __exit__(self, *_):
        fcntl.flock(self.file, fcntl.LOCK_UN)
        self.file.close()


def baseline_snapshot(case, path):
    path.mkdir(parents=True, exist_ok=True)
    (path / "source.py").write_text(case.source)
    (path / "test_public.py").write_text(case.public_tests)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "SandboxCoder",
        "GIT_AUTHOR_EMAIL": "fixture@example.test",
        "GIT_COMMITTER_NAME": "SandboxCoder",
        "GIT_COMMITTER_EMAIL": "fixture@example.test",
        "GIT_AUTHOR_DATE": "2020-01-01T00:00:00+00:00",
        "GIT_COMMITTER_DATE": "2020-01-01T00:00:00+00:00",
    }
    for command in (
        ["git", "init", "-q"],
        ["git", "add", "source.py", "test_public.py"],
        ["git", "commit", "-q", "-m", case.id],
    ):
        subprocess.run(command, cwd=path, env=env, check=True, capture_output=True, timeout=10)
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=path, env=env, text=True, timeout=10
    ).strip()


class Worker:
    def __init__(self, settings, *, agent_runner=run_agent, chat_agent_runner=run_chat_agent):
        self.settings = settings
        self.store = ChatStore(settings.db_path)
        self.manager = DockerManager(settings)
        self.agent_runner = agent_runner
        self.chat_agent_runner = chat_agent_runner
        self.stop = threading.Event()
        self.lock = WorkerLock(settings)
        self.started = False

    def __enter__(self):
        self.lock.__enter__()
        try:
            interrupted = self.store.recover_interrupted()
            # Also reaps containers created just before a previous process died.
            self.manager.cleanup_all()
            for task_id in interrupted:
                self.store.set_cleanup(task_id, "clean")
            # Retry cleanup failures retained by earlier tasks on restart.
            for task in self.store.cleanup_candidates():
                self.manager.cleanup(task["id"])
                self.store.set_cleanup(task["id"], "clean")
            self.started = True
            return self
        except BaseException:
            self.lock.__exit__()
            raise

    def __exit__(self, *_):
        self.started = False
        self.manager.client.close()
        self.lock.__exit__()

    def serve(self):
        while not self.stop.is_set():
            if not self.run_once():
                self.stop.wait(0.25)

    def run_once(self):
        if not self.started:
            raise RuntimeError("Worker must hold its installation lock")
        task = self.store.claim()
        if task is None:
            return False
        self.execute(task)
        return True

    def execute(self, task):
        if task.get("kind") == "chat":
            return execute_chat(self, task)
        task_id = task["id"]
        started = time.monotonic()
        deadline = started + self.settings.task_timeout
        directory = self.settings.data_dir / "tasks" / task_id
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        result = {"case_id": task["case_id"], "model": self.settings.model}
        status, error, cleanup = "failed", None, "clean"

        def aborted():
            return (
                self.stop.is_set()
                or time.monotonic() >= deadline
                or bool(self.store.get(task_id)["cancel_requested"])
            )

        def event(kind, payload):
            self.store.event(task_id, kind, payload)

        try:
            case = get_case(task["case_id"])
            result["baseline_commit"] = baseline_snapshot(case, directory / "baseline")
            image = self.manager.image_id()
            result["image_id"] = image
            setup_start = time.monotonic()
            with self.manager.create(task_id, "repair", image_id=image, abort=aborted) as sandbox:
                result["repair_sandbox_id"] = sandbox.container.id
                sandbox.put_files({"source.py": case.source, "test_public.py": case.public_tests})
                result["sandbox_start_seconds"] = round(time.monotonic() - setup_start, 3)
                self.store.transition(task_id, "running")
                result["agent"] = self.agent_runner(
                    self.settings,
                    sandbox,
                    case.prompt,
                    directory / "trajectory.json",
                    event,
                    aborted,
                )
                if aborted():
                    raise Cancelled("Task interrupted")
                if result["agent"]["exit_status"] != "Submitted":
                    raise RuntimeError("agent_" + result["agent"]["exit_status"])
                source, patch = sandbox.export_source(case)
                (directory / "patch.diff").write_text(patch)
            self.store.transition(task_id, "verifying")
            verification = verify_source(
                self.manager,
                task_id,
                case,
                source,
                image_id=image,
                abort=aborted,
            )
            result["verification"] = verification
            (directory / "verification.txt").write_text(verification["output"])
            status = "succeeded" if verification["passed"] else "failed"
            error = None if verification["passed"] else "verification_failed"
        except Cancelled:
            if self.store.get(task_id)["cancel_requested"]:
                status, error = "cancelled", "user_cancelled"
            elif time.monotonic() >= deadline:
                error = "task_timeout"
            else:
                error = "worker_shutdown"
        except CommandTimeout:
            error = "command_timeout"
        except InvalidPatch as exc:
            error = "invalid_patch: " + str(exc)
        except Exception as exc:  # noqa: BLE001 - durable task failure boundary
            # Do not publish provider bodies, request headers or general tracebacks.
            error = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
            if self.settings.api_key:
                error = error.replace(self.settings.api_key, "[redacted]")
            error = error[:300]
        finally:
            try:
                self.manager.cleanup(task_id)
            except Exception:  # noqa: BLE001 - cleanup failures must be persisted
                cleanup, status, error = "failed", "failed", "cleanup_failed"
            result["seconds"] = round(time.monotonic() - started, 3)
            final = self.store.finish(
                task_id, status, result=result, error=error, cleanup_status=cleanup
            )
            atomic_json(directory / "result.json", final)
