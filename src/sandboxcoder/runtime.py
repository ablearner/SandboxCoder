"""Owned Docker sandboxes. No host mounts, credentials, or user-supplied Docker options."""

import base64
import contextlib
import difflib
import json
import shlex
import threading
import time
from uuid import uuid4

import docker
from docker.errors import NotFound

OWNER_LABEL = "io.sandboxcoder.owner"
TASK_LABEL = "io.sandboxcoder.task"
PHASE_LABEL = "io.sandboxcoder.phase"
SOURCE_LIMIT = 65536


class CommandTimeout(RuntimeError):
    pass


class Cancelled(RuntimeError):
    pass


class InvalidPatch(ValueError):
    pass


def make_patch(original: str, candidate: str) -> str:
    if len(candidate.encode()) > SOURCE_LIMIT or "\x00" in candidate:
        raise InvalidPatch("Source exceeds size limit or contains null bytes")
    # Canonical newline makes the emitted unified patch independently applicable.
    if not candidate.endswith("\n"):
        raise InvalidPatch("Source must end with a newline")
    return "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            candidate.splitlines(keepends=True),
            fromfile="a/source.py",
            tofile="b/source.py",
        )
    )


class DockerManager:
    def __init__(self, settings):
        self.settings = settings
        self.client = docker.from_env(timeout=10)
        self.owner = settings.owner

    def image_id(self):
        return self.client.images.get(self.settings.image).id

    def owned_containers(self, task_id=None):
        labels = [f"{OWNER_LABEL}={self.owner}"]
        if task_id:
            labels.append(f"{TASK_LABEL}={task_id}")
        return self.client.containers.list(all=True, filters={"label": labels})

    def cleanup(self, task_id):
        for container in self.owned_containers(task_id):
            with contextlib.suppress(NotFound):
                container.remove(force=True, v=True)
        if self.owned_containers(task_id):
            raise RuntimeError("Sandbox cleanup incomplete")

    def cleanup_all(self):
        for container in self.owned_containers():
            with contextlib.suppress(NotFound):
                container.remove(force=True, v=True)
        if self.owned_containers():
            raise RuntimeError("Sandbox cleanup incomplete")

    def create(self, task_id, phase, *, image_id=None, abort=None):
        container = self.client.containers.run(
            image_id or self.image_id(),
            ["sleep", "infinity"],
            detach=True,
            name=f"sandboxcoder-{self.owner[:8]}-{uuid4().hex[:12]}",
            user="10001:10001",
            working_dir="/workspace",
            network_mode="none",
            read_only=True,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            mem_limit="512m",
            memswap_limit="512m",
            nano_cpus=1_000_000_000,
            pids_limit=64,
            init=True,
            tmpfs={
                "/workspace": "rw,nosuid,nodev,size=128m,uid=10001,gid=10001,mode=0700",
                "/tmp": "rw,nosuid,nodev,size=32m,mode=1777",
                "/checks": "rw,nosuid,nodev,size=8m,uid=0,gid=0,mode=0755",
            },
            environment={
                "HOME": "/tmp",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONUNBUFFERED": "1",
                "LANG": "C.UTF-8",
            },
            labels={OWNER_LABEL: self.owner, TASK_LABEL: task_id, PHASE_LABEL: phase},
            log_config=docker.types.LogConfig(type="none"),
        )
        return Sandbox(self, container, abort=abort)


