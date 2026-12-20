import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from git_fixture_env import git_fixture_env


SCRIPT = (Path(__file__).resolve().parents[1] / ".qwen" / "skills"
          / "upgrade-analysis-deep" / "scripts" / "prepare_analysis.py")


class PrepareTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "source repo"
        self.repo.mkdir()
        self.git("init", "--initial-branch=main", "--quiet")
        self.git("config", "user.name", "Prepare Test")
        self.git("config", "user.email", "prepare@example.invalid")
        self.base = self.commit("base", "include/start.hpp", "base\n")

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            check=True, capture_output=True, encoding="utf-8", env=git_fixture_env(),
        ).stdout.rstrip("\n")

    def commit(self, title, path=None, contents=None, *, body=None):
        if path is not None:
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(contents, encoding="utf-8")
            self.git("add", "--", path)
        args = ["commit", "--quiet", "--allow-empty", "-m", title]
        if body is not None:
            args.extend(["-m", body])
        self.git(*args)
        return self.git("rev-parse", "HEAD")

    def invoke(self, base, tip, *, run_name="run dir", git_dir=None, extra=(), env=None):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "prepare", "--repo", "owner/project",
             "--base", base, "--tip", tip, "--git-dir", str(git_dir or self.repo / ".git"),
             "--run-dir", run_name, *extra],
            cwd=self.root, env=env, capture_output=True, encoding="utf-8",
        )

    def prepare(self, base, tip, **kwargs):
        result = self.invoke(base, tip, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        run_dir = self.root / kwargs.get("run_name", "run dir")
        manifest_path = run_dir / "manifest.json"
        self.assertEqual(result.stdout, str(manifest_path) + "\n")
        manifest = self.read_json(manifest_path)
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["run_dir"], str(run_dir))
        return manifest

    @staticmethod
    def read_json(path):
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def read_paths(self, manifest):
        self.assertEqual(manifest["changed_paths"]["status"], "ok")
        self.assertIsNone(manifest["changed_paths"]["reason"])
        return self.read_json(manifest["changed_paths"]["path"])

    def test_exact_chunks_and_moving_ref(self):
        for index in range(160):
            tip = self.commit(f"change {index}")
        self.git("tag", "-a", "base-release", "-m", "annotated", self.base)
        manifest = self.prepare("base-release", "main", extra=(
            "--chunk-size", "20", "--max-agents", "5", "--max-checks", "0",
            "--max-diff-bytes", "123", "--max-diff-bytes-per-call", "64",
        ))
        self.assertEqual(manifest["settings"], {
            "max_agents": 5, "chunk_size": 20, "max_checks": 0, "max_diff_bytes": 123,
            "max_diff_bytes_per_call": 64, "network": "offline",
        })
        self.assertEqual(manifest["commit_count"], 160)
        self.assertEqual(manifest["status"], "ready")
        self.assertEqual(manifest["base_sha"], self.base)
        self.assertEqual(manifest["tip_sha"], tip)
        self.assertTrue(manifest["base_is_ancestor"])
        self.assertEqual([len(chunk["shas"]) for chunk in manifest["chunks"]], [20] * 8)
        expected = self.git("rev-list", "--topo-order", f"{self.base}..{tip}").splitlines()
        actual = []
        for chunk_id, chunk in enumerate(manifest["chunks"], 1):
            self.assertEqual(chunk["id"], chunk_id)
            actual.extend(chunk["shas"])
            markdown = Path(chunk["input_path"]).read_text(encoding="utf-8")
            self.assertEqual([line[3:-1] for line in markdown.splitlines() if line.startswith("- `")],
                             chunk["shas"])
            self.assertFalse(Path(chunk["report_path"]).exists())
        self.assertEqual(actual, expected)
        self.assertEqual(len(set(actual)), 160)
        self.assertEqual([node["sha"] for node in self.read_json(manifest["graph_path"])], expected)

        self.commit("move main")
        self.assertEqual(self.read_json(self.root / "run dir" / "manifest.json"), manifest)

    def test_partial_chunk_and_message_fences(self):
        oldest = self.commit("oldest")
        middle = self.commit(
            "unclosed",
            body="## Outside\n\n````text\n### In code\n```\n## Still in code\n",
        )
        tip = self.commit(
            "closed",
            body=("# Outside\n\n~~~text\n### Tilde code\n~~~\n\n"
                  "```text\n### Backtick code\n```\n\n### After\n\x1e\x1f literal"),
        )
        manifest = self.prepare(self.base, tip, extra=("--chunk-size", "2"))
        self.assertEqual([chunk["shas"] for chunk in manifest["chunks"]], [[tip, middle], [oldest]])
        text = Path(manifest["changelog_path"]).read_text(encoding="utf-8")
        self.assertIn("````text\n# Outside", text)
        self.assertIn("### After", text)
        self.assertIn("~~~text\n### Tilde code\n~~~", text)
        self.assertIn("```text\n### Backtick code\n```", text)
        self.assertIn("`````text\n## Outside\n\n````text\n### In code\n```\n"
                      "## Still in code\n`````\n\n### oldest", text)
        self.assertIn("\x1e\x1f literal", text)

    def test_setext_and_container_headings_are_literal_message_data(self):
        body = "Release notes\n=============\n\n> # Quoted title\n\n- # List heading"
        tip = self.commit("message with headings", body=body)
        manifest = self.prepare(self.base, tip)
        for path in (manifest["changelog_path"], manifest["chunks"][0]["input_path"]):
            with self.subTest(path=path):
                rendered = Path(path).read_text(encoding="utf-8")
                self.assertIn(f"```text\n{body}\n```", rendered)

    def test_equal_and_ancestor_tip_empty_ranges_compare_trees(self):
        relative = "include/path\twith space\nand newline.hpp"
        tip = self.commit("update", relative, "tip\n")
        equal = self.prepare(tip, tip, run_name="equal")
        back = self.prepare(tip, self.base, run_name="ancestor")
        for manifest in (equal, back):
            self.assertEqual(manifest["status"], "empty_commit_range")
            self.assertEqual(manifest["commit_count"], 0)
            self.assertEqual(manifest["chunks"], [])
            self.assertEqual(self.read_json(manifest["graph_path"]), [])
        self.assertTrue(equal["base_is_ancestor"])
        self.assertEqual(self.read_paths(equal), [])
        self.assertFalse(back["base_is_ancestor"])
        self.assertEqual(self.read_paths(back), [{"status": "D", "path": relative}])

    def test_merge_and_revert(self):
        self.git("switch", "--quiet", "-c", "feature")
        feature = self.commit("new API", "include/api.hpp", "void new_api();\n")
        self.git("switch", "--quiet", "main")
        main = self.commit("main work")
        self.git("merge", "--quiet", "--no-ff", "feature", "-m", "merge")
        merge = self.git("rev-parse", "HEAD")
        self.git("revert", "--no-edit", "-m", "1", merge)
        tip = self.git("rev-parse", "HEAD")
        manifest = self.prepare(self.base, tip)
        graph = self.read_json(manifest["graph_path"])
        self.assertEqual([node["sha"] for node in graph],
                         self.git("rev-list", "--topo-order", f"{self.base}..{tip}").splitlines())
        by_sha = {node["sha"]: node for node in graph}
        self.assertEqual(by_sha[merge], {
            "sha": merge, "parents": [main, feature], "tree": self.git("rev-parse", f"{merge}^{{tree}}"),
        })
        self.assertEqual(by_sha[tip]["parents"], [merge])
        self.assertIn("### [Merge] merge", Path(manifest["changelog_path"]).read_text(encoding="utf-8"))
        self.assertEqual(self.read_paths(manifest), [])

    def test_divergence_and_bare_clone(self):
        self.git("switch", "--quiet", "-c", "side")
        side = self.commit("side", "side.txt", "side\n")
        self.git("switch", "--quiet", "main")
        main = self.commit("main", "main.txt", "main\n")
        bare = self.root / "bare.git"
        self.git("clone", "--quiet", "--bare", "--local", str(self.repo), str(bare))
        manifest = self.prepare(main, side, git_dir=bare)
        self.assertEqual(manifest["git_dir"], str(bare))
        self.assertFalse(manifest["base_is_ancestor"])
        self.assertEqual(manifest["chunks"][0]["shas"], [side])
        self.assertEqual(self.read_paths(manifest), [
            {"status": "D", "path": "main.txt"}, {"status": "A", "path": "side.txt"},
        ])

    def test_invalid_boundaries_and_limits_do_not_publish(self):
        for base, tip in (("bad-ref", self.base), (self.base, "bad-ref"),
                          (self.base, self.git("rev-parse", "HEAD:include/start.hpp"))):
            with self.subTest(base=base, tip=tip):
                result = self.invoke(base, tip)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Cannot resolve", result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertFalse((self.root / "run dir").exists())
        result = self.invoke(self.base, self.base, extra=("--chunk-size", "0"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("positive integer", result.stderr)

    def test_run_dir_rejects_line_breaks_in_absolute_path(self):
        for index, character in enumerate(("\n", "\r")):
            with self.subTest(character=repr(character)):
                direct = f"run{character}directory"
                target = self.root / f"target{character}directory"
                target.mkdir()
                alias = self.root / f"alias-{index}"
                alias.symlink_to(target, target_is_directory=True)
                through_symlink = str(alias / "run")
                for run_name in (direct, through_symlink):
                    result = self.invoke(self.base, self.base, run_name=run_name)
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout, "")
                    self.assertIn("Resolved --run-dir must not contain LF or CR", result.stderr)
                self.assertFalse((self.root / direct).exists())
                self.assertFalse((target / "run").exists())

    def test_git_without_lazy_fetch_guard_fails_before_repository_access(self):
        executable = self.root / "git"
        executable.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$PREPARE_TEST_GIT_CALLS"\nexit 129\n',
            encoding="utf-8",
        )
        executable.chmod(0o755)
        calls = self.root / "git-calls"
        result = self.invoke(self.base, self.base, env={
            **os.environ,
            "PATH": os.pathsep.join((str(self.root), os.environ["PATH"])),
            "PREPARE_TEST_GIT_CALLS": str(calls),
        })
        self.assertEqual(result.returncode, 1)
        self.assertIn("must support --no-lazy-fetch", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(calls.read_text(encoding="utf-8").splitlines(),
                         ["--no-lazy-fetch --no-replace-objects -c advice.graftFileDeprecated=false version"])
        self.assertFalse((self.root / "run dir").exists())

    def test_shallow_history_cannot_claim_full_range_coverage(self):
        tip = self.commit("local tip")
        (self.repo / ".git" / "shallow").write_text(self.base + "\n", encoding="ascii")
        result = self.invoke(self.base, tip)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Shallow Git history", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertFalse((self.root / "run dir").exists())
        equal = self.prepare(tip, tip, run_name="equal shallow")
        self.assertEqual(equal["status"], "empty_commit_range")
        self.assertEqual(self.read_paths(equal), [])

    def remove_object(self, oid):
        (self.repo / ".git" / "objects" / oid[:2] / oid[2:]).unlink()

    def test_partial_clone_handles_missing_blobs_and_trees_without_fetch(self):
        tip = self.commit("change", "include/start.hpp", "tip\n")
        blob = self.git("rev-parse", f"{tip}:include/start.hpp")
        tree = self.git("rev-parse", f"{tip}^{{tree}}")
        self.git("config", "remote.origin.url", "file:///nonexistent-prepare-test-remote")
        self.git("config", "remote.origin.promisor", "true")
        self.git("config", "remote.origin.partialclonefilter", "blob:none")
        self.remove_object(blob)
        trace = self.root / "trace.jsonl"
        env = {**os.environ, "GIT_TRACE2_EVENT": str(trace)}
        manifest = self.prepare(self.base, tip, env=env)
        self.assertEqual(self.read_paths(manifest), [{"status": "M", "path": "include/start.hpp"}])

        self.remove_object(tree)
        missing = self.prepare(self.base, tip, run_name="missing tree", env=env,
                               extra=("--network", "online"))
        self.assertEqual(missing["settings"]["network"], "online")
        self.assertEqual(missing["status"], "ready")
        self.assertEqual(missing["chunks"][0]["shas"], [tip])
        self.assertEqual(self.read_json(missing["graph_path"])[0]["tree"], tree)
        self.assertEqual(missing["changed_paths"]["status"], "unavailable")
        self.assertIsNone(missing["changed_paths"]["path"])
        self.assertTrue(missing["changed_paths"]["reason"])
        events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(event.get("name") == "diff" for event in events))
        self.assertFalse(any("fetch" in event.get("argv", ()) for event in events))


if __name__ == "__main__":
    unittest.main()
