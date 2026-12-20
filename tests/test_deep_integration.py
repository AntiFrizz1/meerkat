"""Offline checks that the deep analysis CLIs consume each other's artifacts."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from git_fixture_env import git_fixture_env


SCRIPTS = Path(__file__).resolve().parents[1] / ".qwen/skills/upgrade-analysis-deep/scripts"
PUBLIC = "include/public [api].hpp"
REVERTED = "include/experimental.hpp"
MISSING = "src/missing.cpp"


class DeepIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source repo"
        self.source.mkdir()
        self.git("init", "--quiet", "--initial-branch=main")
        self.git("config", "user.name", "Integration Fixture")
        self.git("config", "user.email", "integration@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.write_source(PUBLIC, "int stable();\n")
        self.write_source(MISSING, "int baseline = 1;\n")
        self.base = self.commit("base")

    def git(self, *args):
        process = subprocess.run(
            ["git", "-C", str(self.source), *args],
            capture_output=True, text=True, timeout=5, env=git_fixture_env(),
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        return process.stdout.rstrip("\n")

    def write_source(self, relative, content):
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def commit(self, title):
        self.git("add", "-A")
        self.git("commit", "--quiet", "--allow-empty", "-m", title)
        return self.git("rev-parse", "HEAD")

    def cli(self, script, *args, exit_code=0):
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / script), *map(str, args)],
            cwd=self.root, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, exit_code, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        return result.stdout.strip()

    @staticmethod
    def read_json(path):
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def prepare(self, name, base, tip, *, checks=15, chunk_size=20):
        run_dir = self.root / name
        manifest_path = self.cli(
            "prepare_analysis.py", "prepare", "--repo", "fixture/project",
            "--base", base, "--tip", tip, "--git-dir", self.source / ".git",
            "--run-dir", run_dir, "--max-agents", 5, "--chunk-size", chunk_size,
            "--max-checks", checks, "--max-diff-bytes", 430,
            "--max-diff-bytes-per-call", 256, "--network", "offline",
        )
        self.assertEqual(Path(manifest_path), run_dir / "manifest.json")
        return Path(manifest_path), self.read_json(manifest_path)

    def queue(self, manifest_path, command, *args):
        return json.loads(self.cli("queue_state.py", "--manifest", manifest_path, command, *args))

    def patch(self, manifest_path, name, path, limit, *, sha=None, exit_code=0):
        out = manifest_path.parent / "evidence" / f"{name}.diff"
        args = ("--kind", "commit", "--sha", sha) if sha else ("--kind", "net")
        result = json.loads(self.cli(
            "read_diff.py", "--manifest", manifest_path, *args, f"--path={path}",
            "--max-bytes", limit, "--out", out, exit_code=exit_code,
        ))
        if result["patch_path"] is None:
            self.assertFalse(out.exists())
            return result, b""
        self.assertEqual(Path(result["patch_path"]), out)
        data = out.read_bytes()
        self.assertEqual(result["patch_bytes"], len(data))
        return result, data

    def review_chunks(self, manifest_path, manifest, cleanup):
        self.queue(manifest_path, "init", "--mode", "async", "--available-slots", 5)
        active = {}

        def start(chunk_id):
            dispatch = self.queue(manifest_path, "reserve")["dispatch"]
            self.assertEqual(dispatch["id"], chunk_id)
            active[chunk_id] = dispatch
            data = self.queue(
                manifest_path, "started", chunk_id, dispatch["attempt"], dispatch["task_id"],
                "--handle", f"simulated-worker-{chunk_id}",
            )
            self.assertTrue(data["applied"])
            self.assertEqual(data["state"]["active_count"], len(active))

        def complete(chunk_id):
            dispatch = active.pop(chunk_id)
            markdown = Path(dispatch["input_path"]).read_text(encoding="utf-8")
            self.assertTrue(all(sha in markdown for sha in dispatch["shas"]))
            metadata = {
                "chunk_id": chunk_id, "base_sha": manifest["base_sha"],
                "tip_sha": manifest["tip_sha"], "shas": dispatch["shas"],
            }
            body = "Существенных находок нет."
            if cleanup in dispatch["shas"]:
                body = f"### Изменён публичный API\nSHA: {cleanup}\nПуть: {PUBLIC}"
            Path(dispatch["report_path"]).write_text(
                f"<!-- {json.dumps(metadata)} -->\n\n{body}\n", encoding="utf-8",
            )
            data = self.queue(manifest_path, "complete", chunk_id, dispatch["attempt"],
                              dispatch["task_id"], "--outcome", "success")
            self.assertTrue(data["applied"])
            self.assertEqual(data["state"]["active_count"], len(active))

        for chunk_id in range(1, 6):
            start(chunk_id)
        self.assertIsNone(self.queue(manifest_path, "reserve")["dispatch"])
        for finished, replacement in ((4, 6), (2, 7), (5, 8)):
            complete(finished)
            start(replacement)
        for finished in (3, 6, 8, 7, 1):
            complete(finished)
        state = self.queue(manifest_path, "status")["state"]
        self.assertTrue(state["done"])
        self.assertEqual(state["peak_active"], 5)
        self.assertEqual([chunk["status"] for chunk in state["chunks"]], ["accepted"] * 8)
        return state["chunks"]

    def test_pinned_history_reports_and_evidence_share_one_run(self):
        self.git("switch", "--quiet", "-c", "experiment")
        self.write_source(REVERTED, "void try_feature();\n")
        feature = self.commit("experiment")
        self.git("switch", "--quiet", "main")
        self.git("merge", "--quiet", "--no-ff", "-m", "merge experiment", "experiment")
        merge = self.git("rev-parse", "HEAD")
        self.git("revert", "--no-edit", "-m", "1", merge)
        self.write_source(PUBLIC, "int stable();\n" + "int new_public_method();\n" * 50)
        self.write_source(MISSING, "int unavailable_blob = 1;\n")
        cleanup = self.commit("cleanup")
        for index in range(156):
            tip = self.commit(f"background change {index}")

        manifest_path, manifest = self.prepare("primary run", self.base, "main", checks=2)
        self.assertEqual(manifest["tip_sha"], tip)
        self.assertEqual([len(chunk["shas"]) for chunk in manifest["chunks"]], [20] * 8)
        graph = self.read_json(manifest["graph_path"])
        self.assertEqual([sha for chunk in manifest["chunks"] for sha in chunk["shas"]],
                         [node["sha"] for node in graph])
        self.assertEqual(len({node["sha"] for node in graph}), 160)
        self.assertEqual(next(node for node in graph if node["sha"] == merge)["parents"],
                         [self.base, feature])

        # Move the branch after preparation and before either consumer runs.
        self.write_source(PUBLIC, "int after_pin();\n")
        self.write_source(REVERTED, "void try_feature();\n")
        reapplied = self.commit("restore experiment")
        chunks = self.review_chunks(manifest_path, manifest, cleanup)
        self.assertEqual(sum(f"SHA: {cleanup}" in Path(chunk["report_path"]).read_text()
                             for chunk in chunks), 1)
        paths = self.read_json(manifest["changed_paths"]["path"])
        self.assertEqual(paths, [{"status": "M", "path": PUBLIC}, {"status": "M", "path": MISSING}])

        # Simulate the main agent's check journal. Evidence bytes come from the
        # real CLI, including an empty comparison and a missing-blob failure.
        oid = self.git("rev-parse", f"{tip}:{MISSING}")
        (self.source / ".git/objects" / oid[:2] / oid[2:]).unlink()
        settings = manifest["settings"]
        remaining = settings["max_diff_bytes"]
        claims = set()
        journal = []
        casebook = [
            ("state of public APIs", REVERTED, merge, 0),
            ("state of public APIs", REVERTED, None, 0),
            ("state of missing source", MISSING, None, 1),
            ("state of public APIs", PUBLIC, None, 0),
        ]
        for claim, path, sha, exit_code in casebook:
            if claim not in claims:
                self.assertLess(len(claims), settings["max_checks"])
                claims.add(claim)
            cap = min(settings["max_diff_bytes_per_call"], remaining)
            self.assertGreater(cap, 0)
            result, data = self.patch(manifest_path, f"check-{len(journal) + 1}", path, cap,
                                      sha=sha, exit_code=exit_code)
            self.assertLessEqual(result["patch_bytes"], cap)
            remaining -= result["patch_bytes"]
            journal.append((claim, cap, result, data))

        self.assertEqual(len(claims), 2)
        self.assertEqual([row[2]["status"] for row in journal],
                         ["ok", "empty", "unavailable", "truncated"])
        self.assertIn(b"+void try_feature();", journal[0][3])
        self.assertEqual(journal[1][2]["right_sha"], tip)
        self.assertEqual(journal[2][2]["reason"], "missing_object")
        self.assertLess(journal[-1][1], settings["max_diff_bytes_per_call"])
        self.assertEqual(journal[-1][2]["patch_bytes"], journal[-1][1])
        self.assertIn(b"+int new_public_method();", journal[-1][3])
        self.assertEqual(remaining, 0)

        new_path, new_manifest = self.prepare("reapplied run", self.base, "main", chunk_size=24)
        self.assertEqual(new_manifest["tip_sha"], reapplied)
        self.assertEqual([len(chunk["shas"]) for chunk in new_manifest["chunks"]], [24] * 6 + [17])
        self.assertIn({"status": "A", "path": REVERTED}, self.read_json(new_manifest["changed_paths"]["path"]))
        result, patch = self.patch(new_path, "restored", REVERTED, 500)
        self.assertEqual(result["status"], "ok")
        self.assertIn(b"+void try_feature();", patch)

    def test_empty_commit_range_can_remove_a_file_in_the_net_diff(self):
        self.write_source(REVERTED, "void try_feature();\n")
        descendant = self.commit("add API")
        manifest_path, manifest = self.prepare("reverse run", descendant, self.base)
        self.assertEqual(manifest["status"], "empty_commit_range")
        self.assertFalse(manifest["base_is_ancestor"])
        self.assertEqual(self.read_json(manifest["graph_path"]), [])
        state = self.queue(manifest_path, "init", "--mode", "sequential")["state"]
        self.assertTrue(state["done"])
        self.assertEqual(state["chunks"], [])
        paths = self.read_json(manifest["changed_paths"]["path"])
        self.assertEqual(paths, [{"status": "D", "path": REVERTED}])
        result, patch = self.patch(manifest_path, "reverse", paths[0]["path"], 500)
        self.assertEqual(result["status"], "ok")
        self.assertIn(b"-void try_feature();", patch)

        disabled_path, disabled = self.prepare("no evidence", descendant, self.base, checks=0)
        self.assertEqual(disabled["settings"]["max_checks"], 0)
        self.assertEqual(self.read_json(disabled["changed_paths"]["path"]), paths)
        self.assertFalse((disabled_path.parent / "evidence").exists())

        tree = self.git("rev-parse", f"{descendant}^{{tree}}")
        (self.source / ".git/objects" / tree[:2] / tree[2:]).unlink()
        missing_path, missing = self.prepare("missing tree", self.base, descendant)
        self.assertEqual(missing["changed_paths"]["status"], "unavailable")
        self.assertIsNone(missing["changed_paths"]["path"])
        self.assertEqual(self.read_json(missing["graph_path"])[0]["tree"], tree)
        result, _ = self.patch(missing_path, "missing", REVERTED, 500, exit_code=1)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], "missing_object")


if __name__ == "__main__":
    unittest.main()