class Sandbox:
    def __init__(self, manager, container, abort=None):
        self.manager, self.container = manager, container
        self.abort = abort or (lambda: False)
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        if not self.closed:
            with contextlib.suppress(NotFound):
                self.container.remove(force=True, v=True)
            self.closed = True

    def put_files(self, files, *, checks=False):
        # Docker's archive endpoint refuses read-only rootfs even for writable tmpfs.
        # Provision bounded inputs with a fixed program. Only /checks provisioning uses
        # root; workspace provisioning and every agent command run as 10001.
        for name, content in files.items():
            if "/" in name or name in (".", "..") or len(content.encode()) > SOURCE_LIMIT:
                raise ValueError("Invalid sandbox input")
            path = ("/checks/" if checks else "/workspace/") + name
            payload = base64.b64encode(content.encode()).decode()
            uid = 0 if checks else 10001
            mode = 0o444 if checks else 0o644
            script = (
                "import os,base64; "
                f"fd=os.open({path!r},os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,{mode}); "
                f"os.write(fd,base64.b64decode({payload!r})); os.close(fd)"
            )
            result = self.container.exec_run(
                ["/usr/local/bin/python", "-I", "-c", script], user=f"{uid}:{uid}"
            )
            if result.exit_code != 0:
                raise RuntimeError("Failed to provision sandbox inputs")

    def run(self, command, *, timeout=None, output_limit=None, on_output=None):
        if len(command) > SOURCE_LIMIT:
            raise ValueError("Command exceeds limit")
        timeout = timeout or self.manager.settings.command_timeout
        if self.abort():
            self.close()
            raise Cancelled("Task cancelled or deadline reached")
        api = self.manager.client.api
        exec_id = api.exec_create(
            self.container.id,
            ["/bin/bash", "-c", command],
            workdir="/workspace",
            user="10001:10001",
            stdout=True,
            stderr=True,
        )["Id"]
        data = bytearray()
        total = 0
        errors = []
        done = threading.Event()
        limit = output_limit or self.manager.settings.output_limit

        def drain():
            nonlocal total
            try:
                for chunk in api.exec_start(exec_id, stream=True):
                    total += len(chunk)
                    if len(data) < limit:
                        data.extend(chunk[: limit - len(data)])
            except Exception as exc:  # noqa: BLE001 - propagate transport errors to caller
                errors.append(exc)
            finally:
                done.set()

        thread = threading.Thread(target=drain, daemon=True)
        started = time.monotonic()
        thread.start()
        reported = 0
        while not done.wait(0.05):
            if on_output and len(data) > reported:
                end = len(data)
                on_output(bytes(data[reported:end]).decode("utf-8", errors="replace"))
                reported = end
            if self.abort():
                self.close()
                done.wait(2)
                raise Cancelled("Task cancelled or deadline reached")
            if time.monotonic() - started >= timeout:
                self.close()
                done.wait(2)
                raise CommandTimeout("Command deadline exceeded; sandbox terminated")
        if on_output and len(data) > reported:
            on_output(bytes(data[reported:]).decode("utf-8", errors="replace"))
        if errors:
            raise RuntimeError("Sandbox execution transport failed") from errors[0]
        info = api.exec_inspect(exec_id)
        if info.get("Running"):
            self.close()
            raise RuntimeError("Output stream ended before command completed")
        output = data.decode("utf-8", errors="replace")
        if total > limit:
            output += "\n[output truncated]"
        return {
            "output": output,
            "returncode": info["ExitCode"],
            "truncated": total > limit,
            "seconds": round(time.monotonic() - started, 3),
        }

    def read_file(self, name):
        if name not in {"source.py", "test_public.py"}:
            raise InvalidPatch("Artifact name is not allowed")
        # A trusted Python executable reads the file without importing repository code.
        script = (
            "import os,stat,sys; "
            f"p={('/workspace/' + name)!r}; "
            "fd=os.open(p, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK); s=os.fstat(fd); "
            f"assert stat.S_ISREG(s.st_mode) and s.st_size <= {SOURCE_LIMIT}; "
            f"data=os.read(fd, {SOURCE_LIMIT + 1}); os.close(fd); "
            f"assert len(data) <= {SOURCE_LIMIT}; sys.stdout.write(data.decode('utf-8'))"
        )
        result = self.run("python -I -c " + shlex.quote(script), timeout=5)
        if result["returncode"] != 0 or result["truncated"]:
            raise InvalidPatch("Artifact missing, non-regular, too large or not UTF-8")
        return result["output"]

    def export_source(self, case):
        listing = self.run(
            "python -I -c "
            + shlex.quote("import os,json; print(json.dumps(os.listdir('/workspace')))"),
            timeout=5,
        )
        try:
            files = set(json.loads(listing["output"]))
        except (ValueError, TypeError):
            raise InvalidPatch("Cannot inspect modified workspace") from None
        if files - {"source.py", "test_public.py", ".git", "__pycache__"}:
            raise InvalidPatch("Only source.py may be changed")
        if self.read_file("test_public.py") != case.public_tests:
            raise InvalidPatch("Public tests must not be changed")
        source = self.read_file("source.py")
        patch = make_patch(case.source, source)
        if not patch:
            raise InvalidPatch("Agent produced no source change")
        return source, patch
