# Pi native tools with Docker operations

**Goal:** Reuse Pi 1.5.2 read/edit/write/bash/ls/find definitions and behavior, replacing host operations with the existing Python/Docker execution boundary. Preserve the benchmark shell protocol, task publication, cancellation and budget accounting.

**Architecture:** Node registers native definitions with explicit remote operations. A bounded JSONL operation protocol routes filesystem and command operations to Python. Python enforces mode/path/size policy and executes fixed filesystem helpers in the task container. Grep retains Pi's schema but overrides execution because its operations interface does not replace local rg.

**Constraints:** Preserve existing dirty work; no credentials or project data in the worktree. No host fallback. Existing text-only project limits remain. Plan exposes read/ls/find/grep and Python denies write/mkdir/bash. SDK defaults, extension discovery and host resource discovery remain disabled. No resume changes.

## Tasks and verification

- [x] Establish baseline: existing real SDK + deterministic HTTP provider tests.
- [x] Add failing chat tests: native tool schemas; write/read/edit with multi-block replacements; regex search and glob find; Plan tool rejection; path and symlink rejection; streaming shell output and cancellation.
- [x] Implement `pi/native_tools.mjs`: native definitions, explicit operations, preserved tool results/prompt metadata, operation streaming, grep execution override. Extend `pi_bridge.py` and `pi/runner.mjs` only for the new chat operations mode; keep benchmark calls unchanged.
- [x] Implement `docker_operations.py` and fixed `container_fs.py`: bounded direct file I/O (no whole-project export for reading), safe descriptor traversal, native-tool backend operations, container rg search, server-side Plan checks.
- [x] Switch `chat_agent.py` to native tools, update tests and remove superseded chat tool implementation. Keep version/publication logic unchanged.
- [x] Run Docker + SDK integration tests, full pytest, Ruff and Node syntax checks. Test actual model in a separate temporary project if configured; never edit existing user projects.
- [x] Update README/migration/interview notes for native-tool ownership and retained scope. Compare against initial snapshot, transfer only changed files to requested working directory after conflict checks, and verify there.

## Acceptance details

Tests must assert actual SDK behavior: read offset/limit, edit multi-block replacements and diff details, write creates parent directories, bash exit status/output reaches model, grep regex and find glob operate inside Docker. Forbidden absolute paths, parent traversal, symlinks, credential paths and Plan mutation must be denied. Cancellation must interrupt pending operations without publication. Streaming events must remain compatible with persisted SSE. Test full suite including Worker atomic publication and benchmark entry point.

The source-of-truth version is the locally pinned SDK. Reusing native tools does not enable image/binary project delivery, network installation, host extensions or unrestricted files. Tool read/edit formatting belongs to Pi; Docker orchestration, policy, communication and lifecycle remain SandboxCoder responsibilities.
