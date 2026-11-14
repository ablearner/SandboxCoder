import io
import subprocess
import warnings
import zipfile

import pytest


def test_path_and_secret_policy():
    from sandboxcoder.workspace import validate_files

    assert validate_files({"src/app.py": "print(1)\n"}) == {"src/app.py": "print(1)\n"}
    for path in (
        "../outside",
        "/tmp/x",
        "x/../y",
        "x//y",
        "x\\y",
        ".env",
        ".aws/credentials",
        "a\nb",
    ):
        with pytest.raises(ValueError):
            validate_files({path: "secret"})


def test_zip_import_skips_secrets_and_binary_and_symlinks():
    from sandboxcoder.workspace import archive_files, import_zip

    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as z:
        z.writestr("src/app.py", "print(1)\n")
        z.writestr(".env", "secret=never")
        z.writestr("image.bin", b"\x00\xff")
        info = zipfile.ZipInfo("link")
        info.create_system = 3
        info.external_attr = 0o120777 << 16
        z.writestr(info, "/etc/passwd")
    files, skipped = import_zip(stream.getvalue())
    assert files == {"src/app.py": "print(1)\n"}
    assert set(skipped) == {".env", "image.bin", "link"}
    assert import_zip(archive_files(files))[0] == files


def test_zip_traversal_and_duplicates_rejected():
    from sandboxcoder.workspace import import_zip

    for paths in (["../escape"], ["app.py", "app.py"]):
        stream = io.BytesIO()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(stream, "w") as z:
                for path in paths:
                    z.writestr(path, "hi")
        with pytest.raises(ValueError):
            import_zip(stream.getvalue())


def test_import_directory_does_not_follow_links_or_copy_credentials(tmp_path):
    from sandboxcoder.workspace import import_directory

    (tmp_path / "app.py").write_text("print(1)")
    (tmp_path / ".env").write_text("key=secret")
    (tmp_path / "link").symlink_to("/etc/passwd")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "dep.js").write_text("ignored")
    files, skipped = import_directory(tmp_path)
    assert files == {"app.py": "print(1)"}
    assert ".env" in skipped and "link" in skipped


def test_snapshot_limits():
    from sandboxcoder.workspace import validate_files

    for files in (
        {"a.py": "x" * (256 * 1024 + 1)},
        {str(i): "x" for i in range(257)},
        {str(i): "x" * (256 * 1024) for i in range(9)},
    ):
        with pytest.raises(ValueError):
            validate_files(files)


def test_multifile_patch_can_be_applied_with_empty_and_missing_newline(tmp_path):
    from sandboxcoder.workspace import diff_files

    before = {"src/a.py": "old", "remove.txt": "bye\n", "empty-delete": ""}
    after = {"src/a.py": "new", "space name.txt": "hello\n", "empty-add": ""}
    for path, content in before.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    patch, changes = diff_files(before, after)
    result = subprocess.run(
        ["git", "apply", "-"],
        input=patch,
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    actual = {
        p.relative_to(tmp_path).as_posix(): p.read_text()
        for p in tmp_path.rglob("*")
        if p.is_file()
    }
    assert actual == after
    assert len(changes) == 5


def test_standard_credential_files_never_imported(tmp_path):
    from sandboxcoder.workspace import import_directory

    for name in (".netrc", ".npmrc", ".pypirc", ".git-credentials"):
        (tmp_path / name).write_text("credential=private")
    (tmp_path / "app.py").write_text("print(1)")
    files, skipped = import_directory(tmp_path)
    assert files == {"app.py": "print(1)"}
    assert len(skipped) == 4


def test_zip_excludes_standard_credentials_case_insensitively():
    from sandboxcoder.workspace import import_zip

    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name in (".NETRC", ".npmrc", ".pypirc", ".git-credentials"):
            archive.writestr(name, "private")
        archive.writestr("app.py", "pass")
    files, skipped = import_zip(stream.getvalue())
    assert files == {"app.py": "pass"}
    assert len(skipped) == 4
