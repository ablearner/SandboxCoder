"""Durable task queue and event log for one local worker."""

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

ACTIVE = {"preparing", "running", "verifying"}
TERMINAL = {"succeeded", "failed", "cancelled"}
NEXT = {
    "preparing": {"running", "failed", "cancelled"},
    "running": {"verifying", "failed", "cancelled"},
    "verifying": TERMINAL,
}


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, case_id TEXT NOT NULL, status TEXT NOT NULL,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL, updated_at REAL NOT NULL,
                error TEXT, result TEXT, cleanup_status TEXT NOT NULL DEFAULT 'pending',
                idempotency_key TEXT UNIQUE)""")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
                kind TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL NOT NULL,
                FOREIGN KEY(task_id) REFERENCES tasks(id))""")
            db.execute("CREATE INDEX IF NOT EXISTS events_task_cursor ON events(task_id,id)")

    @contextmanager
    def _connection(self, immediate=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA foreign_keys=ON")
        try:
            if immediate:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _task(row):
        if row is None:
            raise KeyError("Task not found")
        task = dict(row)
        task.pop("idempotency_key", None)
        task["cancel_requested"] = bool(task["cancel_requested"])
        task["result"] = json.loads(task["result"]) if task["result"] is not None else None
        return task

    @staticmethod
    def _event(db, task_id, kind, payload):
        db.execute(
            "INSERT INTO events(task_id,kind,payload,created_at) VALUES(?,?,?,?)",
            (task_id, kind, json.dumps(payload), time.time()),
        )

    @staticmethod
    def _get(db, task_id):
        return Store._task(db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())

    def submit(self, case_id: str, idempotency_key: str | None = None) -> dict:
        with self._connection(immediate=True) as db:
            if idempotency_key is not None:
                row = db.execute(
                    "SELECT * FROM tasks WHERE idempotency_key=?", (idempotency_key,)
                ).fetchone()
                if row:
                    if row["case_id"] != case_id:
                        raise ValueError("Idempotency key belongs to another case")
                    return self._task(row)
            if db.execute("SELECT COUNT(*) FROM tasks WHERE status='queued'").fetchone()[0] >= 100:
                raise ValueError("Queue is full")
            task_id, now = str(uuid4()), time.time()
            db.execute(
                """INSERT INTO tasks
                (id,case_id,status,created_at,updated_at,idempotency_key)
                VALUES(?,?,'queued',?,?,?)""",
                (task_id, case_id, now, now, idempotency_key),
            )
            self._event(db, task_id, "status", {"status": "queued"})
            return self._get(db, task_id)

    def get(self, task_id: str) -> dict:
        with self._connection() as db:
            return self._get(db, task_id)

    def list_tasks(self, limit=100) -> list[dict]:
        if not 1 <= limit <= 100:
            raise ValueError("Invalid limit")
        with self._connection() as db:
            rows = db.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._task(row) for row in rows]

    def cleanup_candidates(self) -> list[dict]:
        with self._connection() as db:
            rows = db.execute("""SELECT * FROM tasks
                WHERE status IN ('succeeded','failed','cancelled')
                  AND cleanup_status IN ('pending','failed') ORDER BY created_at,rowid""").fetchall()
            return [self._task(row) for row in rows]

    def claim(self) -> dict | None:
        with self._connection(immediate=True) as db:
            row = db.execute("""SELECT id FROM tasks WHERE status='queued'
                                AND cancel_requested=0 ORDER BY created_at,rowid LIMIT 1""").fetchone()
            if not row:
                return None
            task_id = row["id"]
            db.execute(
                "UPDATE tasks SET status='preparing',cleanup_status='pending',updated_at=? WHERE id=?",
                (time.time(), task_id),
            )
            self._event(db, task_id, "status", {"status": "preparing"})
            return self._get(db, task_id)

    def transition(self, task_id: str, status: str) -> dict:
        with self._connection(immediate=True) as db:
            old = self._get(db, task_id)
            if status not in NEXT.get(old["status"], set()):
                raise ValueError("Invalid state transition")
            if status == "succeeded" and old["cancel_requested"]:
                status = "cancelled"
            db.execute(
                "UPDATE tasks SET status=?,updated_at=? WHERE id=?", (status, time.time(), task_id)
            )
            self._event(db, task_id, "status", {"status": status})
            return self._get(db, task_id)

    def cancel(self, task_id: str) -> dict:
        with self._connection(immediate=True) as db:
            old = self._get(db, task_id)
            if old["status"] == "queued":
                db.execute(
                    """UPDATE tasks SET status='cancelled',cancel_requested=1,
                            updated_at=?,cleanup_status='clean' WHERE id=?""",
                    (time.time(), task_id),
                )
                self._event(db, task_id, "status", {"status": "cancelled"})
            elif old["status"] in ACTIVE and not old["cancel_requested"]:
                db.execute(
                    "UPDATE tasks SET cancel_requested=1,updated_at=? WHERE id=?",
                    (time.time(), task_id),
                )
                self._event(db, task_id, "cancel_requested", {})
            else:
                self._event(db, task_id, "cancel", {"status": old["status"]})
            return self._get(db, task_id)

    def finish(
        self,
        task_id: str,
        status: str,
        result: dict | None = None,
        error: str | None = None,
        cleanup_status="clean",
    ) -> dict:
        if status not in TERMINAL or cleanup_status not in {"clean", "pending", "failed"}:
            raise ValueError("Invalid finish status")
        with self._connection(immediate=True) as db:
            old = self._get(db, task_id)
            if status not in NEXT.get(old["status"], set()):
                raise ValueError("Invalid state transition")
            if status == "succeeded" and old["cancel_requested"]:
                status = "cancelled"
            if cleanup_status != "clean" and status == "succeeded":
                status = "failed"
                error = error or "cleanup_failed"
            db.execute(
                """UPDATE tasks SET status=?,result=?,error=?,cleanup_status=?,
                        updated_at=? WHERE id=?""",
                (
                    status,
                    json.dumps(result) if result is not None else None,
                    error,
                    cleanup_status,
                    time.time(),
                    task_id,
                ),
            )
            self._event(db, task_id, "status", {"status": status})
            return self._get(db, task_id)

    def event(self, task_id: str, kind: str, payload: dict) -> None:
        with self._connection(immediate=True) as db:
            self._get(db, task_id)
            self._event(db, task_id, kind, payload)

    def events(self, task_id: str, after: int = 0) -> list[dict]:
        if after < 0:
            raise ValueError("Invalid event cursor")
        with self._connection() as db:
            self._get(db, task_id)
            rows = db.execute(
                """SELECT * FROM events WHERE task_id=? AND id>?
                                 ORDER BY id LIMIT 500""",
                (task_id, after),
            ).fetchall()
            return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]

    def recover_interrupted(self) -> list[str]:
        with self._connection(immediate=True) as db:
            rows = db.execute(
                "SELECT id,cancel_requested FROM tasks WHERE status IN ('preparing','running','verifying') ORDER BY created_at,rowid"
            ).fetchall()
            for row in rows:
                status = "cancelled" if row["cancel_requested"] else "failed"
                db.execute(
                    """UPDATE tasks SET status=?,error='worker_interrupted',
                            cleanup_status='pending',updated_at=? WHERE id=?""",
                    (status, time.time(), row["id"]),
                )
                self._event(
                    db, row["id"], "status", {"status": status, "error": "worker_interrupted"}
                )
            return [row["id"] for row in rows]

    def set_cleanup(self, task_id: str, status: str) -> None:
        if status not in {"clean", "pending", "failed"}:
            raise ValueError("Invalid cleanup status")
        with self._connection(immediate=True) as db:
            self._get(db, task_id)
            db.execute(
                "UPDATE tasks SET cleanup_status=?,updated_at=? WHERE id=?",
                (status, time.time(), task_id),
            )
            self._event(db, task_id, "cleanup", {"status": status})
