import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from sandboxcoder.api import create_app
from sandboxcoder.config import Settings


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.settings = Settings(data_dir=Path(self.temp.name))
        self.client = TestClient(create_app(self.settings))

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def test_public_catalog_and_submission(self):
        cases = self.client.get("/api/cases").json()
        self.assertEqual(len(cases), 10)
        self.assertNotIn("private_tests", str(cases))
        self.assertNotIn("reference_source", str(cases))
        response = self.client.post(
            "/api/tasks", json={"case_id": "slugify"}, headers={"Idempotency-Key": "one"}
        )
        self.assertEqual(response.status_code, 201)
        task = response.json()
        self.assertEqual(self.client.get(f"/api/tasks/{task['id']}").json()["id"], task["id"])
        self.assertEqual(self.client.get("/api/tasks").json()[0]["id"], task["id"])
        self.assertEqual(
            self.client.post(
                "/api/tasks", json={"case_id": "slugify"}, headers={"Idempotency-Key": "one"}
            ).json()["id"],
            task["id"],
        )
        self.assertEqual(
            self.client.post(
                "/api/tasks", json={"case_id": "clamp"}, headers={"Idempotency-Key": "one"}
            ).status_code,
            409,
        )

    def test_validation_and_local_origin(self):
        self.assertEqual(
            self.client.post("/api/tasks", json={"case_id": "missing"}).status_code, 404
        )
        self.assertEqual(
            self.client.post("/api/tasks", json={"case_id": "slugify", "x": 1}).status_code, 422
        )
        self.assertEqual(
            self.client.post(
                "/api/tasks", json={"case_id": "slugify"}, headers={"Origin": "http://evil.test"}
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                "/api/tasks", json={"case_id": "slugify"}, headers={"Origin": "http://[bad"}
            ).status_code,
            403,
        )
        self.assertEqual(self.client.get("/health", headers={"Host": "evil.test"}).status_code, 400)
        self.assertEqual(self.client.get("/api/tasks/nope").status_code, 404)
        self.assertEqual(self.client.get("/api/tasks?limit=0").status_code, 422)

    def test_cancel_retry_events_and_artifact_path(self):
        task = self.client.post("/api/tasks", json={"case_id": "slugify"}).json()
        tid = task["id"]
        self.assertEqual(self.client.post(f"/api/tasks/{tid}/cancel").json()["status"], "cancelled")
        result = self.client.get(f"/api/tasks/{tid}/artifacts/result.json")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["status"], "cancelled")
        self.assertEqual(self.client.post(f"/api/tasks/{tid}/retry").status_code, 201)
        self.assertTrue(self.client.get(f"/api/tasks/{tid}/events").json())
        self.assertEqual(self.client.get(f"/api/tasks/{tid}/events?after=-1").status_code, 422)
        self.assertEqual(
            self.client.get(f"/api/tasks/{tid}/artifacts/state.sqlite").status_code, 404
        )
        folder = self.settings.data_dir / "tasks" / tid
        folder.mkdir(parents=True)
        (folder / "patch.diff").write_text("diff")
        self.assertEqual(self.client.get(f"/api/tasks/{tid}/artifacts/patch.diff").text, "diff")

    def test_artifact_symlink_and_origin_port(self):
        task = self.client.post("/api/tasks", json={"case_id": "slugify"}).json()
        tid = task["id"]
        self.assertEqual(
            self.client.post(
                f"/api/tasks/{tid}/cancel", headers={"Origin": "http://testserver:80"}
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                f"/api/tasks/{tid}/cancel", headers={"Origin": "http://testserver"}
            ).status_code,
            200,
        )
        folder = self.settings.data_dir / "tasks" / tid
        folder.mkdir(parents=True)
        outside = self.settings.data_dir / "outside"
        outside.write_text("private")
        (folder / "patch.diff").symlink_to(outside)
        self.assertEqual(self.client.get(f"/api/tasks/{tid}/artifacts/patch.diff").status_code, 404)
        (folder / "patch.diff").unlink()
        folder.rmdir()
        (self.settings.data_dir / "patch.diff").write_text("private")
        folder.symlink_to(self.settings.data_dir, target_is_directory=True)
        self.assertEqual(self.client.get(f"/api/tasks/{tid}/artifacts/patch.diff").status_code, 404)


if __name__ == "__main__":
    unittest.main()
