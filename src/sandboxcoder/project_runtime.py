"""Transfer project copies without mounting the host; read bounded regular files inside the container."""

import base64
import json
import shlex
from uuid import uuid4

from sandboxcoder.runtime import Cancelled, InvalidPatch
from sandboxcoder.workspace import (
    EXCLUDED,
    EXCLUDED_PREFIXES,
    EXCLUDED_SUFFIXES,
    MAX_FILE_BYTES,
    MAX_TOTAL_BYTES,
    validate_files,
)


def put_tree(sandbox, files):
    files = validate_files(files)
    payload = json.dumps(files, ensure_ascii=False).encode()
    staging = "/tmp/sandboxcoder-import-" + uuid4().hex
    for offset in range(0, len(payload), 24000):
        data = base64.b64encode(payload[offset : offset + 24000]).decode()
        flags = "os.O_WRONLY|os.O_CREAT|os.O_EXCL" if offset == 0 else "os.O_WRONLY|os.O_APPEND"
        program = (
            "import os,base64; "
            f"fd=os.open({staging!r}, {flags}|os.O_NOFOLLOW, 0o600); "
            f"os.write(fd,base64.b64decode({data!r})); os.close(fd)"
        )
        result = sandbox.run("python -I -c " + shlex.quote(program), timeout=10)
        if result["returncode"]:
            raise RuntimeError("workspace_import_failed")
    program = f"""import json,os
with open({staging!r}, encoding='utf-8') as stream:
    files = json.load(stream)
for name, text in files.items():
    path = '/workspace/' + name
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
        stream.write(text)
os.unlink({staging!r})
"""
    result = sandbox.run("python -I -c " + shlex.quote(program), timeout=10)
    if result["returncode"]:
        raise RuntimeError("workspace_import_failed")


def export_tree(sandbox):
    if sandbox.abort():
        raise Cancelled("Task interrupted before snapshot")
    # Docker archive endpoints see the underlying mount point, not this tmpfs.
    # This fixed program only reads descriptors; it never imports repository code.
    program = (
        "import os,stat,json\nfrom pathlib import PurePosixPath\n"
        + f"EXCLUDED={EXCLUDED!r}\n"
        + f"EXCLUDED_PREFIXES={EXCLUDED_PREFIXES!r}\nEXCLUDED_SUFFIXES={EXCLUDED_SUFFIXES!r}\n"
        + """
def excluded_path(path):
    return any(part.lower() in EXCLUDED or part.lower().startswith(EXCLUDED_PREFIXES)
               or part.lower().endswith(EXCLUDED_SUFFIXES) for part in PurePosixPath(path).parts)
"""
        + f"\nMAX_FILE={MAX_FILE_BYTES}\nMAX_TOTAL={MAX_TOTAL_BYTES}\n"
        + """
files = {}
total = 0
entries = 0
for directory, dirs, names, dirfd in os.fwalk('/workspace', follow_symlinks=False):
    relative = os.path.relpath(directory, '/workspace')
    prefix = '' if relative == '.' else relative + '/'
    for name in list(dirs):
        path = prefix + name
        if excluded_path(path):
            dirs.remove(name)
        elif not stat.S_ISDIR(os.stat(name, dir_fd=dirfd, follow_symlinks=False).st_mode):
            raise ValueError('Workspace directory link is not allowed')
    for name in names:
        entries += 1
        if entries > 4096:
            raise ValueError('Workspace has too many entries')
        path = prefix + name
        if excluded_path(path):
            continue
        fd = os.open(name, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK, dir_fd=dirfd)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
                raise ValueError('Only bounded regular files can be saved')
            data = stream.read(MAX_FILE + 1)
        total += len(data)
        if len(data) > MAX_FILE or total > MAX_TOTAL or len(files) >= 256:
            raise ValueError('Workspace size limit exceeded')
        files[path] = data.decode('utf-8')
print(json.dumps(files, ensure_ascii=False))
"""
    )
    result = sandbox.run(
        "python -I -c " + shlex.quote(program),
        timeout=20,
        output_limit=MAX_TOTAL_BYTES * 6 + 262144,
    )
    if result["returncode"] != 0 or result["truncated"]:
        raise InvalidPatch("Cannot save workspace: unsupported link, binary file or size limit")
    try:
        return validate_files(json.loads(result["output"]))
    except (ValueError, TypeError):
        raise InvalidPatch("Cannot save invalid project snapshot") from None
