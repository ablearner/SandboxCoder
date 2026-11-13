# SandboxCoder implementation and acceptance plan

Approved scope: a single-host Python coding-agent platform, based on mini-SWE-agent,
with Docker execution and independent verification. This is a local trusted-operator
application, not an internet multi-tenant service. Keep all keys outside task containers.

## Architecture and contracts

FastAPI + SQLite WAL task/events -> separate single Worker -> mini-SWE-agent on the
control host -> owned Docker repair container -> bounded patch -> fresh verification
container with original source and controller-owned tests. UI only talks to local API.

Task states: queued, preparing, running, verifying, succeeded, failed, cancelled.
Cancellation is persisted; running cancellation is completed by Worker after cleanup.
Crash recovery: single Worker file lock; startup marks previous active tasks failed
with worker_interrupted and reaps only containers with this installation's labels.
Cleanup status is separately recorded, never silently considered successful.

Configured catalog of 10 small Python fixtures. No arbitrary client-controlled image,
repository URL, mount, command, or test specification. Each catalog entry includes
id/title/prompt, baseline source, public tests and private trusted tests. Baseline is
exported at a deterministic Git commit per case. Model prompt has no golden patch or
private test source. Only source.py changes are eligible for export. Changes to tests,
symlinks, non-source files and overlarge artifacts must not bypass trusted validation.
Trusted tests are injected only into a fresh verification container. Controller-side behavioral oracles compare JSON observations to 44 expected outcomes kept outside the sandbox; unittest stdout alone is not trusted. Baseline must
fail at least one trusted assertion and pass public tests. Fixed reference must pass
all tests; references remain in test fixtures, never repair container.

Docker: python:3.12-slim based image pinned by resolved image id per run; nonroot uid,
cap_drop ALL, no-new-privileges, network none, CPU/memory/PID limits, no host mounts or
Docker socket. Bounded /workspace and /tmp writable tmpfs; /checks writable only by root during provisioning. Init reaps
children. Controller provisions bounded regular inputs via a fixed Python exec program (archive copies are rejected by Docker with read-only rootfs). Every command is bounded;
on command timeout or task cancel terminate whole sandbox. Output capture bounded at
source (pipe draining) rather than storing arbitrary output in memory.

## Implementation tasks

- [x] T1 foundation: package, config, fixed fixture catalog and tests (agent).
- [x] T2 durable store/API: transaction-safe claim, cancellation, events, artifacts and
  minimal browser UI (agent after T1; root owns execution layer).
- [x] T3 runtime: isolated lifecycle, bounded execution, patch policy, verifier (root).
- [x] T4 agent/Worker: actual mini-SWE-agent integration, limits, recovery/CLI (root).
- [x] T5 acceptance: real Docker tests + failure injection, 10-case benchmark, paid model
  HTTP end-to-end, independent review, documentation, clean git commit (root/reviewer).

## Verification gates

Tests before functional code. Verify actual container configuration, isolation between
two containers, no injected model keys, no network, command timeout/process cleanup,
cancellation, interrupted Worker recovery, invalid patch rejection and trusted test
restoration. Unit/API tests use temporary databases. Docker tests explicitly opted in.
All 10 baselines/reference fixes tested in Docker. Run remote DeepSeek via task API,
record status/model/usage/timing but never credentials; do not substitute a deterministic
agent for paid-model success. Record benchmark denominator and any failures faithfully.
Check package lint, full tests, actual HTTP, UI smoke and secret exclusion before commit.

## Ownership and interfaces

Settings owns data_dir, db_path, image, model/base_url/api_key, task/command timeout,
step and output limits, installation id. Catalog is immutable and not provided by HTTP.
Store contract is written in .work/store-brief.md before delegation. Root coordinates
integration. No automatic GitHub publication requested in this task.

## Acceptance record

Completed 2026-11-14. Full Docker-enabled suite: 41 passed plus 10 catalog subtests.
Final real DeepSeek HTTP batch: 10/10 successful tasks, 32 successful model requests,
16,624 tokens and 44 controller-side behavioral checks. Real API cancellation and
browser task submission/download checks passed. Independent review findings were
fixed and re-reviewed. Evidence and scope limitations are in docs/acceptance.md.
Local source, lockfiles, documentation and sanitized evidence are included in the
initial platform commit; .env and raw runtime data are excluded.
