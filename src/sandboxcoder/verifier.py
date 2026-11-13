"""Run original public/private tests in a fresh sandbox, never in the repair workspace."""

import json
import re
import shlex

from sandboxcoder.checks import CHECKS
from sandboxcoder.runtime import make_patch

RUNNER = """import sys, unittest
sys.path.insert(0, '/workspace')
suite = unittest.defaultTestLoader.discover('/checks', pattern='test_*.py')
result = unittest.TextTestRunner(verbosity=2).run(suite)
sys.exit(0 if result.wasSuccessful() and result.testsRun > 0 else 1)
"""


def verify_source(manager, task_id, case, source, *, image_id=None, abort=None):
    with manager.create(task_id, "verify", image_id=image_id, abort=abort) as sandbox:
        sandbox.put_files({"source.py": case.source})
        patch = make_patch(case.source, source)
        sandbox.put_files(
            {
                "test_public.py": case.public_tests,
                "test_private.py": case.private_tests,
                "run_checks.py": RUNNER,
                "submission.patch": patch,
            },
            checks=True,
        )
        if patch:
            applied = sandbox.run(
                "git apply --check /checks/submission.patch && git apply /checks/submission.patch"
            )
            if applied["returncode"] != 0:
                return {
                    **applied,
                    "tests_run": 0,
                    "passed": False,
                    "sandbox_id": sandbox.container.id,
                }
        result = sandbox.run("python -I /checks/run_checks.py", timeout=20)
        counts = re.findall(r"^Ran (\d+) tests? in ", result["output"], re.MULTILINE)
        tests_run = int(counts[-1]) if counts else 0
        passed = (
            result["returncode"] == 0
            and tests_run > 0
            and re.search(r"^OK\s*$", result["output"], re.MULTILINE) is not None
        )
        checks = CHECKS[case.id]
        # Unit-test stdout belongs to the candidate process, so it is not an oracle.
        # Check externally observable values too; never send expected values to Docker.
        program = (
            "import json,sys\nsys.path.insert(0, '/workspace')\nimport source\n"
            f"codes = {[check.code for check in checks]!r}\n"
            "results = []\n"
            "for code in codes:\n"
            "    namespace = {'source': source}\n"
            "    try:\n"
            "        exec(code, namespace)\n"
            "        results.append({'value': namespace['value']})\n"
            "    except BaseException as exc:\n"
            "        results.append({'error': type(exc).__name__, 'message': str(exc)})\n"
            "print(json.dumps(results, ensure_ascii=False))\n"
        )
        observation = sandbox.run("python -I -c " + shlex.quote(program), timeout=20)
        try:
            actual = json.loads(observation["output"])
        except (ValueError, TypeError):
            actual = None
        # Serialized equality distinguishes booleans from integers and other JSON types.
        expected = [check.expected for check in checks]
        oracle_passed = (
            observation["returncode"] == 0
            and not observation["truncated"]
            and json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)
        )
        result["output"] += "\nController behavioral checks: " + (
            f"{len(checks)}/{len(checks)} passed\n" if oracle_passed else "FAILED\n"
        )
        return {
            **result,
            "tests_run": tests_run,
            "passed": passed and oracle_passed,
            "behavioral_checks": len(checks),
            "behavioral_passed": oracle_passed,
            "sandbox_id": sandbox.container.id,
        }
