# SandboxCoder conversational product

The user authorized extending the working sandbox task platform into a conversational
coding product with the core interaction of Claude Code / Codex. Deliver a usable local
developer product, with Web workbench as the default primary interface and a CLI client.
This is not a claim of feature parity with those products.

## Product contract

Users create an empty project or import a ZIP / local directory into an isolated copy.
Each project holds a durable multi-file text snapshot and revisions. Users create named
conversations and send arbitrary natural-language requests; subsequent turns share both
conversation history and the latest project files. Agent can explore, search, edit, create,
delete files, run commands and answer questions. Plan mode permits only inspection tools.
Code mode authorizes edits and commands inside the sandbox. No tool executes project code
on the host. Import does not grant access to sibling host files and filters conventional credential filenames.

The workbench presents projects/sessions, transcript, live tool events, file tree/editor,
revision history, diff, test outcome, cancel, retry/continue and ZIP/patch downloads. User
can restore a prior revision when idle. CLI supports import, interactive chat, resume,
one-shot prompts and export. Existing fixed-case benchmark is retained at /benchmarks.

The initial runtime supports Python standard library and Node.js built-in modules/tools.
Shell network remains disabled. Dependency installation requiring network, external MCP,
IDE integrations, hosted authentication, multi-machine workers and billing are outside
this iteration. Import/export copies are explicit in UI; host repository is never edited.

## Architecture

Keep existing FastAPI + SQLite WAL + single Worker + mini-SWE-agent. Migrate tasks by
adding kind (catalog default), session_id, prompt, mode, base_revision. Add projects,
revisions, sessions and messages tables in the same database. A chat turn is a task.
Per-project active-turn exclusion is checked transactionally; sessions may share a
project but cannot concurrently mutate it. Queue cap and idempotency remain enforced.

API only binds loopback, retains Host/Origin checks and bounds request bodies. No HTTP
endpoint accepts arbitrary host filesystem paths. ZIP import and CLI directory import
filter .env, VCS internals, credentials, caches/dependencies, symlinks and binary files.
Persist UTF-8 regular files only: max 256 files, 256 KiB/file, 2 MiB total, path <=240 chars.
ZIP compressed body <=4 MiB; inspect sizes and read each entry boundedly, never extract
onto host. Report skipped paths. Paths are relative POSIX without traversal/control chars.

Snapshots are immutable revision rows. A successful code turn commits its exported tree,
assistant reply and terminal task state in one SQLite transaction, after container cleanup.
Cancellation, crash and execution failure preserve the prior revision; rejected partial
work is not silently applied. User edits/restore require an expected revision and no active
turn. Restore creates a new revision; history is preserved. Plan mode cannot commit changes.

Worker creates a fresh repair container from the current snapshot, runs mini-SWE-agent
with bounded recent conversation context, exports all eligible regular text files, and
generates a multi-file patch. Optional project test_command runs in a fresh verifier
container with the candidate snapshot and the same immutable image ID. A completed chat
turn means the execution completed, not a proof the software is correct: tests are shown
separately as passed/failed/not_configured. Test failure preserves the revision for follow-up
repair. Arbitrary user project tests are not trusted hidden oracles like benchmark tests.

Reuse RemoteModel HTTP cancellation/budgets and mini DefaultAgent, with declared native function
tools and a finish(answer) protocol. Expose list_files/read_file/search/write_file/edit_file/
delete_file/shell; tool errors become observations for repair. Mode is enforced by the
environment, not only a prompt. Agent-visible status messages and tool events feed SSE;
no hidden chain-of-thought logging. Full transcript/trajectory stay durable. Context is
bounded with an explicit omitted-history notice; no silent unlimited accumulation.

## Recovery and migration

Do not lose existing catalog tasks or artifacts. Migration runs under BEGIN IMMEDIATE.
Worker still holds the installation lock and reaps only its owned containers. Startup
reconciles interrupted chat turns into an assistant interruption message with no workspace
changes, so a new user turn can continue. Result download comes from authoritative DB.
Retry is a new task and user-message entry; active duplicate requests with the same
idempotency key return the prior task. Late cancellation prevents workspace commit.

## Acceptance

- Preserve all existing benchmark tests and stored data through migration.
- Tests for path/ZIP/secret exclusion, snapshot/version conflicts, one active turn/project,
  session continuity, rollback, cancellation, interrupted recovery and idempotent submit.
- Actual Docker roundtrip of nested/multi-file trees, resource controls, mode enforcement,
  symlink rejection, bounded outputs, fresh verification and unchanged host import source.
- Real DeepSeek API: create a small multi-file project from a blank workspace, follow-up
  behavior change referencing prior context, repair failing tests, read-only explanation,
  cancel a running turn, resume stored conversation. Never replace these with a fixture agent.
- Browser: create/import, send messages, see tool progress, browse/edit files, inspect diff,
  switch/resume session, export and restore. CLI one-shot and interactive resume smoke.
- Full lint/tests, independent review, sanitized evidence, Chinese docs, local commits.

## Choices considered

1. Wrap an existing full coding IDE: fast visually but weak ownership of task/storage/sandbox
   contracts; does not build on the verified implementation.
2. Extend this platform with project/session/revision abstractions (chosen): preserves the
   existing reliable execution layer while adding a real conversational product surface.
3. Rewrite as distributed multi-tenant service: much larger scope, no benefit to the current
   local workflow until project and conversation behavior is proven.
