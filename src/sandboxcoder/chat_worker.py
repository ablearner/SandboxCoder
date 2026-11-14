"""Transactional conversational turn execution in disposable project sandboxes."""

import time
from dataclasses import replace

from sandboxcoder.project_runtime import export_tree, put_tree
from sandboxcoder.runtime import Cancelled, CommandTimeout, InvalidPatch
from sandboxcoder.workspace import diff_files


def execute_chat(worker, task):
    from sandboxcoder.worker import atomic_json

    settings = replace(
        worker.settings,
        task_timeout=worker.settings.chat_timeout,
        step_limit=worker.settings.chat_step_limit,
        token_limit=worker.settings.chat_token_limit,
    )
    store, manager, task_id = worker.store, worker.manager, task["id"]
    started = time.monotonic()
    directory = settings.data_dir / "tasks" / task_id
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    result = {"model": settings.model, "changes": [], "verification": {"status": "not_run"}}
    status, error, cleanup, reply, files = "failed", None, "clean", "", None

    def aborted():
        return (
            worker.stop.is_set()
            or time.monotonic() - started >= settings.task_timeout
            or store.get(task_id)["cancel_requested"]
        )

    def event(kind, payload):
        store.event(task_id, kind, payload)

    try:
        session = store.session(task["session_id"])
        project = store.project(session["project_id"])
        if project["revision"] != task["base_revision"]:
            raise RuntimeError("workspace_revision_conflict")
        image = manager.image_id()
        result["image_id"] = image
        with manager.create(task_id, "chat", image_id=image, abort=aborted) as sandbox:
            put_tree(sandbox, project["files"])
            store.transition(task_id, "running")
            agent = worker.chat_agent_runner(
                settings,
                sandbox,
                project,
                session["messages"],
                task["mode"],
                directory / "trajectory.json",
                event,
                aborted,
            )
            result["agent"] = agent
            if aborted():
                raise Cancelled("Task interrupted")
            if agent["exit_status"] != "Submitted":
                raise RuntimeError("agent_" + agent["exit_status"])
            reply = agent.get("reply", agent.get("submission", "")).replace("\x00", "")[:19800]
            files = export_tree(sandbox) if task["mode"] == "code" else project["files"]
            patch, changes = diff_files(project["files"], files)
            result["changes"] = changes
            (directory / "patch.diff").write_text(patch)
        store.transition(task_id, "verifying")
        verification = {"status": "not_configured", "output": ""}
        if task["mode"] == "plan":
            verification["status"] = "not_run"
        elif project["test_command"]:
            with manager.create(task_id, "verify", image_id=image, abort=aborted) as sandbox:
                put_tree(sandbox, files)
                event("verification.started", {"command": project["test_command"]})
                try:
                    verification = sandbox.run(
                        project["test_command"],
                        on_output=lambda text: event("verification.output", {"text": text}),
                    )
                    verification["status"] = (
                        "passed" if verification["returncode"] == 0 else "failed"
                    )
                except CommandTimeout:
                    verification = {
                        "status": "failed",
                        "output": "Verification command timed out.",
                        "error": "command_timeout",
                    }
            event("verification.finished", verification)
        result["verification"] = verification
        (directory / "verification.txt").write_text(verification["output"])
        if verification["status"] == "failed":
            reply += "\n\n服务端验证未通过，修改已保存，请查看验证输出后继续修复。"
        if aborted():
            raise Cancelled("Task interrupted")
        status = "succeeded"
    except Cancelled:
        if store.get(task_id)["cancel_requested"]:
            status, error = "cancelled", "user_cancelled"
        elif time.monotonic() - started >= settings.task_timeout:
            error = "task_timeout"
        else:
            error = "worker_shutdown"
    except CommandTimeout:
        error = "command_timeout"
    except InvalidPatch as exc:
        error = "invalid_workspace: " + str(exc)
    except Exception as exc:  # noqa: BLE001 - durable task failure boundary
        error = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        if settings.api_key:
            error = error.replace(settings.api_key, "[redacted]")
        error = error[:300]
    finally:
        try:
            manager.cleanup(task_id)
        except Exception:  # noqa: BLE001 - never publish before confirmed cleanup
            cleanup, status, error = "failed", "failed", "cleanup_failed"
        if status != "succeeded":
            reply = f"本轮未完成（{error}），项目文件保持不变。"
        result["seconds"] = round(time.monotonic() - started, 3)
        final = store.finish_turn(
            task_id,
            status,
            reply=reply,
            files=files,
            result=result,
            error=error,
            cleanup_status=cleanup,
        )
        atomic_json(directory / "result.json", final)
