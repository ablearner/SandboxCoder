import io
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient

from sandboxcoder.chat_api import create_chat_router
from sandboxcoder.chat_store import ChatStore


def client(tmp_path):
    app = FastAPI()
    app.include_router(create_chat_router(None, ChatStore(tmp_path / "db.sqlite")))
    return TestClient(app)


def test_project_file_edit_revision_and_export(tmp_path):
    api = client(tmp_path)
    created = api.post("/api/projects", json={"name": "Demo", "files": {"nested/a.txt": "one"}})
    assert created.status_code == 201
    project = created.json()
    project_id = project["id"]
    assert api.get(f"/api/projects/{project_id}/files", params={"path": "nested/a.txt"}).json() == {
        "path": "nested/a.txt",
        "content": "one",
        "revision": 0,
    }
    edited = api.put(
        f"/api/projects/{project_id}/files",
        json={"path": "nested/a.txt", "content": "two", "expected_revision": 0},
    )
    assert edited.status_code == 200
    assert edited.json()["revision"] == 1
    assert (
        api.put(
            f"/api/projects/{project_id}/files",
            json={"path": "nested/a.txt", "content": "stale", "expected_revision": 0},
        ).status_code
        == 409
    )
    exported = api.get(f"/api/projects/{project_id}/export.zip")
    assert exported.status_code == 200
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        assert archive.namelist() == ["nested/a.txt"]
        assert archive.read("nested/a.txt") == b"two"
    assert "project.zip" in exported.headers["content-disposition"]


def test_zip_import_filters_secrets_and_rejects_traversal(tmp_path):
    api = client(tmp_path)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("src/main.py", "print(1)\n")
        archive.writestr(".env", "secret")
    response = api.post("/api/projects/import?name=Imported", content=stream.getvalue())
    assert response.status_code == 201
    assert response.json()["project"]["files"] == {"src/main.py": "print(1)\n"}
    assert response.json()["skipped"] == [".env"]
    bad = io.BytesIO()
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("../escape.txt", "bad")
    assert api.post("/api/projects/import?name=Bad", content=bad.getvalue()).status_code == 422
    assert api.get("/api/projects/nope/export.zip").status_code == 404


def test_session_turn_and_invalid_requests(tmp_path):
    api = client(tmp_path)
    project = api.post("/api/projects", json={"name": "Demo", "files": {}}).json()
    project_id = project["id"]
    session = api.post(f"/api/projects/{project_id}/sessions", json={}).json()
    turn = api.post(
        f"/api/sessions/{session['id']}/messages",
        json={"content": "hello"},
        headers={"Idempotency-Key": "same"},
    )
    assert turn.status_code == 201
    assert turn.json()["kind"] == "chat"
    assert (
        api.post(
            f"/api/sessions/{session['id']}/messages",
            json={"content": "hello"},
            headers={"Idempotency-Key": "same"},
        ).json()["id"]
        == turn.json()["id"]
    )
    assert (
        api.post(
            f"/api/sessions/{session['id']}/messages", json={"content": "different"}
        ).status_code
        == 409
    )
    assert (
        api.post(
            f"/api/sessions/{session['id']}/messages", json={"content": "ok", "extra": 1}
        ).status_code
        == 422
    )
    assert (
        api.get(f"/api/sessions/{session['id']}").json()["active_task"]["id"] == turn.json()["id"]
    )


def test_restore_config_patch_delete_and_path_boundary(tmp_path):
    api = client(tmp_path)
    project = api.post("/api/projects", json={"name": "Demo", "files": {"a.txt": "old"}}).json()
    project_id = project["id"]
    assert api.get("/api/projects").json()[0]["file_count"] == 1
    assert (
        api.put(
            f"/api/projects/{project_id}/files",
            json={"path": "../outside", "content": "bad", "expected_revision": 0},
        ).status_code
        == 422
    )
    assert (
        api.get(f"/api/projects/{project_id}/files", params={"path": "../outside"}).status_code
        == 422
    )
    patched = api.patch(
        f"/api/projects/{project_id}",
        json={"expected_revision": 0, "test_command": "python -m unittest"},
    )
    assert patched.status_code == 200
    assert patched.json()["revision"] == 1
    assert (
        api.patch(
            f"/api/projects/{project_id}", json={"expected_revision": True, "test_command": ""}
        ).status_code
        == 422
    )
    deleted = api.delete(
        f"/api/projects/{project_id}/files", params={"path": "a.txt", "expected_revision": 1}
    )
    assert deleted.status_code == 200
    assert deleted.json()["files"] == {}
    restored = api.post(
        f"/api/projects/{project_id}/restore", json={"revision": 0, "expected_revision": 2}
    )
    assert restored.status_code == 200
    assert restored.json()["files"] == {"a.txt": "old"}
    assert [
        item["revision"] for item in api.get(f"/api/projects/{project_id}/revisions").json()
    ] == [3, 2, 1, 0]


def test_delete_checks_stale_revision_before_missing_file(tmp_path):
    api = client(tmp_path)
    project = api.post("/api/projects", json={"name": "p", "files": {"a.txt": "a"}}).json()
    url = f"/api/projects/{project['id']}/files"
    assert api.delete(url, params={"path": "a.txt", "expected_revision": 0}).status_code == 200
    assert api.delete(url, params={"path": "a.txt", "expected_revision": 0}).status_code == 409
