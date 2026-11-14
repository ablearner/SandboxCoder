# Conversational Coding Product Implementation Plan

> For agentic workers: execute task-by-task with subagent-driven-development or executing-plans,
> test-first for behavioral changes, then independent review and real acceptance.

**Goal:** A usable local conversational coding workbench and CLI sharing durable projects,
sessions and multi-file sandbox execution.

**Architecture:** Extend the legacy task queue with chat tasks. New ChatStore owns project,
session and revision transactions; Worker dispatches by task kind. The agent reuses mini's
loop with structured tools; sandbox snapshots are transferred through fixed programs.

**Tech stack:** Python 3.11+, FastAPI, SQLite WAL, Docker, mini-SWE-agent 2.4.6, vanilla Web UI,
httpx, Node.js sandbox runtime, Playwright acceptance.

## Global constraints

- Worktree /home/myc/SandboxCoder-conversation; branch feat/conversational-product.
- No credentials committed or injected into Docker; no project code executed on host.
- No host mounts, network disabled, resource controls retained.
- Text snapshots: 256 files, 256 KiB/file, 2 MiB total; relative paths <=240 chars.
- Keep legacy catalog routes/tests. Main UI moves to conversational workbench, old UI /benchmarks.
- Successful workspace publication and message/task terminal state are one DB transaction.
- Cancellation/recovery never publish partial workspace changes.
- User test command is explicitly reported separately from agent completion.
- Only one active turn per project; expected revision required for direct edits/restore.
- No external publication. Integrate verified commits into original project at completion.

## T1: Workspace boundary and runtime transfer (root)

Files: workspace.py, project_runtime.py, runtime.py, tests/test_workspace.py,
tests/test_project_runtime.py, Dockerfile.sandbox.

Interfaces:
`validate_files(files: dict[str,str]) -> dict[str,str]`; `valid_path(path)->str`;
`import_zip(data:bytes)->(files,skipped)`; `import_directory(Path)->(files,skipped)`;
`archive_files(files)->bytes`; `diff_files(before,after)->(patch,changes)`.
`put_tree(sandbox, files)`; `export_tree(sandbox)->files`.
`Sandbox.run(command, timeout=None, output_limit=None, on_output=None)` retains defaults.

- [ ] Write tests: traversal/symlink/secret exclusions, ZIP size and duplicate entry guards,
  multi-file add/delete/no-final-newline patch application, actual Docker nested tree roundtrip.
- [ ] Confirm missing-feature failures with `.venv/bin/pytest tests/test_workspace.py -q`.
- [ ] Implement path policy and bounded codecs; transfer through fixed exec scripts without
  host mounts or archive extraction. Snapshot read does not import candidate code.
- [ ] Build image including Python, Git, Node/npm and rg; run Docker transfer tests.

## T2: Durable project/session contracts and HTTP API (delegated)

Files: chat_store.py, chat_api.py, tests/test_chat_store.py, tests/test_chat_api.py.
Detailed exact method and route contract is in .work/chat-store-brief.md. Root integrates
router and common body limits into api.py; implementer does not edit existing Store/API.

- [ ] Write failing tests for migration, transactions, continuity, idempotency, conflict,
  recovery, queued cancel, file edits/restore/export and HTTP validation.
- [ ] Implement ChatStore(Store) and APIRouter. Transactionally migrate legacy task columns.
- [ ] Validate with targeted pytest and Ruff; provide report and independent review.

## T3: Conversational agent and Worker integration (root)

Files: chat_agent.py, chat_worker.py, worker.py, config.py; tests/test_chat_agent.py,
tests/test_chat_worker.py. Consume T1/T2 interfaces.

- [ ] Test structured tool protocol with actual mini DefaultAgent + mock HTTP, mode enforcement,
  durable two-turn workspace/history continuity and cancellation rollback in real Docker.
- [ ] Implement tools, context construction and final reply. Defaults: 40 chat steps,
  60,000 cumulative usage tokens and 600s task deadline (configurable); commands remain20s.
- [ ] Worker claims via ChatStore, dispatches legacy catalog to existing path and chat to new
  runner; commit only after cleanup, record verification separately. Reconcile cancelled and
  interrupted turns/messages on startup, preserving revisions.
- [ ] SSE event route supports cursor/Last-Event-ID and closes after terminal events delivered.

## T4: Product workbench and CLI (UI delegated after T2, CLI root)

Files: static/workbench.html/js/css; api.py; cli.py; scripts/chat-browser-smoke.cjs;
tests/test_chat_cli.py. UI API contract is the T2 router.

- [ ] Web: project/session navigation, empty/ZIP import, transcript/composer, plan/code mode,
  live tool activity, stop/retry, files/editor, patch/history/restore/export, status/errors.
- [ ] CLI: `project import PATH --name NAME`, `projects`, `chat --project ID [--session ID]
  [--message TEXT] [--mode plan|code]`, `project export ID DEST` (no overwrite by default).
- [ ] Test CLI parsing and client behavior, browser full workflow and responsive layout.

## T5: Acceptance, review, delivery (root + independent reviewer)

- [ ] Full Docker-enabled old and new tests, fresh lint and build verification.
- [ ] Real multi-turn DeepSeek acceptance over HTTP, plan mode, project verification and
  cancellation; CLI and browser actually operate the final app (new isolated data directory).
- [ ] Independent review of concurrency, migration, workspace boundary, agent protocol and UX.
- [ ] Fix findings with targeted regressions; record actual outcomes and known product limits.
- [ ] Update README, architecture/interview docs, acceptance evidence; scan staged files for
  actual Key; commit and fast-forward integrate into /home/myc/SandboxCoder; restart app there.

## Progress ledger

Initial design and interfaces recorded. No implementation task complete yet.
