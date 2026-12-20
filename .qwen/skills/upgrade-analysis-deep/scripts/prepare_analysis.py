#!/usr/bin/env python3
"""Prepare the offline inputs for a deep upgrade analysis."""

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory


GIT = ["git", "--no-lazy-fetch", "--no-replace-objects", "-c", "advice.graftFileDeprecated=false"]
REPO_ID = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


def git_env():
    env = os.environ.copy()
    for name in ("GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                 "GIT_NAMESPACE", "GIT_SHALLOW_FILE", "GIT_WORK_TREE"):
        env.pop(name, None)
    env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0",
               GIT_GRAFT_FILE=os.devnull)
    return env


class PrepareError(Exception):
    pass


class LocalGit:
    def __init__(self, path):
        self.env = git_env()
        # Older Git versions can silently ignore GIT_NO_LAZY_FETCH.
        check = subprocess.run([*GIT, "version"], env=self.env, capture_output=True)
        if check.returncode:
            raise PrepareError("Git must support --no-lazy-fetch to prepare analysis locally")
        self.path = path.resolve()
        canonical = self.run("rev-parse", "--absolute-git-dir").stdout.removesuffix(b"\n")
        self.path = Path(os.fsdecode(canonical))

    def run(self, *args, check=True):
        command = [*GIT, "--git-dir", str(self.path), *args]
        result = subprocess.run(command, env=self.env, capture_output=True)
        if check and result.returncode:
            raise PrepareError(self.error(args[0], result))
        return result

    @staticmethod
    def error(operation, result):
        diagnostic = result.stderr.decode("utf-8", errors="replace").strip()
        return diagnostic or f"git {operation} exited with status {result.returncode}"

    def resolve_commit(self, revision):
        result = self.run("rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}",
                          check=False)
        if result.returncode:
            raise PrepareError(f"Cannot resolve {revision!r} to a commit: "
                               + self.error("rev-parse", result))
        return result.stdout.decode("ascii").strip()

    def is_ancestor(self, base, tip):
        result = self.run("merge-base", "--is-ancestor", base, tip, check=False)
        if result.returncode not in (0, 1):
            raise PrepareError(self.error("merge-base", result))
        return result.returncode == 0


@dataclass(frozen=True)
class Commit:
    sha: str
    parents: list
    tree: str
    date: str
    author: str
    subject: str
    body: str

    def graph_record(self):
        return {"sha": self.sha, "parents": self.parents, "tree": self.tree}


def read_commits(git, base, tip):
    fields = "%H%x00%P%x00%T%x00%cI%x00%an%x00%s%x00%b"
    raw = git.run("log", "--topo-order", "--no-show-signature", "--no-notes",
                  "--no-color", "--encoding=UTF-8", "-z", f"--format=tformat:{fields}",
                  f"{base}..{tip}", "--").stdout
    if not raw:
        return []
    records = raw.decode("utf-8", errors="replace").split("\x00")
    if records.pop() != "" or len(records) % 7:
        raise PrepareError("Unexpected Git commit record format")
    commits = []
    for offset in range(0, len(records), 7):
        sha, parents, tree, date, author, subject, body = records[offset:offset + 7]
        commits.append(Commit(sha, parents.split(), tree, date, author, subject, body))
    return commits


def literal_message(body):
    """Keep Markdown in a commit message from becoming part of the report structure."""
    longest = max((len(run) for run in re.findall(r"`+", body)), default=0)
    fence = "`" * max(3, longest + 1)
    body = body.rstrip("\n")
    return f"{fence}text\n{body}\n{fence}"


def render_changelog(repo, base, tip, commits, chunk_id=None):
    title = f"# {repo} — changelog"
    if chunk_id is not None:
        title += f" — chunk {chunk_id}"
    lines = [title, "", f"Range: `{base}..{tip}`", f"Commits: {len(commits)}"]
    if chunk_id is not None:
        lines.extend(["", "Commit SHAs:"])
        lines.extend(f"- `{commit.sha}`" for commit in commits)

    for commit in commits:
        subject = commit.subject or "(empty subject)"
        if len(commit.parents) > 1:
            subject = f"[Merge] {subject}"
        lines.extend(["", f"### {subject}", "",
                      f"`{commit.sha}` — {commit.author}, {commit.date}"])
        if commit.body.strip():
            lines.extend(["", literal_message(commit.body)])
    return "\n".join(lines) + "\n"


