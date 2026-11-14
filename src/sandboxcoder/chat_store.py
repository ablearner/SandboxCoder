"""Durable projects and conversations sharing the legacy task queue."""

import json
import time
from uuid import uuid4

from .store import ACTIVE, NEXT, TERMINAL, Store
from .workspace import validate_files


def _label(value, maximum):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum or "\x00" in value:
        raise ValueError("Invalid text")
    return value.strip()


def _command(value):
    if not isinstance(value, str) or len(value) > 1000 or "\x00" in value:
        raise ValueError("Invalid test command")
    return value


class ChatStore(Store):
    def __init__(self, path):
        super().__init__(path)
        with self._connection(immediate=True) as db:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
            for name, definition in {
                "kind": "TEXT NOT NULL DEFAULT 'catalog'",
                "session_id": "TEXT",
                "prompt": "TEXT",
                "mode": "TEXT",
                "base_revision": "INTEGER",
            }.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")
            db.execute("""CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, revision INTEGER NOT NULL,
                test_command TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS revisions (
                project_id TEXT NOT NULL, revision INTEGER NOT NULL, files TEXT NOT NULL,
                task_id TEXT, created_at REAL NOT NULL,
                PRIMARY KEY(project_id,revision), FOREIGN KEY(project_id) REFERENCES projects(id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, project_id TEXT NOT NULL, title TEXT NOT NULL,
                created_at REAL NOT NULL, updated_at REAL NOT NULL,
                FOREIGN KEY(project_id) REFERENCES projects(id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
                task_id TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('user','assistant')),
                content TEXT NOT NULL, created_at REAL NOT NULL,
                UNIQUE(task_id,role), FOREIGN KEY(session_id) REFERENCES sessions(id),
                FOREIGN KEY(task_id) REFERENCES tasks(id))""")
            db.execute(
                "CREATE INDEX IF NOT EXISTS sessions_project ON sessions(project_id,updated_at)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS messages_session ON messages(session_id,id)")

    @staticmethod
    def _project(db, project_id, revision=None):
        row = db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise KeyError("Project not found")
        data = dict(row)
        rev = data["revision"] if revision is None else revision
        snap = db.execute(
            "SELECT files FROM revisions WHERE project_id=? AND revision=?", (project_id, rev)
        ).fetchone()
        if snap is None:
            raise KeyError("Revision not found")
        data["revision"] = rev
        data["files"] = json.loads(snap["files"])
        return data

    @staticmethod
    def _require_idle(db, project_id):
        found = db.execute(
            """SELECT 1 FROM tasks t JOIN sessions s ON s.id=t.session_id
            WHERE s.project_id=? AND t.kind='chat' AND t.status IN ('queued','preparing','running','verifying')
            LIMIT 1""",
            (project_id,),
        ).fetchone()
        if found:
            raise ValueError("Project is busy")

    @staticmethod
    def _session_row(db, session_id):
        row = db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            raise KeyError("Session not found")
        return dict(row)

    @staticmethod
    def _reply(db, task, content):
        db.execute(
            """INSERT OR IGNORE INTO messages(session_id,task_id,role,content,created_at)
            VALUES(?,?,'assistant',?,?)""",
            (task["session_id"], task["id"], content, time.time()),
        )
        db.execute("UPDATE sessions SET updated_at=? WHERE id=?", (time.time(), task["session_id"]))

    def create_project(self, name, files, test_command=""):
        name, files, test_command = _label(name, 100), validate_files(files), _command(test_command)
        project_id, now = str(uuid4()), time.time()
        with self._connection(immediate=True) as db:
            db.execute(
                "INSERT INTO projects VALUES(?,?,?,?,?,?)",
                (project_id, name, 0, test_command, now, now),
            )
            db.execute(
                "INSERT INTO revisions VALUES(?,?,?,?,?)",
                (project_id, 0, json.dumps(files), None, now),
            )
            return self._project(db, project_id)

    def projects(self):
        with self._connection() as db:
            rows = db.execute("""SELECT p.*, r.files AS snapshot FROM projects p JOIN revisions r
                ON r.project_id=p.id AND r.revision=p.revision
                ORDER BY p.updated_at DESC,p.rowid DESC LIMIT 100""").fetchall()
            return [
                {
                    **{
                        k: row[k]
                        for k in (
                            "id",
                            "name",
                            "revision",
                            "test_command",
                            "created_at",
                            "updated_at",
                        )
                    },
                    "file_count": len(json.loads(row["snapshot"])),
                }
                for row in rows
            ]

    def project(self, project_id, revision=None):
        with self._connection() as db:
            return self._project(db, project_id, revision)

    def update_project(self, project_id, expected_revision, *, files=None, test_command=None):
        if files is not None:
            files = validate_files(files)
        if test_command is not None:
            test_command = _command(test_command)
        with self._connection(immediate=True) as db:
            current = self._project(db, project_id)
            self._require_idle(db, project_id)
            if expected_revision != current["revision"]:
                raise ValueError("Workspace conflict")
            files = current["files"] if files is None else files
            command = current["test_command"] if test_command is None else test_command
            revision, now = expected_revision + 1, time.time()
            db.execute(
                "UPDATE projects SET revision=?,test_command=?,updated_at=? WHERE id=?",
                (revision, command, now, project_id),
            )
            db.execute(
                "INSERT INTO revisions VALUES(?,?,?,?,?)",
                (project_id, revision, json.dumps(files), None, now),
            )
            return self._project(db, project_id)

    def revisions(self, project_id):
        with self._connection() as db:
            self._project(db, project_id)
            rows = db.execute(
                """SELECT revision,task_id,created_at,files FROM revisions
                WHERE project_id=? ORDER BY revision DESC""",
                (project_id,),
            ).fetchall()
            return [
                {
                    "revision": row["revision"],
                    "task_id": row["task_id"],
                    "created_at": row["created_at"],
                    "file_count": len(json.loads(row["files"])),
                }
                for row in rows
            ]

    def restore(self, project_id, revision, expected_revision):
        files = self.project(project_id, revision)["files"]
        return self.update_project(project_id, expected_revision, files=files)

    def create_session(self, project_id, title="新对话"):
        title = _label(title, 100)
        with self._connection(immediate=True) as db:
            self._project(db, project_id)
            session_id, now = str(uuid4()), time.time()
            db.execute(
                "INSERT INTO sessions VALUES(?,?,?,?,?)", (session_id, project_id, title, now, now)
            )
            return self._session_row(db, session_id)

    def sessions(self, project_id):
        with self._connection() as db:
            self._project(db, project_id)
            return [
                dict(row)
                for row in db.execute(
                    """SELECT * FROM sessions WHERE project_id=?
                ORDER BY updated_at DESC,rowid DESC LIMIT 100""",
                    (project_id,),
                )
            ]

    def messages(self, session_id):
        with self._connection() as db:
            self._session_row(db, session_id)
            rows = db.execute(
                """SELECT * FROM (SELECT * FROM messages WHERE session_id=?
                ORDER BY id DESC LIMIT 200) ORDER BY id""",
                (session_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def session(self, session_id):
        with self._connection() as db:
            db.execute("BEGIN")
            data = self._session_row(db, session_id)
            active = db.execute(
                """SELECT t.* FROM tasks t JOIN sessions s ON s.id=t.session_id
                WHERE s.project_id=? AND t.kind='chat'
                AND t.status IN ('queued','preparing','running','verifying')
                ORDER BY t.created_at DESC LIMIT 1""",
                (data["project_id"],),
            ).fetchone()
            data["messages"] = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM (SELECT * FROM messages WHERE session_id=? ORDER BY id DESC LIMIT 200) ORDER BY id",
                    (session_id,),
                ).fetchall()
            ]
        data["active_task"] = self._task(active) if active else None
        return data

    def submit_turn(self, session_id, content, mode="code", idempotency_key=None):
        if (
            not isinstance(content, str)
            or not content.strip()
            or len(content) > 20000
            or "\x00" in content
        ):
            raise ValueError("Invalid message")
        if mode not in {"plan", "code"}:
            raise ValueError("Invalid mode")
        if idempotency_key is not None and (
            not isinstance(idempotency_key, str)
            or not 1 <= len(idempotency_key) <= 200
            or any(ord(char) < 32 or ord(char) == 127 for char in idempotency_key)
        ):
            raise ValueError("Invalid Idempotency-Key")
        with self._connection(immediate=True) as db:
            session = self._session_row(db, session_id)
            if idempotency_key is not None:
                previous = db.execute(
                    "SELECT * FROM tasks WHERE idempotency_key=?", (idempotency_key,)
                ).fetchone()
                if previous:
                    if (
                        previous["kind"],
                        previous["session_id"],
                        previous["prompt"],
                        previous["mode"],
                    ) != ("chat", session_id, content, mode):
                        raise ValueError("Idempotency key conflict")
                    return self._task(previous)
            self._require_idle(db, session["project_id"])
            if db.execute("SELECT COUNT(*) FROM tasks WHERE status='queued'").fetchone()[0] >= 100:
                raise ValueError("Queue is full")
            revision = self._project(db, session["project_id"])["revision"]
            task_id, now = str(uuid4()), time.time()
            db.execute(
                """INSERT INTO tasks(id,case_id,status,created_at,updated_at,idempotency_key,
                kind,session_id,prompt,mode,base_revision) VALUES(?,?,'queued',?,?,?,?,?,?,?,?)""",
                (
                    task_id,
                    "__chat__",
                    now,
                    now,
                    idempotency_key,
                    "chat",
                    session_id,
                    content,
                    mode,
                    revision,
                ),
            )
            db.execute(
                "INSERT INTO messages(session_id,task_id,role,content,created_at) VALUES(?,?,'user',?,?)",
                (session_id, task_id, content, now),
            )
            db.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, session_id))
            self._event(db, task_id, "status", {"status": "queued"})
            return self._get(db, task_id)

    def finish_turn(
        self, task_id, status, *, reply, files=None, result=None, error=None, cleanup_status="clean"
    ):
        if status not in TERMINAL or cleanup_status not in {"clean", "pending", "failed"}:
            raise ValueError("Invalid finish status")
        if not isinstance(reply, str) or len(reply) > 20000 or "\x00" in reply:
            raise ValueError("Invalid reply")
        with self._connection(immediate=True) as db:
            old = self._get(db, task_id)
            if old["kind"] != "chat" or status not in NEXT.get(old["status"], set()):
                raise ValueError("Invalid state transition")
            session = self._session_row(db, old["session_id"])
            project = self._project(db, session["project_id"])
            if cleanup_status != "clean":
                status, error = "failed", "cleanup_failed"
                reply = "清理失败，项目文件未更改。"
            elif old["cancel_requested"]:
                status, error, reply = "cancelled", "cancelled", "已取消，项目文件未更改。"
            elif status == "succeeded" and old["base_revision"] != project["revision"]:
                status, error = "failed", "workspace_conflict"
                reply = "工作区版本冲突，项目文件未更改。"
            if status == "succeeded" and old["mode"] == "code" and files is not None:
                try:
                    files = validate_files(files)
                except ValueError:
                    status, error, reply = (
                        "failed",
                        "invalid_workspace",
                        "工作区文件校验失败，项目文件未更改。",
                    )
            revision = project["revision"]
            if (
                status == "succeeded"
                and old["mode"] == "code"
                and files is not None
                and files != project["files"]
            ):
                revision += 1
                now = time.time()
                db.execute(
                    "UPDATE projects SET revision=?,updated_at=? WHERE id=?",
                    (revision, now, project["id"]),
                )
                db.execute(
                    "INSERT INTO revisions VALUES(?,?,?,?,?)",
                    (project["id"], revision, json.dumps(files), task_id, now),
                )
            result = {**(result or {}), "workspace_revision": revision}
            db.execute(
                """UPDATE tasks SET status=?,result=?,error=?,cleanup_status=?,updated_at=?
                WHERE id=?""",
                (status, json.dumps(result), error, cleanup_status, time.time(), task_id),
            )
            self._reply(db, old, reply)
            self._event(db, task_id, "status", {"status": status})
            return self._get(db, task_id)

    def cancel(self, task_id):
        task = self.get(task_id)
        if task["kind"] != "chat":
            return super().cancel(task_id)
        with self._connection(immediate=True) as db:
            old = self._get(db, task_id)
            if old["status"] == "queued":
                db.execute(
                    """UPDATE tasks SET status='cancelled',cancel_requested=1,
                    cleanup_status='clean',updated_at=? WHERE id=?""",
                    (time.time(), task_id),
                )
                self._reply(db, old, "已取消，项目文件未更改。")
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

    def recover_interrupted(self):
        with self._connection(immediate=True) as db:
            rows = db.execute("""SELECT * FROM tasks WHERE status IN ('preparing','running','verifying')
                ORDER BY created_at,rowid""").fetchall()
            for row in rows:
                status = "cancelled" if row["cancel_requested"] else "failed"
                db.execute(
                    """UPDATE tasks SET status=?,error='worker_interrupted',
                    cleanup_status='pending',updated_at=? WHERE id=?""",
                    (status, time.time(), row["id"]),
                )
                if row["kind"] == "chat":
                    self._reply(db, row, "执行已中断，可以继续对话。")
                self._event(
                    db, row["id"], "status", {"status": status, "error": "worker_interrupted"}
                )
            # Repair a previous startup that reached terminal state before a reply existed.
            missing = db.execute("""SELECT t.* FROM tasks t LEFT JOIN messages m
                ON m.task_id=t.id AND m.role='assistant' WHERE t.kind='chat'
                AND t.status IN ('succeeded','failed','cancelled') AND m.id IS NULL""").fetchall()
            for row in missing:
                self._reply(db, row, "执行已中断，可以继续对话。")
            return [row["id"] for row in rows]
