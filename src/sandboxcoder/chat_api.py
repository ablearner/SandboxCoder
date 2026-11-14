"""HTTP routes for durable project workspaces and conversations."""

from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from .chat_store import ChatStore
from .workspace import MAX_ZIP_BYTES, archive_files, import_zip, valid_path


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateProject(StrictBody):
    name: str
    files: dict[str, str] = Field(default_factory=dict)
    test_command: str = ""


class PatchProject(StrictBody):
    expected_revision: int = Field(ge=0, strict=True)
    test_command: str


class PutFile(StrictBody):
    path: str
    content: str
    expected_revision: int = Field(ge=0, strict=True)


class Restore(StrictBody):
    revision: int = Field(ge=0, strict=True)
    expected_revision: int = Field(ge=0, strict=True)


class CreateSession(StrictBody):
    title: str = "新对话"


class Turn(StrictBody):
    content: str
    mode: str = "code"


def _uuid(value, noun):
    try:
        if str(UUID(value)) == value:
            return value
    except (ValueError, AttributeError, TypeError):
        pass
    raise HTTPException(404, f"{noun} not found")


def _error(exc):
    if isinstance(exc, KeyError):
        raise HTTPException(404, str(exc.args[0])) from None
    detail = str(exc)
    if any(word in detail.lower() for word in ("busy", "conflict", "queue is full")):
        raise HTTPException(409, detail) from None
    raise HTTPException(422, detail) from None


def _call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except (KeyError, ValueError) as exc:
        _error(exc)


def create_chat_router(settings, store: ChatStore | None = None) -> APIRouter:
    if store is None:
        store = ChatStore(settings.db_path)
    router = APIRouter()

    @router.get("/api/projects")
    def projects():
        return store.projects()

    @router.post("/api/projects", status_code=201)
    def create_project(body: CreateProject):
        return _call(store.create_project, body.name, body.files, body.test_command)

    @router.post("/api/projects/import", status_code=201)
    async def import_project(request: Request, name: str, test_command: str = ""):
        body = await request.body()
        if len(body) > MAX_ZIP_BYTES:
            raise HTTPException(422, "ZIP exceeds 4 MiB")
        try:
            files, skipped = import_zip(body)
            project = store.create_project(name, files, test_command)
        except (KeyError, ValueError) as exc:
            _error(exc)
        return {"project": project, "skipped": skipped}

    @router.get("/api/projects/{project_id}")
    def project(project_id: str):
        return _call(store.project, _uuid(project_id, "Project"))

    @router.patch("/api/projects/{project_id}")
    def patch_project(project_id: str, body: PatchProject):
        return _call(
            store.update_project,
            _uuid(project_id, "Project"),
            body.expected_revision,
            test_command=body.test_command,
        )

    @router.get("/api/projects/{project_id}/files")
    def get_file(project_id: str, path: str):
        project = _call(store.project, _uuid(project_id, "Project"))
        path = _call(valid_path, path)
        if path not in project["files"]:
            raise HTTPException(404, "File not found")
        return {"path": path, "content": project["files"][path], "revision": project["revision"]}

    @router.put("/api/projects/{project_id}/files")
    def put_file(project_id: str, body: PutFile):
        project_id = _uuid(project_id, "Project")
        project = _call(store.project, project_id)
        files = {**project["files"], body.path: body.content}
        return _call(store.update_project, project_id, body.expected_revision, files=files)

    @router.delete("/api/projects/{project_id}/files")
    def delete_file(project_id: str, path: str, expected_revision: int):
        project_id = _uuid(project_id, "Project")
        project = _call(store.project, project_id)
        path = _call(valid_path, path)
        if project["revision"] != expected_revision:
            raise HTTPException(409, "Workspace revision conflict")
        if path not in project["files"]:
            raise HTTPException(404, "File not found")
        files = dict(project["files"])
        del files[path]
        return _call(store.update_project, project_id, expected_revision, files=files)

    @router.get("/api/projects/{project_id}/revisions")
    def revisions(project_id: str):
        return _call(store.revisions, _uuid(project_id, "Project"))

    @router.post("/api/projects/{project_id}/restore")
    def restore(project_id: str, body: Restore):
        return _call(
            store.restore, _uuid(project_id, "Project"), body.revision, body.expected_revision
        )

    @router.get("/api/projects/{project_id}/export.zip")
    def export_project(project_id: str):
        project = _call(store.project, _uuid(project_id, "Project"))
        return Response(
            archive_files(project["files"]),
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="project.zip"'},
        )

    @router.get("/api/projects/{project_id}/sessions")
    def sessions(project_id: str):
        return _call(store.sessions, _uuid(project_id, "Project"))

    @router.post("/api/projects/{project_id}/sessions", status_code=201)
    def create_session(project_id: str, body: CreateSession):
        return _call(store.create_session, _uuid(project_id, "Project"), body.title)

    @router.get("/api/sessions/{session_id}")
    def session(session_id: str):
        return _call(store.session, _uuid(session_id, "Session"))

    @router.post("/api/sessions/{session_id}/messages", status_code=201)
    def submit_turn(session_id: str, body: Turn, idempotency_key: str | None = Header(None)):
        return _call(
            store.submit_turn,
            _uuid(session_id, "Session"),
            body.content,
            body.mode,
            idempotency_key,
        )

    return router
