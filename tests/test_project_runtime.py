import os

import pytest


@pytest.fixture
def manager(tmp_path):
    if os.getenv("RUN_DOCKER_TESTS") != "1":
        pytest.skip("Docker opt-in")
    from sandboxcoder.config import Settings
    from sandboxcoder.runtime import DockerManager

    manager = DockerManager(Settings(data_dir=tmp_path))
    yield manager
    manager.cleanup_all()
    manager.client.close()


@pytest.mark.docker
def test_multifile_roundtrip_and_candidate_changes(manager):
    from sandboxcoder.project_runtime import export_tree, put_tree

    files = {
        "src/app.py": 'print("hello")\n',
        "README.md": "中文项目\n",
        "data/large.txt": "a" * 100000,
    }
    with manager.create("tree", "repair") as sandbox:
        put_tree(sandbox, files)
        assert export_tree(sandbox) == files
        sandbox.run("rm src/app.py && mkdir -p tests && echo '# test' > tests/test_app.py")
        files.pop("src/app.py")
        files["tests/test_app.py"] = "# test\n"
        assert export_tree(sandbox) == files


@pytest.mark.docker
def test_export_rejects_symlinks_and_ignores_generated_files(manager):
    from sandboxcoder.project_runtime import export_tree, put_tree
    from sandboxcoder.runtime import InvalidPatch

    with manager.create("bad-tree", "repair") as sandbox:
        put_tree(sandbox, {"app.py": "pass\n"})
        sandbox.run("mkdir __pycache__ && echo cache > __pycache__/x.pyc")
        assert export_tree(sandbox) == {"app.py": "pass\n"}
        sandbox.run("ln -s /etc/passwd leak.txt")
        with pytest.raises(InvalidPatch):
            export_tree(sandbox)


@pytest.mark.docker
def test_snapshot_does_not_introspect_live_source(manager, monkeypatch):
    import inspect

    from sandboxcoder.project_runtime import export_tree, put_tree

    with manager.create("source-independent", "repair") as sandbox:
        put_tree(sandbox, {"app.py": "print(1)"})

        def unavailable(*args):
            raise OSError("source unavailable after upgrade")

        monkeypatch.setattr(inspect, "getsource", unavailable)
        assert export_tree(sandbox) == {"app.py": "print(1)"}


@pytest.mark.docker
def test_runtime_has_node_git_and_search(manager):
    with manager.create("runtime-tools", "repair") as sandbox:
        result = sandbox.run(
            "node -e \"require('node:assert/strict').equal(2+3,5); console.log('node ok')\" && git --version && rg --version"
        )
        assert result["returncode"] == 0, result
        assert (
            "node ok" in result["output"]
            and "git version" in result["output"]
            and "ripgrep" in result["output"]
        )
