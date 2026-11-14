import json

from fastapi.testclient import TestClient

from sandboxcoder.api import create_app
from sandboxcoder.config import Settings


def test_integrated_projects_sse_resume_and_retry(tmp_path):
    app = create_app(Settings(data_dir=tmp_path))
    with TestClient(app) as client:
        project = client.post("/api/projects", json={"name": "demo"}).json()
        session = client.post(f"/api/projects/{project['id']}/sessions", json={}).json()
        task = client.post(
            f"/api/sessions/{session['id']}/messages", json={"content": "hello"}
        ).json()
        cancelled = client.post(f"/api/tasks/{task['id']}/cancel")
        assert cancelled.json()["status"] == "cancelled"
        response = client.get(f"/api/tasks/{task['id']}/stream")
        assert response.status_code == 200
        events = [
            json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
        ]
        assert events[-1]["payload"]["status"] == "cancelled"
        last = events[-1]["id"]
        assert (
            client.get(f"/api/tasks/{task['id']}/stream", headers={"Last-Event-ID": str(last)}).text
            == ""
        )
        retry = client.post(f"/api/tasks/{task['id']}/retry")
        assert retry.status_code == 201
        assert retry.json()["kind"] == "chat"
        assert retry.json()["session_id"] == session["id"]


def test_request_body_bound(tmp_path):
    with TestClient(create_app(Settings(data_dir=tmp_path))) as client:
        response = client.post("/api/projects", content=b"x" * (8 * 1024 * 1024 + 1))
        assert response.status_code == 413
