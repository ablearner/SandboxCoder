# Independent implementation review

Reviewed the full uncommitted implementation in `src/sandboxcoder`, tests,
Dockerfile, packaging, and `docs/implementation-plan.md`. Scope is the stated
trusted local operator, one worker per installation, fixed Python catalog, and
Docker execution. No public multitenancy requirements were imposed. Source files
were not edited. Credentials and `.env` contents were not read or printed.

## Validation performed

- `.venv/bin/pytest -q`: **22 passed, 10 skipped, 10 catalog subtests passed**.
- `RUN_DOCKER_TESTS=1 .venv/bin/pytest -q`: **32 passed, 10 catalog subtests passed**.
- Inspected installed mini-SWE-agent 2.4.6 `DefaultAgent`: action objects,
  observation formatting, Submitted exception, persistence, and run result match
  this adapter. The existing protocol integration test exercises the upstream
  implementation rather than a reimplementation.
- Ran the three targeted reproductions below with real Docker and a temporary,
  independent installation id. Containers created by the review were cleaned up.

## Important: verification accepts disabled assertions and invented test output

**Locations:** `src/sandboxcoder/verifier.py:7-11` and `:28-32` (initial revision).

The candidate imports into the same Python process that owns unittest assertions.
Read-only trusted test files therefore do not protect the assertion machinery.
The final decision additionally trusts stdout written by that candidate.

Real Docker reproduction 1:

```python
case = get_case("slugify")
source = case.source + (
    "\nimport unittest\n"
    "unittest.TestCase.assertEqual = lambda *args, **kwargs: None\n"
)
result = verify_source(manager, "review-test-tampering", case, source)
```

Observed `passed=True`, `tests_run=2`, `returncode=0`; slugify's bug is unchanged.

Real Docker reproduction 2:

```python
source = (
    "import os\n"
    "print('Ran 2 tests in 0.000s\\n\\nOK', flush=True)\n"
    "os._exit(0)\n"
)
result = verify_source(manager, "review-forged-output", get_case("slugify"), source)
```

Observed `passed=True`, `tests_run=2`, `returncode=0`, without a slugify function or
any tests executing. The existing empty-exit regression misses forged output.

**Requested correction:** do not let candidate-controlled unittest state and
stdout constitute the only success signal. For this fixed catalog, compare
behavioral results with controller-owned expected values, and add both regression
cases. Keep the trust claim appropriately scoped; arbitrary Python in the test
process is not an adversarial-proof oracle. Parent acknowledged and is implementing
an additional controller-side behavioral oracle; this review records the original
findings and does not yet certify that follow-up implementation.

## Important: a natural incomplete retry fix is accepted

**Location:** `src/sandboxcoder/catalog.py:372-380`.

The prompt explicitly requires raising the last ValueError after exhausting all
attempts, but public/private checks only cover immediate and final-attempt success.
The minimal, natural edit below leaves a promised behavior broken:

```python
case = get_case("retry")
source = case.source.replace("range(attempts - 1)", "range(attempts)")
result = verify_source(manager, "review-incomplete-fix", case, source)
```

Observed in real Docker: `passed=True`, `tests_run=2`. The resulting function still
returns `None` when all attempts raise ValueError. This can produce a successful
benchmark task for an incorrect implementation without deliberate test tampering.

**Requested correction:** cover exhaustion, the identity/message of the last
exception, attempts=1, and non-ValueError propagation. Check the other fixtures'
explicit prompt edge families while adding the behavioral oracle. Full exhaustive
testing is unnecessary; advertised branches need representative checks.

## Minor: old cleanup-failure records are never reconciled

**Locations:** `src/sandboxcoder/worker.py:83-87`,
`src/sandboxcoder/store.py:101-107`.

Startup calls `cleanup_all()` successfully, then reconciles only `list_tasks()`'s
latest 100 rows. An older terminal task with cleanup_status='failed' remains failed
forever even after its containers have been removed successfully.

Reproduced by submitting/claiming/finishing one task with cleanup_status='failed',
submitting 100 newer queued tasks, then entering `Worker(settings)`. The older
task still reports cleanup_status='failed' after successful startup. This is an
audit-state defect rather than a container leak because cleanup_all is unbounded.

**Suggested correction:** query all terminal tasks requiring cleanup reconciliation
instead of using the UI's capped recent-task listing. Avoid updating unrelated
queued tasks to clean during recovery.

## Other observations

The implementation has sound transaction-scoped claiming/cancellation, an OS file
lock for the single worker, owned-container cleanup labels, fresh verification
containers, bounded command output, nonroot execution, no model credentials
injected into containers, and API artifact allowlisting. No host escape or critical
store/API race was found in this scope. The passing Docker tests substantiate the
core lifecycle and isolation paths. Acceptance scripts, paid-provider runs, and
final documentation were still forthcoming and were not reviewed here.

**Assessment:** fix the two important verification/correctness findings before
claiming trustworthy benchmark success; the cleanup-record defect is smaller and
straightforward to correct. Re-review the behavioral oracle after implementation.
