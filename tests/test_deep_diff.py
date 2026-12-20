import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from git_fixture_env import git_fixture_env


SCRIPT = (Path(__file__).resolve().parents[1]
          / ".qwen/skills/upgrade-analysis-deep/scripts/read_diff.py")


class DeepDiffTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.test")
        self.git("config", "commit.gpgsign", "false")
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.manifest = self.run_dir / "manifest.json"
        self.patch = self.run_dir / "evidence" / "check.diff"

    def git(self, *args, data=None, repo=None):
        completed = subprocess.run(
            ["git", "-C", str(repo or self.repo), *args],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
            env=git_fixture_env(),
        )
        return completed.stdout

    def files(self, changes):
        for name, content in changes.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD").decode().strip()

    def pin(self, base, tip, *, git_dir=None, network="offline"):
        self.manifest.write_text(json.dumps({
            "schema_version": 1, "git_dir": str(git_dir or self.repo / ".git"),
            "run_dir": str(self.run_dir), "base_sha": base, "tip_sha": tip,
            "settings": {"network": network},
        }))

    def read(self, *paths, kind="net", options=(), expected_code=0, env=None):
        output = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--manifest", str(self.manifest),
             "--kind", kind, "--out", str(self.patch),
             *[f"--path={path}" for path in paths], *options],
            capture_output=True, env=env, timeout=5,
        )
        self.assertEqual(output.returncode, expected_code, output.stderr.decode())
        if expected_code == 2:
            self.assertEqual(output.stdout, b"")
            return None, b""
        self.assertEqual(len(output.stdout.splitlines()), 1)
        result = json.loads(output.stdout)
        self.assertEqual(result["paths"], list(paths))
        patch = b""
        if result["patch_path"] is not None:
            self.assertEqual(Path(result["patch_path"]), self.patch)
            patch = self.patch.read_bytes()
        self.assertEqual(result["patch_bytes"], len(patch))
        return result, patch

    def test_merge_and_revert_pin_net_and_parent_commits(self):
        path = "include/api.hpp"
        self.files({path: b"int stable();\n"})
        base = self.commit("public API")
        self.git("switch", "-qc", "feature")
        self.files({path: b"int stable();\nint experimental();\n"})
        feature = self.commit("cleanup")
        self.git("switch", "-q", "main")
        self.git("merge", "--no-ff", "-qm", "merge feature", "feature")
        merge = self.git("rev-parse", "HEAD").decode().strip()
        self.git("revert", "--no-edit", "-m", "1", merge)
        tip = self.git("rev-parse", "HEAD").decode().strip()
        self.pin(base, tip)

        result, patch = self.read(path, kind="commit", options=("--sha", merge))
        self.assertEqual(result["left_sha"], base)
        self.assertEqual(result["right_sha"], merge)
        self.assertEqual(result["status"], "ok")
        self.assertIn(b"+int experimental();", patch)

        second_parent, _ = self.read(path, kind="commit", options=("--sha", merge, "--parent", "2"))
        self.assertEqual(second_parent["left_sha"], feature)
        self.assertEqual(second_parent["status"], "empty")

        self.files({path: b"int stable();\nint future();\n"})
        self.commit("advance main")
        result, _ = self.read(path)
        self.assertEqual(result["right_sha"], tip)
        self.assertEqual(result["status"], "empty")
        self.assertIsNone(result["patch_path"])

        result, patch = self.read(path, kind="commit", options=("--sha", base))
        self.assertIsNone(result["left_sha"])
        self.assertIn(b"+int stable();", patch)

    def test_literal_names_and_directory_prefix(self):
        names = ("space name", "[a]*.txt", ":(glob)**", "-a", "tab\tand\nnewline")
        other = {"a-other.txt": b"old\n", "prefix": b"old\n"}
        self.files({name: b"old\n" for name in names} | other)
        base = self.commit("base")
        (self.repo / "prefix").unlink()
        self.files({name: b"new\n" for name in names} | {
            "a-other.txt": b"new\n", "prefix/child": b"new\n", "prefix/other": b"new\n",
        })
        tip = self.commit("tip")
        self.pin(base, tip)
        result, patch = self.read(*names, "prefix", "prefix/child")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(patch.count(b"diff --git "), 7)
        self.assertNotIn(b"a-other.txt", patch)
        self.assertNotIn(b"prefix/other", patch)
        result, _ = self.read("prefix/other/no-file")
        self.assertEqual(result["status"], "empty")

    def test_pinned_attributes_stay_stable_when_head_moves(self):
        path = "file.txt"
        self.files({path: b"old\n"})
        base = self.commit("base")
        self.files({path: b"new\n"})
        tip = self.commit("tip")
        self.pin(base, tip)
        requests = [("net", ()), ("commit", ("--sha", tip))]
        expected = [self.read(path, kind=kind, options=options)
                    for kind, options in requests]
        self.files({".gitattributes": b"file.txt -diff\n"})
        later = self.commit("treat file as binary")
        for (kind, options), before in zip(requests, expected):
            with self.subTest(kind=kind):
                self.assertEqual(before[0]["status"], "ok")
                self.assertIn(b"+new", before[1])
                self.assertEqual(self.read(path, kind=kind, options=options), before)
        self.pin(base, later)
        result, _ = self.read(path)
        self.assertEqual(result["status"], "binary_only")

    def test_commit_diff_preserves_sha_of_missing_parent(self):
        self.files({"file": b"old\n"})
        base = self.commit("base")
        self.files({"file": b"new\n"})
        tip = self.commit("tip")
        self.pin(base, tip)
        (self.repo / ".git" / "objects" / base[:2] / base[2:]).unlink()
        result, _ = self.read("file", kind="commit", options=("--sha", tip), expected_code=1)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], "missing_object")
        self.assertEqual(result["left_sha"], base)
        self.assertEqual(result["right_sha"], tip)

    def test_byte_limit_and_binary_statuses(self):
        self.files({"text": b"old\n", "binary": b"\0old"})
        base = self.commit("base")
        self.files({"text": b"new new new new\n" * 10000, "binary": b"\0new"})
        tip = self.commit("tip")
        self.pin(base, tip)
        result, full = self.read("text", options=("--max-bytes", "300000"))
        self.assertEqual(result["status"], "ok")
        for limit in (31, len(full)):
            with self.subTest(limit=limit):
                result, patch = self.read("text", options=("--max-bytes", str(limit)))
                self.assertEqual(patch, full[:limit])
                self.assertEqual(result["status"], "truncated" if limit < len(full) else "ok")
        result, patch = self.read("binary")
        self.assertEqual(result["status"], "binary_only")
        self.assertTrue(result["contains_binary"])
        self.assertIn(b"Binary files", patch)
        result, _ = self.read("binary", "text", options=("--max-bytes", "300000"))
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["contains_binary"])

    def test_partial_clone_checks_only_selected_blobs_with_fetch_disabled(self):
        self.files({"selected": b"old selected\n", "other": b"old other\n"})
        base = self.commit("base")
        self.files({"selected": b"new selected\n", "other": b"new other\n"})
        tip = self.commit("tip")
        self.git("config", "uploadpack.allowFilter", "true")
        clone = self.root / "partial"
        self.git("clone", "-q", "--no-local", "--bare", "--filter=blob:none", str(self.repo), str(clone))
        marker = self.root / "fetch-attempt"
        self.git("config", "remote.origin.uploadpack", f"touch {marker}", repo=clone)
        self.pin(base, tip, git_dir=clone, network="online")

        result, _ = self.read("selected", expected_code=1)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], "missing_object")
        self.assertFalse(marker.exists())
        self.assertFalse(self.patch.exists())

        for sha in (base, tip):
            blob = self.git("show", f"{sha}:selected")
            self.git("hash-object", "-w", "--stdin", data=blob, repo=clone)
        result, patch = self.read("selected")
        self.assertEqual(result["status"], "ok")
        self.assertIn(b"+new selected", patch)
        result, _ = self.read("other", expected_code=1)
        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(marker.exists())

    def test_external_diff_and_textconv_disabled(self):
        marker = self.root / "external"
        driver = self.root / "driver"
        driver.write_text(f'#!/bin/sh\ntouch "{marker}"\n')
        driver.chmod(0o755)
        (self.repo / ".git/info/attributes").write_text("text diff=fixture\n")
        self.git("config", "diff.fixture.command", str(driver))
        self.git("config", "diff.fixture.textconv", str(driver))
        self.git("config", "diff.external", str(driver))
        self.files({"text": b"old\n"})
        base = self.commit("base")
        self.files({"text": b"new\n"})
        tip = self.commit("tip")
        self.pin(base, tip)
        result, patch = self.read("text")
        self.assertEqual(result["status"], "ok")
        self.assertIn(b"+new", patch)
        self.assertFalse(marker.exists())

    def test_timeout_and_no_lazy_fetch_option_are_enforced(self):
        base = "a" * 40
        self.pin(base, base)
        binary_dir = self.root / "bin"
        binary_dir.mkdir()
        fake_git = binary_dir / "git"
        fake_git.write_text("#!/bin/sh\nsleep 10\n")
        fake_git.chmod(0o755)
        env = dict(os.environ, PATH=f"{binary_dir}:{os.environ['PATH']}")
        result, _ = self.read("file", options=("--timeout", "0.1"), expected_code=1, env=env)
        self.assertEqual(result["status"], "timeout")
        self.assertFalse(self.patch.exists())

        fake_git.write_text("#!/bin/sh\necho 'unknown option: --no-lazy-fetch' >&2\nexit 129\n")
        result, _ = self.read("file", expected_code=1, env=env)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], "no_lazy_fetch_unsupported")

    def test_patch_limit_stops_git_before_eof(self):
        base = "a" * 40
        tip = "b" * 40
        self.pin(base, tip)
        binary_dir = self.root / "bin"
        binary_dir.mkdir()
        fake_git = binary_dir / "git"
        fake_git.write_text(
            "#!/bin/sh\n"
            "case \" $* \" in\n"
            f"  *' --raw '*) printf ':160000 160000 {base} {tip} M\\000file\\000' ;;\n"
            "  *' --numstat '*) printf '1\\t1\\tfile\\000' ;;\n"
            "  *' -p '*) printf '0123456789'; sleep 10 ;;\n"
            "  *) while read -r oid; do printf 'commit\\n'; done ;;\n"
            "esac\n"
        )
        fake_git.chmod(0o755)
        env = dict(os.environ, PATH=f"{binary_dir}:{os.environ['PATH']}")
        result, patch = self.read("file", options=("--timeout", "2", "--max-bytes", "3"), env=env)
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["reason"], "byte_limit")
        self.assertEqual(patch, b"012")

    def test_missing_tree_and_invalid_repository_have_distinct_statuses(self):
        self.files({"file": b"old\n"})
        base = self.commit("base")
        self.files({"file": b"new\n"})
        tip = self.commit("tip")
        self.pin(base, tip)
        tree = self.git("rev-parse", "HEAD^{tree}").decode().strip()
        (self.repo / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
        result, _ = self.read("file", expected_code=1)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], "missing_object")
        self.pin(base, tip, git_dir=self.root / "missing")
        result, _ = self.read("file", expected_code=1)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["reason"], "git_error")

    def test_bad_diff_arguments_cannot_write_evidence(self):
        self.files({"file": b"data\n"})
        tip = self.commit("tip")
        self.pin(tip, tip)
        for path, kind, options in (
            ("../file", "net", ()),
            ("file", "commit", ("--sha", "HEAD")),
            ("file", "net", ("--parent", "1")),
            ("file", "net", ("--max-bytes", "0")),
        ):
            with self.subTest(path=path, kind=kind, options=options):
                self.read(path, kind=kind, options=options, expected_code=2)
                self.assertFalse(self.patch.exists())


if __name__ == "__main__":
    unittest.main()
