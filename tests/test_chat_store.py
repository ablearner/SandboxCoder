import sqlite3

import pytest

from sandboxcoder.chat_store import ChatStore
from sandboxcoder.store import Store


@pytest.fixture
def store(tmp_path):
    return ChatStore(tmp_path / "state.sqlite")


def setup_chat(store, mode="code"):
    project = store.create_project("Demo", {"src/a.py": "print(1)\n"})
    session = store.create_session(project["id"])
    task = store.submit_turn(session["id"], "change it", mode)
    return project, session, task


def verifying(store, task):
    assert store.claim()["id"] == task["id"]
    store.transition(task["id"], "running")
    store.transition(task["id"], "verifying")


def test_migration_preserves_catalog_and_reopens(tmp_path):
    path = tmp_path / "state.sqlite"
    old = Store(path)
    catalog = old.submit("slugify")
    old.event(catalog["id"], "step", {"x": 1})
    store = ChatStore(path)
    assert store.get(catalog["id"])["kind"] == "catalog"
    assert store.events(catalog["id"])[-1]["payload"] == {"x": 1}
    project = store.create_project("Demo", {"a.txt": "hello"})
    reopened = ChatStore(path)
    assert reopened.project(project["id"])["files"] == {"a.txt": "hello"}
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0] == 1


def test_project_revisions_conflicts_and_restore(store):
    project = store.create_project("Demo", {"a.txt": "one"})
    updated = store.update_project(project["id"], 0, files={"a.txt": "two"})
    assert updated["revision"] == 1
    with pytest.raises(ValueError):
        store.update_project(project["id"], 0, files={})
    restored = store.restore(project["id"], 0, 1)
    assert restored["revision"] == 2
    assert restored["files"] == {"a.txt": "one"}
    assert store.project(project["id"], 1)["files"] == {"a.txt": "two"}
    assert [r["revision"] for r in store.revisions(project["id"])] == [2, 1, 0]


def test_idempotency_and_project_exclusion_across_sessions(store):
    project, session, task = setup_chat(store)
    second = store.create_session(project["id"])
    with pytest.raises(ValueError):
        store.submit_turn(second["id"], "another")
    with pytest.raises(ValueError):
        store.update_project(project["id"], 0, files={})
    store.cancel(task["id"])
    same = store.submit_turn(session["id"], "hello", idempotency_key="key")
    assert store.submit_turn(session["id"], "hello", idempotency_key="key")["id"] == same["id"]
    with pytest.raises(ValueError):
        store.submit_turn(session["id"], "different", idempotency_key="key")


def test_success_publishes_snapshot_reply_and_task_atomically(store):
    project, session, task = setup_chat(store)
    verifying(store, task)
    done = store.finish_turn(
        task["id"], "succeeded", reply="done", files={"b.txt": "yes"}, result={"agent": "ok"}
    )
    assert done["status"] == "succeeded"
    assert done["result"]["workspace_revision"] == 1
    assert store.project(project["id"])["files"] == {"b.txt": "yes"}
    assert [(m["role"], m["content"]) for m in store.messages(session["id"])] == [
        ("user", "change it"),
        ("assistant", "done"),
    ]
    assert store.revisions(project["id"])[0]["task_id"] == task["id"]


@pytest.mark.parametrize(
    "mode,cleanup,cancel,expected",
    [
        ("plan", "clean", False, "succeeded"),
        ("code", "failed", False, "failed"),
        ("code", "clean", True, "cancelled"),
    ],
)
def test_non_committing_outcomes_preserve_files(store, mode, cleanup, cancel, expected):
    project, session, task = setup_chat(store, mode)
    verifying(store, task)
    if cancel:
        store.cancel(task["id"])
    done = store.finish_turn(
        task["id"], "succeeded", reply="done", files={"a.txt": "new"}, cleanup_status=cleanup
    )
    assert done["status"] == expected
    assert store.project(project["id"])["revision"] == 0
    assert store.project(project["id"])["files"] == project["files"]
    assert store.messages(session["id"])[-1]["role"] == "assistant"
    if cancel:
        assert "取消" in store.messages(session["id"])[-1]["content"]
        assert "文件未更改" in store.messages(session["id"])[-1]["content"]


