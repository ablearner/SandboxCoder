"""Reproducible Docker catalog / paid HTTP acceptance. Run from the repository root."""

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from sandboxcoder.catalog import CASES
from sandboxcoder.config import Settings
from sandboxcoder.runtime import DockerManager
from sandboxcoder.verifier import verify_source


def catalog():
    settings = Settings(data_dir=Path(".data/catalog-acceptance"))
    manager = DockerManager(settings)
    rows = []
    try:
        for case in CASES.values():
            baseline = verify_source(manager, case.id, case, case.source)
            fixed = verify_source(manager, case.id, case, case.reference_source)
            row = {
                "case_id": case.id,
                "baseline_passed": baseline["passed"],
                "reference_passed": fixed["passed"],
                "tests_run": fixed["tests_run"],
            }
            rows.append(row)
            print(json.dumps(row), flush=True)
        return {
            "mode": "catalog",
            "rows": rows,
            "passed": all(not r["baseline_passed"] and r["reference_passed"] for r in rows),
            "remaining_containers": len(manager.owned_containers()),
        }
    finally:
        manager.cleanup_all()
        manager.client.close()


def live(url):
    # This path ONLY submits HTTP tasks. No references, mocks or bypass of the Worker.
    with httpx.Client(base_url=url, timeout=10, trust_env=False) as client:
        response = client.get("/api/cases")
        response.raise_for_status()
        cases = response.json()
        pending = {}
        for case in cases:
            response = client.post("/api/tasks", json={"case_id": case["id"]})
            response.raise_for_status()
            task = response.json()
            pending[task["id"]] = case["id"]
        rows = []
        deadline = time.monotonic() + 240 * len(cases)
        while pending:
            if time.monotonic() > deadline:
                for task_id in pending:
                    client.post(f"/api/tasks/{task_id}/cancel")
                raise RuntimeError("Acceptance timed out; pending tasks cancelled")
            for task_id in list(pending):
                response = client.get(f"/api/tasks/{task_id}")
                response.raise_for_status()
                task = response.json()
                if task["status"] not in {"succeeded", "failed", "cancelled"}:
                    continue
                result = task["result"] or {}
                agent = result.get("agent", {})
                verification = result.get("verification", {})
                row = {
                    "case_id": task["case_id"],
                    "task_id": task_id,
                    "status": task["status"],
                    "error": task["error"],
                    "cleanup_status": task["cleanup_status"],
                    "model": result.get("model"),
                    "seconds": result.get("seconds"),
                    "sandbox_start_seconds": result.get("sandbox_start_seconds"),
                    "api_calls": agent.get("api_calls"),
                    "total_tokens": agent.get("total_tokens"),
                    "tests_run": verification.get("tests_run"),
                    "behavioral_checks": verification.get("behavioral_checks"),
                    "behavioral_passed": verification.get("behavioral_passed"),
                    "provider_statuses": [
                        call.get("status") for call in agent.get("provider_calls", [])
                    ],
                    "image_id": result.get("image_id"),
                    "baseline_commit": result.get("baseline_commit"),
                    "independent_sandboxes": bool(verification.get("sandbox_id"))
                    and result.get("repair_sandbox_id") != verification.get("sandbox_id"),
                }
                rows.append(row)
                print(json.dumps(row), flush=True)
                del pending[task_id]
            if pending:
                time.sleep(1)
        return {
            "mode": "live",
            "rows": rows,
            "passed": all(
                r["status"] == "succeeded"
                and r["cleanup_status"] == "clean"
                and r["api_calls"]
                and r["behavioral_passed"]
                and r["independent_sandboxes"]
                for r in rows
            ),
        }


def cancel(url):
    with httpx.Client(base_url=url, timeout=10, trust_env=False) as client:
        response = client.post("/api/tasks", json={"case_id": "slugify"})
        response.raise_for_status()
        task_id = response.json()["id"]
        deadline = time.monotonic() + 60
        calls = []
        while time.monotonic() < deadline:
            events = client.get(f"/api/tasks/{task_id}/events").json()
            calls = [
                event
                for event in events
                if event["kind"] == "model.call" and event["payload"]["status"] == 200
            ]
            if calls:
                break
            time.sleep(0.05)
        start = time.monotonic()
        client.post(f"/api/tasks/{task_id}/cancel").raise_for_status()
        while time.monotonic() - start < 15:
            task = client.get(f"/api/tasks/{task_id}").json()
            if task["status"] in {"succeeded", "failed", "cancelled"}:
                break
            time.sleep(0.05)
        artifact = client.get(f"/api/tasks/{task_id}/artifacts/result.json")
        return {
            "mode": "cancel",
            "task_id": task_id,
            "status": task["status"],
            "cleanup_status": task["cleanup_status"],
            "prior_real_calls": len(calls),
            "cancel_seconds": round(time.monotonic() - start, 3),
            "passed": bool(calls)
            and task["status"] == "cancelled"
            and task["cleanup_status"] == "clean"
            and artifact.status_code == 200
            and artifact.json()["status"] == "cancelled",
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "mode",
        choices=["catalog", "live", "cancel"],
        help="live and cancel consume your configured provider API credits",
    )
    parser.add_argument("--url", default="http://127.0.0.1:58100")
    args = parser.parse_args()
    started = time.monotonic()
    report = (
        catalog()
        if args.mode == "catalog"
        else (live(args.url) if args.mode == "live" else cancel(args.url))
    )
    report["utc_time"] = datetime.now(UTC).isoformat()
    report["seconds"] = round(time.monotonic() - started, 3)
    target = Path(".data/acceptance") / (args.mode + ".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    raise SystemExit(0 if report["passed"] else 1)
