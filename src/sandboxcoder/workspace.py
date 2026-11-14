"""Bounded text-only project snapshots. No candidate code is executed by this module."""

import difflib
import io
import json
import os
import stat
import zipfile
from pathlib import Path, PurePosixPath

MAX_FILES = 256
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024
MAX_ZIP_BYTES = 4 * 1024 * 1024
EXCLUDED = {
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".next",
    "dist",
    "build",
    ".ssh",
    ".aws",
    ".azure",
    ".kube",
    ".config",
    ".codex",
    ".claude",
}


def valid_path(path):
    if not isinstance(path, str) or not path or path == "." or len(path) > 240:
        raise ValueError("Invalid project file path")
    parts = PurePosixPath(path)
    if (
        parts.is_absolute()
        or str(parts) != path
        or "\\" in path
        or ":" in path
        or any(part in (".", "..") for part in parts.parts)
        or any(ord(c) < 32 or ord(c) == 127 for c in path)
    ):
        raise ValueError("Invalid project file path")
    return path


EXCLUDED_PREFIXES = (".env", "id_rsa", "id_ed25519", "credentials", "secrets")
EXCLUDED_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".pyc")


def excluded_path(path):
    return any(
        part.lower() in EXCLUDED
        or part.lower().startswith(EXCLUDED_PREFIXES)
        or part.lower().endswith(EXCLUDED_SUFFIXES)
        for part in PurePosixPath(path).parts
    )


def validate_files(files):
    if not isinstance(files, dict) or len(files) > MAX_FILES:
        raise ValueError("Project exceeds 256 files")
    total = 0
    for path, content in files.items():
        valid_path(path)
        if excluded_path(path):
            raise ValueError("Credential or generated paths are not allowed")
        if not isinstance(content, str) or "\x00" in content:
            raise ValueError("Only UTF-8 text files are supported")
        try:
            size = len(content.encode("utf-8"))
        except UnicodeError:
            raise ValueError("Only UTF-8 text files are supported") from None
        total += size
        if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ValueError("Project exceeds file or total size limit")
        if any(
            parent.as_posix() in files
            for parent in PurePosixPath(path).parents
            if parent.as_posix() != "."
        ):
            raise ValueError("A file cannot also be a directory")
    return dict(sorted(files.items()))


def _add_import(files, skipped, name, data):
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        skipped.append(name)
        return
    if "\x00" in text:
        skipped.append(name)
        return
    files[name] = text
    validate_files(files)


def import_zip(data):
    if len(data) > MAX_ZIP_BYTES:
        raise ValueError("ZIP exceeds 4 MiB")
    files, skipped, seen = {}, [], set()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 4096:
                raise ValueError("ZIP has too many entries")
            for info in entries:
                name = info.filename.rstrip("/") if info.is_dir() else info.filename
                valid_path(name)
                if name in seen:
                    raise ValueError("ZIP contains duplicate paths")
                seen.add(name)
                mode = info.external_attr >> 16
                if excluded_path(name) or stat.S_ISLNK(mode):
                    skipped.append(name)
                    continue
                if info.is_dir():
                    continue
                if info.file_size > MAX_FILE_BYTES:
                    raise ValueError("ZIP file exceeds 256 KiB")
                with archive.open(info) as stream:
                    content = stream.read(MAX_FILE_BYTES + 1)
                if len(content) > MAX_FILE_BYTES:
                    raise ValueError("ZIP file exceeds 256 KiB")
                _add_import(files, skipped, name, content)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError):
        raise ValueError("Invalid or unsupported ZIP archive") from None
    return validate_files(files), skipped


def import_directory(directory):
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Import requires a regular directory")
    files, skipped = {}, []
    count = 0
    for current, dirs, names in os.walk(directory, followlinks=False):
        for name in list(dirs):
            path = Path(current) / name
            relative = path.relative_to(directory).as_posix()
            if excluded_path(relative) or path.is_symlink():
                dirs.remove(name)
                skipped.append(relative)
        for name in names:
            count += 1
            if count > 4096:
                raise ValueError("Directory has too many entries")
            path = Path(current) / name
            relative = valid_path(path.relative_to(directory).as_posix())
            if excluded_path(relative) or path.is_symlink() or not path.is_file():
                skipped.append(relative)
                continue
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
                    raise ValueError("Import file is not regular or exceeds 256 KiB")
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    content = stream.read(MAX_FILE_BYTES + 1)
            finally:
                os.close(fd)
            if len(content) > MAX_FILE_BYTES:
                raise ValueError("Import file exceeds 256 KiB")
            _add_import(files, skipped, relative, content)
    return validate_files(files), skipped


def archive_files(files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, content in validate_files(files).items():
            archive.writestr(path, content.encode())
    return stream.getvalue()


def diff_files(before, after):
    validate_files(before)
    validate_files(after)
    patches, changes = [], []
    for path in sorted(before.keys() | after.keys()):
        if path in before and path in after and before[path] == after[path]:
            continue
        old, new = before.get(path, ""), after.get(path, "")
        a, b = (
            json.dumps("a/" + path, ensure_ascii=False),
            json.dumps("b/" + path, ensure_ascii=False),
        )
        header = f"diff --git {a} {b}\n"
        status = "modified"
        if path not in before:
            header += "new file mode 100644\n"
            status = "added"
        elif path not in after:
            header += "deleted file mode 100644\n"
            status = "deleted"
        lines = list(
            difflib.unified_diff(
                old.splitlines(keepends=True),
                new.splitlines(keepends=True),
                fromfile=a if path in before else "/dev/null",
                tofile=b if path in after else "/dev/null",
            )
        )
        additions = sum(line.startswith("+") and not line.startswith("+++") for line in lines)
        deletions = sum(line.startswith("-") and not line.startswith("---") for line in lines)
        patches.append(
            header
            + "".join(
                line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                for line in lines
            )
        )
        changes.append(
            {"path": path, "status": status, "additions": additions, "deletions": deletions}
        )
    return "".join(patches), changes