def changed_paths(git, base, tip):
    result = git.run("diff", "--name-status", "--no-renames", "--no-relative",
                     "--no-ext-diff", "--no-textconv", "--ignore-submodules=none",
                     "-O", os.devnull, "-z", base, tip, "--", check=False)
    if result.returncode:
        return None, git.error("diff", result)

    paths = []
    if result.stdout:
        fields = result.stdout.split(b"\x00")
        if fields.pop() != b"" or len(fields) % 2:
            raise PrepareError("Unexpected Git changed-path record format")
        for index in range(0, len(fields), 2):
            status, path = fields[index:index + 2]
            paths.append({"status": status.decode("ascii"), "path": os.fsdecode(path)})
    return paths, None


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def prepare(args):
    run_dir = args.run_dir.resolve()
    if "\n" in str(run_dir) or "\r" in str(run_dir):
        raise PrepareError("Resolved --run-dir must not contain LF or CR")

    git = LocalGit(args.git_dir)
    base = git.resolve_commit(args.base)
    tip = git.resolve_commit(args.tip)
    if base != tip and git.run("rev-parse", "--is-shallow-repository").stdout.strip() == b"true":
        raise PrepareError("Shallow Git history cannot establish full coverage of A..B")
    ancestor = git.is_ancestor(base, tip)
    commits = read_commits(git, base, tip)
    paths, reason = changed_paths(git, base, tip)
    if reason is not None:
        print(f"Changed paths unavailable: {reason}", file=sys.stderr)

    manifest_path = run_dir / "manifest.json"
    if os.path.lexists(manifest_path):
        raise PrepareError(f"Manifest already exists: {manifest_path}")
    run_dir.mkdir(parents=True, exist_ok=True)
    changelog = run_dir / "changelog.md"
    graph = run_dir / "graph.json"
    paths_file = run_dir / "paths.json" if paths is not None else None
    manifest = {
        "schema_version": 1,
        "repo": args.repo,
        "git_dir": str(git.path),
        "run_dir": str(run_dir),
        "base_sha": base,
        "tip_sha": tip,
        "base_is_ancestor": ancestor,
        "status": "ready" if commits else "empty_commit_range",
        "commit_count": len(commits),
        "changelog_path": str(changelog),
        "graph_path": str(graph),
        "changed_paths": {
            "status": "ok" if paths_file else "unavailable",
            "path": str(paths_file) if paths_file else None,
            "reason": reason,
        },
        "settings": {
            "max_agents": args.max_agents,
            "chunk_size": args.chunk_size,
            "max_checks": args.max_checks,
            "max_diff_bytes": args.max_diff_bytes,
            "max_diff_bytes_per_call": args.max_diff_bytes_per_call,
            "network": args.network,
        },
        "chunks": [],
    }

    with TemporaryDirectory(prefix=".prepare-", dir=run_dir) as temporary:
        stage = Path(temporary)
        (stage / changelog.name).write_text(
            render_changelog(args.repo, base, tip, commits), encoding="utf-8")
        write_json(stage / graph.name, [commit.graph_record() for commit in commits])
        if paths_file:
            write_json(stage / paths_file.name, paths)
        for chunk_id, offset in enumerate(range(0, len(commits), args.chunk_size), start=1):
            chunk = commits[offset:offset + args.chunk_size]
            input_path = run_dir / f"chunk-{chunk_id:02d}.md"
            (stage / input_path.name).write_text(
                render_changelog(args.repo, base, tip, chunk, chunk_id), encoding="utf-8")
            manifest["chunks"].append({
                "id": chunk_id,
                "shas": [commit.sha for commit in chunk],
                "input_path": str(input_path),
                "report_path": str(run_dir / f"report-{chunk_id:02d}.md"),
            })
        write_json(stage / manifest_path.name, manifest)
        lock_path = run_dir / ".prepare.lock"
        lock_path.touch(exist_ok=False)
        try:
            if os.path.lexists(manifest_path):
                raise PrepareError(f"Manifest already exists: {manifest_path}")
            for artifact in stage.iterdir():
                if artifact.name != manifest_path.name:
                    artifact.replace(run_dir / artifact.name)
            (stage / manifest_path.name).replace(manifest_path)
        finally:
            lock_path.unlink()
    return manifest_path


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be a nonnegative integer")
    return number


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("prepare", help="prepare changelog, graph, paths and chunks")
    command.add_argument("--git-dir", required=True, type=Path)
    command.add_argument("--repo", required=True)
    command.add_argument("--base", required=True)
    command.add_argument("--tip", required=True)
    command.add_argument("--run-dir", required=True, type=Path)
    command.add_argument("--max-agents", type=positive, default=4)
    command.add_argument("--chunk-size", type=positive, default=50)
    command.add_argument("--max-checks", type=nonnegative, default=15)
    command.add_argument("--max-diff-bytes", type=positive, default=262144)
    command.add_argument("--max-diff-bytes-per-call", type=positive, default=32768)
    command.add_argument("--network", choices=("offline", "online"), default="offline")
    args = parser.parse_args(argv)
    if not REPO_ID.fullmatch(args.repo):
        command.error("--repo must be an owner/name identifier")
    if not args.base or not args.tip:
        command.error("--base and --tip must be nonempty Git revisions")
    try:
        print(prepare(args))
    except (OSError, PrepareError) as error:
        print(f"prepare: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
