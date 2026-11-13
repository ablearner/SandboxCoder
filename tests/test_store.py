import tempfile
import threading
import unittest
from itertools import pairwise
from pathlib import Path

from sandboxcoder.store import Store


class StoreTests(unittest.TestCase):
    def test_cleanup_candidates_include_old_terminal_tasks_only(self):
        task = self.store.submit("slugify")
        self.store.claim()
        self.store.finish(task["id"], "failed", cleanup_status="failed")
        for _ in range(100):
            self.store.submit("clamp")
        self.assertEqual([t["id"] for t in self.store.cleanup_candidates()], [task["id"]])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "state.sqlite"
        self.store = Store(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def test_idempotency_and_persistence(self):
        task = self.store.submit("slugify", "same")
        self.assertEqual(self.store.submit("slugify", "same")["id"], task["id"])
        with self.assertRaises(ValueError):
            self.store.submit("clamp", "same")
        self.assertEqual(Store(self.path).get(task["id"])["case_id"], "slugify")
        self.assertEqual(Store(self.path).list_tasks()[0]["id"], task["id"])

    def test_concurrent_claim_only_claims_once(self):
        task = self.store.submit("slugify")
        claimed = []
        threads = [
            threading.Thread(target=lambda: claimed.append(Store(self.path).claim()))
            for _ in range(8)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual([item["id"] for item in claimed if item], [task["id"]])

    def test_transitions_cancel_and_finish(self):
        task = self.store.submit("slugify")
        with self.assertRaises(ValueError):
            self.store.transition(task["id"], "running")
        self.store.claim()
        self.store.transition(task["id"], "running")
        self.store.transition(task["id"], "verifying")
        self.store.cancel(task["id"])
        done = self.store.finish(task["id"], "succeeded", {"ok": True})
        self.assertEqual(done["status"], "cancelled")
        self.assertEqual(done["result"], {"ok": True})
        with self.assertRaises(ValueError):
            self.store.transition(task["id"], "running")

    def test_cleanup_failure_prevents_success(self):
        task = self.store.submit("slugify")
        self.store.claim()
        self.store.transition(task["id"], "running")
        self.store.transition(task["id"], "verifying")
        done = self.store.finish(task["id"], "succeeded", cleanup_status="failed")
        self.assertEqual((done["status"], done["cleanup_status"]), ("failed", "failed"))

    def test_recovery_and_events(self):
        active = self.store.submit("slugify")
        self.store.claim()
        queued = self.store.submit("clamp")
        self.assertEqual(self.store.recover_interrupted(), [active["id"]])
        self.assertEqual(self.store.get(active["id"])["error"], "worker_interrupted")
        self.assertEqual(self.store.get(queued["id"])["status"], "queued")
        events = self.store.events(active["id"])
        self.assertTrue(all(a["id"] < b["id"] for a, b in pairwise(events)))
        self.assertEqual(self.store.events(active["id"], events[-1]["id"]), [])
        self.store.set_cleanup(active["id"], "clean")
        self.assertEqual(self.store.get(active["id"])["cleanup_status"], "clean")

    def test_recovery_honors_cancellation_and_queue_bound(self):
        active = self.store.submit("slugify")
        self.store.claim()
        self.store.cancel(active["id"])
        self.assertEqual(self.store.recover_interrupted(), [active["id"]])
        self.assertEqual(self.store.get(active["id"])["status"], "cancelled")
        for _ in range(100):
            self.store.submit("clamp")
        with self.assertRaises(ValueError):
            self.store.submit("clamp")

    def test_event_page_is_bounded_and_terminal_cancel_is_logged(self):
        task = self.store.submit("slugify")
        for index in range(510):
            self.store.event(task["id"], "step", {"index": index})
        page = self.store.events(task["id"])
        self.assertEqual(len(page), 500)
        self.assertEqual(len(self.store.events(task["id"], page[-1]["id"])), 11)
        self.store.cancel(task["id"])
        count = len(self.store.events(task["id"], page[-1]["id"]))
        self.store.cancel(task["id"])
        self.assertEqual(len(self.store.events(task["id"], page[-1]["id"])), count + 1)


if __name__ == "__main__":
    unittest.main()
