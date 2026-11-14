"""Local operator HTTP API."""

import asyncio
import json
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .catalog import CASES, list_cases
from .chat_api import create_chat_router
from .chat_store import ChatStore as Store
from .config import Settings

ARTIFACTS = {"patch.diff", "result.json", "trajectory.json", "verification.txt"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "testserver"}


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str


def _task_id(value: str) -> str:
    try:
        parsed = UUID(value)
    except ValueError:
        raise HTTPException(404, "Task not found") from None
    if str(parsed) != value:
        raise HTTPException(404, "Task not found")
    return value


def _get(store: Store, task_id: str):
    try:
        return store.get(_task_id(task_id))
    except KeyError:
        raise HTTPException(404, "Task not found") from None


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = Store(settings.db_path)
    app = FastAPI(title="SandboxCoder", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(LOCAL_HOSTS))
    app.state.store = store
    app.include_router(create_chat_router(settings, store))
    app.mount("/assets", StaticFiles(directory=Path(__file__).parent / "static"), name="assets")

    @app.middleware("http")
    async def local_origin(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            if origin:
                try:
                    parts = urlsplit(origin)
                    origin_host = parts.hostname
                except ValueError:
                    return JSONResponse({"detail": "Foreign Origin"}, status_code=403)
                host = request.headers.get("host", "")
                if (
                    parts.scheme != request.url.scheme
                    or parts.netloc != host
                    or origin_host not in LOCAL_HOSTS
                    or parts.path
                    or parts.query
                    or parts.fragment
                ):
                    return JSONResponse({"detail": "Foreign Origin"}, status_code=403)
            chunks, total = [], 0
            async for chunk in request.stream():
                total += len(chunk)
                if total > 8 * 1024 * 1024:
                    return JSONResponse({"detail": "Request body too large"}, status_code=413)
                chunks.append(chunk)
            request._body = b"".join(chunks)
        return await call_next(request)

    @app.get("/", response_class=HTMLResponse)
    @app.get("/benchmarks", response_class=HTMLResponse)
    def index(request: Request):
        filename = "index.html" if request.url.path == "/benchmarks" else "workbench.html"
        page = Path(__file__).parent / "static" / filename
        return HTMLResponse(
            page.read_text(),
            headers={
                "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; connect-src 'self'; object-src 'none'; base-uri 'none'"
            },
        )

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/cases")
    def cases():
        return list_cases()

    @app.get("/api/tasks")
    def tasks(limit: int = Query(100, ge=1, le=100)):
        return store.list_tasks(limit)

    @app.post("/api/tasks", status_code=201)
    def submit(body: Submission, idempotency_key: str | None = Header(None)):
        if body.case_id not in CASES:
            raise HTTPException(404, "Case not found")
        if idempotency_key is not None and (
            not 1 <= len(idempotency_key) <= 200
            or any(ord(c) < 32 or ord(c) == 127 for c in idempotency_key)
        ):
            raise HTTPException(422, "Invalid Idempotency-Key")
        try:
            return store.submit(body.case_id, idempotency_key)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/tasks/{task_id}")
    def task(task_id: str):
        return _get(store, task_id)

    @app.post("/api/tasks/{task_id}/cancel")
    def cancel(task_id: str):
        _get(store, task_id)
        return store.cancel(task_id)

    @app.post("/api/tasks/{task_id}/retry", status_code=201)
    def retry(task_id: str):
        old = _get(store, task_id)
        if old["status"] not in {"succeeded", "failed", "cancelled"}:
            raise HTTPException(409, "Task is not terminal")
        try:
            if old.get("kind") == "chat":
                return store.submit_turn(old["session_id"], old["prompt"], old["mode"])
            return store.submit(old["case_id"])
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/tasks/{task_id}/events")
    def events(task_id: str, after: int = Query(0, ge=0)):
        _get(store, task_id)
        return store.events(task_id, after)

    @app.get("/api/tasks/{task_id}/stream")
    async def stream(task_id: str, request: Request, after: int = Query(0, ge=0)):
        _get(store, task_id)
        try:
            cursor = max(after, int(request.headers.get("last-event-id", "0")))
            if cursor < 0:
                raise ValueError()
        except ValueError:
            raise HTTPException(422, "Invalid event cursor") from None

        async def generate():
            nonlocal cursor
            while not await request.is_disconnected():
                batch = await asyncio.to_thread(store.events, task_id, cursor)
                for entry in batch:
                    cursor = entry["id"]
                    yield f"id: {cursor}\ndata: {json.dumps(entry, ensure_ascii=False)}\n\n"
                if len(batch) == 500:
                    continue
                current = await asyncio.to_thread(store.get, task_id)
                if current["status"] in {"succeeded", "failed", "cancelled"}:
                    # Re-read after observing terminal state to include its committed event.
                    remaining = await asyncio.to_thread(store.events, task_id, cursor)
                    if remaining:
                        continue
                    break
                yield ": keepalive\n\n"
                await asyncio.sleep(0.4)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/tasks/{task_id}/artifacts/{name}")
    def artifact(task_id: str, name: str):
        task = _get(store, task_id)
        if name not in ARTIFACTS:
            raise HTTPException(404, "Artifact not found")
        if name == "result.json":
            # SQLite is authoritative, including queued cancellation and crash recovery.
            # Avoid stale or absent disk snapshots after a state/cleanup transaction.
            return JSONResponse(
                task, headers={"Content-Disposition": 'attachment; filename="result.json"'}
            )
        base = (settings.data_dir / "tasks").resolve()
        root = base / task_id
        if root.is_symlink() or root.resolve().parent != base:
            raise HTTPException(404, "Artifact not found")
        file = root / name
        if file.is_symlink() or not file.is_file() or file.resolve().parent != root:
            raise HTTPException(404, "Artifact not found")
        return FileResponse(file, filename=name)

    return app
