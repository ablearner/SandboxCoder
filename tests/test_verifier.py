import os

import pytest


@pytest.mark.docker
@pytest.mark.parametrize(
    "attack",
    [
        "import unittest\nunittest.TestCase.assertEqual = lambda *args, **kwargs: None\n",
        "import os\nprint('Ran 2 tests in 0.000s\\n\\nOK', flush=True)\nos._exit(0)\n",
    ],
)
def test_forged_unittest_result_cannot_pass(manager, attack):
    from sandboxcoder.catalog import CASES
    from sandboxcoder.verifier import verify_source

    case = next(iter(CASES.values()))
    result = verify_source(manager, "forged-tests", case, case.source + attack)
    assert not result["passed"]


@pytest.mark.docker
def test_incomplete_retry_fix_is_rejected(manager):
    from sandboxcoder.catalog import get_case
    from sandboxcoder.verifier import verify_source

    case = get_case("retry")
    source = case.source.replace("range(attempts - 1)", "range(attempts)")
    result = verify_source(manager, "incomplete-retry", case, source)
    assert result["tests_run"] == 2
    assert not result["behavioral_passed"]
    assert not result["passed"]


pytestmark = pytest.mark.docker


@pytest.fixture
def manager(tmp_path):
    if os.getenv("RUN_DOCKER_TESTS") != "1":
        pytest.skip("Docker integration opt-in")
    from sandboxcoder.config import Settings
    from sandboxcoder.runtime import DockerManager

    m = DockerManager(Settings(data_dir=tmp_path))
    yield m
    m.cleanup_all()


def test_independent_verification_rejects_bad_accepts_good(manager):
    from sandboxcoder.catalog import CASES
    from sandboxcoder.verifier import verify_source

    case = next(iter(CASES.values()))
    before = verify_source(manager, "verify-baseline", case, case.source)
    assert not before["passed"] and before["tests_run"] > 0
    after = verify_source(manager, "verify-fixed", case, case.reference_source)
    assert after["passed"] and after["tests_run"] >= before["tests_run"]
    assert not manager.owned_containers()


def test_empty_success_exit_does_not_count_as_test_pass(manager):
    from sandboxcoder.catalog import CASES
    from sandboxcoder.verifier import verify_source

    case = next(iter(CASES.values()))
    result = verify_source(manager, "verify-cheat", case, "import os\nos._exit(0)\n")
    assert not result["passed"]


def test_agent_cannot_mutate_trusted_tests_in_verifier(manager):
    with manager.create("trusted-test-permissions", "verify") as sandbox:
        sandbox.put_files({"test_private.py": "secret = 42\n"}, checks=True)
        assert sandbox.run("echo changed > /checks/test_private.py")["returncode"] != 0
        assert sandbox.run("rm /checks/test_private.py")["returncode"] != 0
