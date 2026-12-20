#!/usr/bin/env python3
"""Read a local Git patch for literal files at the revisions pinned by prepare."""

import argparse
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import time


class DiffFailure(Exception):
    def __init__(self, status, reason, diagnostic=None):
        super().__init__(diagnostic or reason)
        self.status = status
        self.reason = reason


class LocalGit:
    def __init__(self, git_dir, timeout):
        self.command = [
            "git", "--no-lazy-fetch", "--no-replace-objects", f"--git-dir={git_dir}",
            "-c", "core.bare=true", "-c", "advice.graftFileDeprecated=false",
        ]
        self.deadline = time.monotonic() + timeout
        self.env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        self.env.update(
            LC_ALL="C",
            GIT_ALLOW_PROTOCOL="",
            GIT_NO_LAZY_FETCH="1",
            GIT_TERMINAL_PROMPT="0",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_ATTR_NOSYSTEM="1",
            GIT_GRAFT_FILE=os.devnull,
            GIT_SHALLOW_FILE=os.devnull,
        )

    def remaining(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise DiffFailure("timeout", "git_timeout")
        return remaining

    def run(self, *args, limit=None, data=b""):
        stdout = bytearray()
        stderr = bytearray()
        with tempfile.TemporaryFile() as input_file, selectors.DefaultSelector() as selector:
            input_file.write(data)
            input_file.seek(0)
            self.remaining()
            with subprocess.Popen(
                self.command + list(args),
                stdin=input_file,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=self.env,
                start_new_session=True,
            ) as process:
                try:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    selector.register(process.stderr, selectors.EVENT_READ)
                    while selector.get_map():
                        for key, _ in selector.select(self.remaining()):
                            if key.fileobj is process.stdout:
                                size = 65536 if limit is None else min(65536, limit + 1 - len(stdout))
                                block = os.read(key.fd, size)
                                stdout.extend(block)
                                if limit is not None and len(stdout) > limit:
                                    return bytes(stdout[:limit]), True
                            else:
                                block = os.read(key.fd, 65536)
                                stderr.extend(block[:16384 - len(stderr)])
                            if not block:
                                selector.unregister(key.fileobj)
                    returncode = process.wait(timeout=self.remaining())
                except subprocess.TimeoutExpired as exc:
                    raise DiffFailure("timeout", "git_timeout") from exc
                finally:
                    if process.returncode is None:
                        # On timeout or truncation, also stop children holding the pipes open.
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        process.wait()

        if returncode:
            diagnostic = stderr.decode(errors="replace").strip()
            if "unknown option: --no-lazy-fetch" in diagnostic:
                raise DiffFailure("unavailable", "no_lazy_fetch_unsupported", diagnostic)
            if any(message in diagnostic.lower() for message in (
                "bad object", "bad tree object",
                "could not read", "failed to read", "missing blob",
                "not a valid object name", "invalid object", "unable to read ",
            )):
                raise DiffFailure("unavailable", "missing_object", diagnostic)
            raise DiffFailure("error", "git_error", diagnostic)
        return bytes(stdout), False

    def output(self, *args, data=b""):
        return self.run(*args, data=data)[0]


def check_objects(git, oids, object_type):
    oids = sorted(set(oids))
    if not oids:
        return
    types = git.output("cat-file", "--batch-check=%(objecttype)",
                       data=b"\n".join(oids) + b"\n").splitlines()
    if len(types) != len(oids):
        raise DiffFailure("error", "invalid_object_response")
    for oid, actual_type in zip(oids, types):
        if actual_type.endswith(b" missing"):
            raise DiffFailure("unavailable", "missing_object",
                              f"Missing {object_type.decode()} object {oid.decode()}")
        if actual_type != object_type:
            raise DiffFailure("error", "unexpected_object_type",
                              f"Expected {object_type.decode()} at {oid.decode()}")


def literal_pathspecs(paths):
    # A Git literal pathspec also matches descendants. Exclude them, placing any
    # explicitly requested descendants into another invocation.
    groups = []
    for path in sorted(set(paths)):
        for group in groups:
            if all(not path.startswith(earlier + "/") for earlier in group):
                group.append(path)
                break
        else:
            groups.append([path])
    for group in groups:
        yield [f":(top,literal){path}" for path in group] + [
            f":(top,exclude,literal){path}/" for path in group
        ]


def comparison(git, args, result):
    right = result["right_sha"]
    if args.kind == "commit":
        check_objects(git, [right.encode()], b"commit")
        headers = git.output("cat-file", "commit", right).partition(b"\n\n")[0]
        parents = [line.removeprefix(b"parent ").decode("ascii")
                   for line in headers.splitlines() if line.startswith(b"parent ")]
        if not parents and args.parent == 1:
            return ["--root", right]
        if args.parent > len(parents):
            raise DiffFailure("error", "invalid_parent",
                              f"{right} has no parent numbered {args.parent}")
        result["left_sha"] = parents[args.parent - 1]

    left = result["left_sha"]
    check_objects(git, [left.encode(), right.encode()], b"commit")
    return [left, right]


def compare_paths(git, args, result):
    revisions = comparison(git, args, result)
    base_command = [
        f"--attr-source={result['right_sha']}",
        "diff-tree", "-r", "--no-commit-id", "--no-renames", "--no-ext-diff",
        "--no-textconv", "--no-color", "--no-relative", "--ignore-submodules=none",
        "--submodule=short", "--src-prefix=a/", "--dst-prefix=b/",
    ]
    comparisons = []
    blob_oids = set()
    for pathspecs in literal_pathspecs(args.path):
        selection = revisions + ["--"] + pathspecs
        raw = git.output(*base_command, "--raw", "--no-abbrev", "-z", *selection)
        if not raw:
            continue
        comparisons.append(selection)
        for header in raw.split(b"\0")[::2][:-1]:
            old_mode, new_mode, old_oid, new_oid, _ = header[1:].split()
            # Regular files and symlinks are blobs. Gitlinks are commit IDs.
            for mode, oid in ((old_mode, old_oid), (new_mode, new_oid)):
                if mode.startswith((b"100", b"120")):
                    blob_oids.add(oid)

    check_objects(git, blob_oids, b"blob")
    contains_text = False
    for selection in comparisons:
        stats = git.output(*base_command, "--numstat", "-z", *selection)
        for entry in stats.split(b"\0")[:-1]:
            if entry.startswith(b"-\t-\t"):
                result["contains_binary"] = True
            else:
                contains_text = True

    patch = bytearray()
    for selection in comparisons:
        block, truncated = git.run(*base_command, "-p", *selection,
                                   limit=args.max_bytes - len(patch))
        patch.extend(block)
        if truncated:
            return "truncated", "byte_limit", patch
    if not patch:
        return "empty", None, patch
    if result["contains_binary"] and not contains_text:
        return "binary_only", None, patch
    return "ok", None, patch


def write_patch(destination, patch):
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(dir=destination.parent, delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(patch)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def positive_timeout(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a positive number of seconds")
    return number


def full_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", value)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--kind", choices=("net", "commit"), required=True)
    parser.add_argument("--sha")
    parser.add_argument("--parent", type=positive_int, help="parent number for commit diffs (default: 1)")
    parser.add_argument("--path", action="append", required=True, help="literal file path relative to the repository root")
    parser.add_argument("--max-bytes", type=positive_int, default=32768)
    parser.add_argument("--timeout", type=positive_timeout, default=30, help="Git timeout in seconds (default: 30)")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.kind == "commit" and not full_sha(args.sha):
        parser.error("--kind commit requires a full --sha")
    if args.kind == "net" and (args.sha is not None or args.parent is not None):
        parser.error("--sha and --parent require --kind commit")
    if any(any(part in ("", ".", "..") for part in path.split("/")) for path in args.path):
        parser.error("--path must be a non-empty repository-relative file path")
    args.parent = args.parent or 1

    result = dict(status="error", left_sha=None, right_sha=None, paths=args.path,
                  patch_path=None, patch_bytes=0, contains_binary=False, reason=None)
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        base, tip = manifest["base_sha"], manifest["tip_sha"]
        git_dir, run_dir = Path(manifest["git_dir"]), Path(manifest["run_dir"])
        if (manifest["schema_version"] != 1 or not full_sha(base) or not full_sha(tip)
                or len(base) != len(tip) or not git_dir.is_absolute() or not run_dir.is_absolute()):
            raise ValueError("Invalid manifest version, revisions, or directories")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result["reason"] = "invalid_manifest"
        print(exc, file=sys.stderr)
    else:
        evidence = run_dir.resolve() / "evidence"
        destination = args.out.resolve()
        if evidence not in destination.parents:
            parser.error("--out must be inside the run directory's evidence directory")
        if args.sha is not None and len(args.sha) != len(base):
            parser.error("--sha must use the manifest repository's object ID format")
        result["left_sha"] = base.lower() if args.kind == "net" else None
        result["right_sha"] = tip.lower() if args.kind == "net" else args.sha.lower()
        try:
            status, reason, patch = compare_paths(LocalGit(git_dir, args.timeout), args, result)
            if patch:
                write_patch(destination, patch)
                result["patch_path"] = str(destination)
                result["patch_bytes"] = len(patch)
            result.update(status=status, reason=reason)
        except DiffFailure as exc:
            result.update(status=exc.status, reason=exc.reason)
            print(exc, file=sys.stderr)
        except (OSError, ValueError) as exc:
            result["reason"] = "read_diff_error"
            print(exc, file=sys.stderr)

    print(json.dumps(result))
    return int(result["status"] in {"unavailable", "timeout", "error"})


if __name__ == "__main__":
    sys.exit(main())