def test_cleanup_failure_wins_over_late_cancel_and_explains_no_changes(store):
    project, session, task = setup_chat(store)
    verifying(store, task)
    store.cancel(task["id"])
    done = store.finish_turn(
        task["id"],
        "succeeded",
        reply="work complete",
        files={"a.txt": "new"},
        cleanup_status="failed",
    )
    assert (done["status"], done["error"]) == ("failed", "cleanup_failed")
    assert store.project(project["id"])["files"] == project["files"]
    assert "清理失败" in store.messages(session["id"])[-1]["content"]
    assert "文件未更改" in store.messages(session["id"])[-1]["content"]


def test_queued_cancel_and_interrupted_recovery_have_one_reply(store):
    project, session, task = setup_chat(store)
    store.cancel(task["id"])
    assert len(store.messages(session["id"])) == 2
    next_task = store.submit_turn(session["id"], "again")
    assert store.claim()["id"] == next_task["id"]
    assert store.recover_interrupted() == [next_task["id"]]
    store.recover_interrupted()
    assert len(store.messages(session["id"])) == 4
    assert store.project(project["id"])["revision"] == 0
    assert store.submit_turn(session["id"], "continue")["status"] == "queued"


def test_stale_worker_result_fails_without_overwriting_new_revision(store):
    project, session, task = setup_chat(store)
    verifying(store, task)
    # Simulate an external writer that advanced the snapshot after the turn began.
    with store._connection(immediate=True) as db:
        db.execute("UPDATE projects SET revision=1 WHERE id=?", (project["id"],))
        db.execute(
            "INSERT INTO revisions VALUES(?,?,?,?,?)",
            (project["id"], 1, '{"a.txt":"external"}', None, 1.0),
        )
    done = store.finish_turn(task["id"], "succeeded", reply="done", files={"a.txt": "agent"})
    assert (done["status"], done["error"]) == ("failed", "workspace_conflict")
    assert done["result"]["workspace_revision"] == 1
    assert store.project(project["id"])["files"] == {"a.txt": "external"}
    assert "版本冲突" in store.messages(session["id"])[-1]["content"]
    assert "文件未更改" in store.messages(session["id"])[-1]["content"]


def test_snapshot_limits_and_input_validation(store):
    with pytest.raises(ValueError):
        store.create_project(" ", {})
    with pytest.raises(ValueError):
        store.create_project("Demo", {"../outside": "x"})
    project = store.create_project("Demo", {})
    session = store.create_session(project["id"])
    with pytest.raises(ValueError):
        store.submit_turn(session["id"], " ")
    with pytest.raises(ValueError):
        store.submit_turn(session["id"], "ok", "unsafe")


def test_cancel_ignores_invalid_candidate(tmp_path):
    store = ChatStore(tmp_path / "state.sqlite")
    project = store.create_project("p", {})
    session = store.create_session(project["id"])
    task = store.submit_turn(session["id"], "hello")
    store.claim()
    store.transition(task["id"], "running")
    store.transition(task["id"], "verifying")
    store.cancel(task["id"])
    final = store.finish_turn(task["id"], "succeeded", reply="done", files={"../bad": "x"})
    assert final["status"] == "cancelled"
    assert len(store.messages(session["id"])) == 2


def test_invalid_candidate_becomes_terminal_failure(tmp_path):
    store = ChatStore(tmp_path / "state.sqlite")
    project = store.create_project("p", {})
    session = store.create_session(project["id"])
    task = store.submit_turn(session["id"], "hello")
    store.claim()
    store.transition(task["id"], "running")
    store.transition(task["id"], "verifying")
    final = store.finish_turn(task["id"], "succeeded", reply="done", files={"../bad": "x"})
    assert final["status"] == "failed"
    assert final["error"] == "invalid_workspace"
    assert store.project(project["id"])["revision"] == 0
