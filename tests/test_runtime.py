import os
import time

import pytest


def test_patch_only_contains_source_change():
    from sandboxcoder.runtime import make_patch

    patch = make_patch("x = 1\n", "x = 2\n")
    assert "--- a/source.py" in patch and "+x = 2" in patch


def test_rejects_oversized_source():
    from sandboxcoder.runtime import InvalidPatch, make_patch

    with pytest.raises(InvalidPatch):
        make_patch("x = 1\n", "a" * 70000)


@pytest.fixture
def manager(tmp_path):
    if os.getenv("RUN_DOCKER_TESTS") != "1":
        pytest.skip("Set RUN_DOCKER_TESTS=1 after building sandbox image")
    from sandboxcoder.config import Settings
    from sandboxcoder.runtime import DockerManager

    m = DockerManager(Settings(data_dir=tmp_path, command_timeout=2))
    yield m
    m.cleanup_all()


@pytest.mark.docker
def test_actual_isolation_and_limits(manager):
    with manager.create("isolation-a", "repair") as a, manager.create("isolation-b", "repair") as b:
        a.put_files({"source.py": "VALUE = 42\n"})
        assert a.read_file("source.py") == "VALUE = 42\n"
        assert b.run("test ! -e /workspace/source.py")["returncode"] == 0
        assert a.run("id -u")["output"].strip() == "10001"
        assert a.run("test ! -e /var/run/docker.sock")["returncode"] == 0
        assert a.run("env")["output"].find("API_KEY") == -1
        assert a.run("test ! -e /home/myc")["returncode"] == 0
        a.container.reload()
        config = a.container.attrs["HostConfig"]
        assert config["NetworkMode"] == "none"
        assert config["Memory"] == 512 * 1024 * 1024
        assert config["PidsLimit"] == 64
        assert config["ReadonlyRootfs"] is True
        assert not a.container.attrs["Mounts"] or all(
            m["Type"] == "tmpfs" for m in a.container.attrs["Mounts"]
        )


@pytest.mark.docker
def test_timeout_kills_container_and_children(manager):
    from sandboxcoder.runtime import CommandTimeout

    sandbox = manager.create("timeout", "repair")
    started = time.monotonic()
    with pytest.raises(CommandTimeout):
        sandbox.run("sleep 60 & wait", timeout=0.3)
    assert time.monotonic() - started < 8
    assert not manager.owned_containers("timeout")


@pytest.mark.docker
def test_output_bounded_and_symlink_artifact_rejected(manager):
    from sandboxcoder.runtime import InvalidPatch

    with manager.create("bounds", "repair") as sandbox:
        result = sandbox.run("python -c 'print(\"x\" * 1000000)'", timeout=5)
        assert len(result["output"]) <= manager.settings.output_limit + 100
        assert result["truncated"]
        sandbox.run("ln -s /etc/passwd source.py")
        with pytest.raises(InvalidPatch):
            sandbox.read_file("source.py")


@pytest.mark.docker
def test_actual_network_disabled(manager):
    with manager.create("network", "repair") as sandbox:
        result = sandbox.run(
            "python -c 'import socket; socket.create_connection((\"1.1.1.1\", 443), 0.2)'"
        )
        assert result["returncode"] != 0


@pytest.mark.docker
@pytest.mark.parametrize(
    "command",
    [
        "echo 'import unittest' > test_public.py",
        "touch forbidden.txt",
        "rm source.py && mkfifo source.py",
    ],
)
def test_invalid_workspace_rejected(manager, command):
    from sandboxcoder.catalog import CASES
    from sandboxcoder.runtime import InvalidPatch

    case = next(iter(CASES.values()))
    with manager.create("invalid-workspace", "repair") as sandbox:
        sandbox.put_files({"source.py": case.source, "test_public.py": case.public_tests})
        sandbox.run(command)
        with pytest.raises(InvalidPatch):
            sandbox.export_source(case)
