"""Fixed stdlib-only program executed with python -I inside a task container."""

import base64
import json
import os
import stat
import subprocess
import sys
import uuid


def main(args):
    # Policy is supplied by the trusted controller, never by model arguments.
    excluded, prefixes, suffixes = args.pop("policy")
    limit = args.pop("max_file")

    def blocked(path):
        return any(
            part.lower() in excluded
            or part.lower().startswith(tuple(prefixes))
            or part.lower().endswith(tuple(suffixes))
            for part in path.split("/")
        )

    def directory(parts, create=False):
        fd = os.open("/workspace", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in parts:
                if create:
                    try:
                        os.mkdir(part, dir_fd=fd)
                    except FileExistsError:
                        pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            return fd
        except BaseException:
            os.close(fd)
            raise

    path = args["path"]
    parts = path.split("/") if path else []
    op = args["op"]
    if op == "mkdir":
        os.close(directory(parts, True))
        return {}
    if op == "readdir":
        fd = directory(parts)
        try:
            names = os.listdir(fd)
            if len(names) > 4096:
                raise ValueError("Directory entry limit exceeded")
            return [n for n in names if not blocked(n)]
        finally:
            os.close(fd)
    if not parts:
        if op == "stat":
            return {"directory": True}
        if op not in ("grep", "glob"):
            raise ValueError("Expected a file path")
    fd = directory(parts[:-1])
    try:
        name = parts[-1] if parts else "."
        if op == "write":
            data = args["content"].encode("utf-8")
            if len(data) > limit or b"\x00" in data:
                raise ValueError("Only bounded UTF-8 text is supported")
            try:
                if not stat.S_ISREG(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                    raise ValueError("Expected a regular file; links are not allowed")
            except FileNotFoundError:
                pass
            temp = ".sc-write-" + uuid.uuid4().hex
            try:
                dest = os.open(
                    temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=fd
                )
                with os.fdopen(dest, "wb") as stream:
                    stream.write(data)
                os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                try:
                    os.unlink(temp, dir_fd=fd)
                except FileNotFoundError:
                    pass
            return {}
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ValueError("Only regular files and directories are allowed; no links")
        if op == "stat":
            return {"directory": stat.S_ISDIR(info.st_mode)}
        if op in ("read", "access"):
            source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(source, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                    raise ValueError("Only bounded regular files can be read")
                data = stream.read(limit + 1)
            if len(data) > limit or b"\x00" in data:
                raise ValueError("Only bounded UTF-8 text is supported")
            data.decode("utf-8")
            return {"data": base64.b64encode(data).decode()} if op == "read" else {}
        if op in ("grep", "glob"):
            target = "/workspace" + ("/" + path if path else "")
            command = ["rg", "--no-config", "--hidden", "--no-require-git", "--color", "never"]
            if op == "glob":
                if not stat.S_ISDIR(info.st_mode):
                    raise ValueError("find requires a directory")
                command += ["--files"]
                cwd = target
            else:
                command += [
                    "--json",
                ]
                if args.get("ignoreCase"):
                    command += ["--ignore-case"]
                if args.get("literal"):
                    command += ["--fixed-strings"]
                if args.get("glob"):
                    command += ["--glob", args["glob"]]
                if args.get("context"):
                    command += ["--context", str(args["context"])]
                command += ["--regexp", args["pattern"]]
                cwd = "/workspace"
            # Append policy globs last so model-supplied globs cannot re-include them.
            for entry in excluded:
                command += ["--iglob", "!**/" + entry, "--iglob", "!**/" + entry + "/**"]
            for entry in prefixes:
                command += ["--iglob", "!**/" + entry + "*", "--iglob", "!**/" + entry + "*/**"]
            for entry in suffixes:
                command += ["--iglob", "!**/*" + entry]
            command += ["--", "." if op == "glob" else (path or ".")]
            count = args.get("limit", 1000 if op == "glob" else 100)
            if op == "glob":
                with subprocess.Popen(
                    command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
                ) as proc:
                    data = proc.stdout.read(65537)
                    truncated = len(data) > 65536
                    if truncated:
                        proc.terminate()
                    code = proc.wait()
                if not truncated and code not in (0, 1):
                    raise ValueError(data[:1000].decode("utf-8", errors="replace"))
                lines = data[:65536].decode("utf-8", errors="replace").splitlines()
                return {"lines": lines[:count], "truncated": truncated or len(lines) > count}
            # rg JSON keeps filenames separate from source text and distinguishes matches
            # from context. The native limit counts matches, not output/context lines.
            lines, matches, size, truncated = [], 0, 0, False
            final_path, context_end, diagnostic = None, 0, ""
            # A supported single-line file can exceed the display budget; parse it
            # before clipping its preview. Allow worst-case JSON string escaping.
            record_limit = limit * 6 + 65536
            with subprocess.Popen(
                command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
            ) as proc:
                while raw := proc.stdout.readline(record_limit + 1):
                    if len(raw) > record_limit:
                        truncated = True
                        break
                    try:
                        record = json.loads(raw)
                    except ValueError:
                        diagnostic = (diagnostic + raw.decode("utf-8", errors="replace"))[:1000]
                        continue
                    kind, data = record.get("type"), record.get("data", {})
                    if kind not in ("match", "context"):
                        continue
                    name = data.get("path", {}).get("text")
                    text = data.get("lines", {}).get("text")
                    number = data.get("line_number")
                    if name is None or text is None or number is None:
                        truncated = True
                        break
                    is_match = kind == "match"
                    if matches >= count:
                        in_window = name == final_path and number <= context_end
                        if is_match:
                            truncated = True
                        if not in_window:
                            if is_match:
                                break
                            continue
                        is_match = False
                    elif is_match:
                        matches += 1
                        if matches == count:
                            final_path, context_end = name, number + args.get("context", 0)
                    separator = ":" if is_match else "-"
                    text = text.rstrip("\r\n")
                    line = f"{name.removeprefix('./')}{separator}{number}{separator} {text[:500]}"
                    if len(text) > 500:
                        line += " [line truncated]"
                    size += len(line.encode()) + 1
                    if size > 65536:
                        truncated = True
                        break
                    lines.append(line)
                if proc.poll() is None and truncated:
                    proc.terminate()
                code = proc.wait()
            if not truncated and code not in (0, 1):
                raise ValueError(diagnostic or "Search failed")
            return {"lines": lines, "truncated": truncated}
        raise ValueError("Unknown filesystem operation")
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        print(json.dumps({"value": main(json.loads(sys.argv[1]))}, ensure_ascii=False))
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(json.dumps({"error": str(error)[:1000]}))
