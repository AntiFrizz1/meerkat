"""Offline regression tests for the main agent's queue CLI."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = (Path(__file__).resolve().parents[1] /
          ".qwen/skills/upgrade-analysis-deep/scripts/queue_state.py")


class QueueCLITest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.run_dir = Path(temporary.name)
        self.manifest_path = self.run_dir / "manifest.json"
        self.base = "a" * 40
        self.tip = "b" * 40
        self.write_manifest(8)

    def write_manifest(self, chunk_count):
        chunks = [
            {"id": number, "shas": [f"{number:040x}"],
             "input_path": str(self.run_dir / f"chunk-{number:02d}.md"),
             "report_path": str(self.run_dir / f"report-{number:02d}.md")}
            for number in range(1, chunk_count + 1)
        ]
        self.manifest_path.write_text(json.dumps({
            "schema_version": 1,
            "repo": "owner/name",
            "git_dir": str(self.run_dir / "cache.git"),
            "run_dir": str(self.run_dir),
            "base_sha": self.base,
            "tip_sha": self.tip,
            "base_is_ancestor": True,
            "status": "ready" if chunks else "empty_commit_range",
            "commit_count": chunk_count,
            "changelog_path": str(self.run_dir / "changelog.md"),
            "graph_path": str(self.run_dir / "graph.json"),
            "changed_paths": {"status": "ok", "path": str(self.run_dir / "paths.json"),
                              "reason": None},
            "settings": {"max_agents": 5, "chunk_size": 20, "max_checks": 15,
                         "max_diff_bytes": 262144, "max_diff_bytes_per_call": 32768,
                         "network": "offline"},
            "chunks": chunks,
        }), encoding="utf-8")

    def cli(self, command, *args):
        process = subprocess.run(
            [sys.executable, str(SCRIPT), "--manifest", str(self.manifest_path),
             command, *map(str, args)],
            cwd=self.run_dir, capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        return json.loads(process.stdout)

    def start(self, dispatch=None):
        dispatch = self.cli("reserve")["dispatch"] if dispatch is None else dispatch
        self.assertIsNotNone(dispatch)
        result = self.cli("started", *self.identity(dispatch), "--handle", "worker")
        self.assertTrue(result["applied"])
        return dispatch

    def identity(self, dispatch):
        return dispatch["id"], dispatch["attempt"], dispatch["task_id"]

    def report(self, dispatch, body="Существенных находок нет.", **extra_metadata):
        metadata = {
            "chunk_id": dispatch["id"],
            "base_sha": self.base,
            "tip_sha": self.tip,
            "shas": dispatch["shas"],
        }
        metadata.update(extra_metadata)
        Path(dispatch["report_path"]).write_text(
            f"<!-- {json.dumps(metadata)} -->\n\n{body}\n", encoding="utf-8")

    def complete(self, dispatch, outcome="success"):
        if outcome == "success":
            self.report(dispatch)
        return self.cli("complete", *self.identity(dispatch), "--outcome", outcome)

    def test_async_refills_out_of_order_and_ignores_duplicate(self):
        self.cli("init", "--mode", "async")
        first = [self.start() for _ in range(5)]
        self.assertEqual([task["id"] for task in first], [1, 2, 3, 4, 5])
        self.assertIsNone(self.cli("reserve")["dispatch"])
        extras = []
        for index in (3, 1, 2):
            completed = first[index]
            self.assertTrue(self.complete(completed)["applied"])
            extras.append(self.start())
            self.assertFalse(self.complete(completed)["applied"])
            self.assertIsNone(self.cli("reserve")["dispatch"])
        self.assertEqual([task["id"] for task in extras], [6, 7, 8])
        for task in [first[4], *extras, first[0]]:
            self.assertTrue(self.complete(task)["applied"])
        state = self.cli("status")["state"]
        self.assertEqual(state["peak_active"], 5)
        self.assertEqual([item["id"] for item in state["chunks"]
                          if item["status"] == "accepted"], list(range(1, 9)))
        self.assertTrue(state["done"])

    def test_limits_from_tools_and_two_idle_rejections(self):
        self.cli("init", "--mode", "async")
        active = [self.start() for _ in range(3)]
        rejected = self.cli("reserve")["dispatch"]
        result = self.cli("reject", *self.identity(rejected), "--reason", "no slots")
        self.assertEqual(result["state"]["limit"], 3)
        self.assertEqual(result["state"]["max_agents"], 5)
        self.assertIsNone(self.cli("reserve")["dispatch"])
        self.complete(active.pop(1))
        replacement = self.start()
        self.assertEqual(replacement["id"], rejected["id"])
        self.assertEqual(replacement["attempt"], 1)
        self.assertNotEqual(replacement["task_id"], rejected["task_id"])
        for task in [*active, replacement]:
            self.complete(task)
        for expected_done in (False, True):
            pending = self.cli("reserve")["dispatch"]
            result = self.cli("reject", *self.identity(pending), "--reason", "no slots")
            self.assertEqual(result["state"]["done"], expected_done)
        self.assertEqual(result["state"]["peak_active"], 3)
        self.assertEqual([item["status"] for item in result["state"]["chunks"]],
                         ["accepted"] * 4 + ["blocked"] * 4)

    def test_recoverable_failure_stale_event_and_corrupt_report(self):
        self.cli("init", "--mode", "sequential")
        first = self.start()
        self.assertIsNone(self.cli("reserve")["dispatch"])
        self.assertTrue(self.complete(first, "recoverable")["applied"])
        retry = self.start()
        self.assertEqual(retry["attempt"], 2)
        self.assertNotEqual(first["task_id"], retry["task_id"])
        self.assertNotEqual(first["report_path"], retry["report_path"])
        self.assertFalse(self.complete(first)["applied"])
        self.assertIsNone(self.cli("reserve")["dispatch"])

        self.report(retry, body=f"### Находка\nSHA: {self.base}")
        failed = self.cli("complete", *self.identity(retry), "--outcome", "success")
        self.assertEqual(failed["state"]["chunks"][0]["status"], "failed")
        self.assertEqual(failed["state"]["chunks"][0]["reason"], "report_sha_outside_chunk")
        self.assertEqual(self.start()["id"], 2)

    def test_invalid_metadata_allows_retry_and_context_sha_is_valid(self):
        self.cli("init", "--mode", "sequential")
        first = self.start()
        self.report(first, chunk_id=99)
        result = self.cli("complete", *self.identity(first), "--outcome", "success")
        self.assertEqual(result["state"]["chunks"][0]["reason"], "report_header_mismatch")
        retry = self.start()
        self.report(retry, body=f"### Находка\nSHA: {retry['shas'][0]}\n"
                                f"В сообщении упоминается предыдущий SHA {self.base}.")
        result = self.cli("complete", *self.identity(retry), "--outcome", "success")
        self.assertEqual(result["state"]["chunks"][0]["status"], "accepted")
        previous = result["state"]["chunks"][0]["previous_attempts"]
        self.assertEqual([(item["task_id"], item["reason"]) for item in previous],
                         [(first["task_id"], "report_header_mismatch")])

    def test_wave_waits_for_entire_group(self):
        self.cli("init", "--mode", "wave", "--available-slots", 3)
        group = [self.start() for _ in range(3)]
        self.assertIsNone(self.cli("reserve")["dispatch"])
        for task in group[1:]:
            self.complete(task)
            self.assertIsNone(self.cli("reserve")["dispatch"])
        self.complete(group[0])
        self.assertEqual(self.start()["id"], 4)

    def test_rejected_wave_retries_at_confirmed_capacity(self):
        self.cli("init", "--mode", "wave")
        first = [self.cli("reserve")["dispatch"] for _ in range(5)]
        old_ids = [task["task_id"] for task in first]
        arguments = [*old_ids, "--reason", "capacity is three", "--available-slots", 3]
        self.assertFalse(self.cli("reject-wave", *arguments[1:])["applied"])
        rejected = self.cli("reject-wave", *arguments)
        self.assertTrue(rejected["applied"])
        self.assertEqual(rejected["state"]["limit"], 3)
        self.assertEqual(rejected["state"]["idle_slot_rejections"], 1)
        current = [self.start() for _ in range(3)]
        self.assertEqual([task["id"] for task in current], [1, 2, 3])
        self.assertTrue(all(task["task_id"] not in old_ids for task in current))
        stale = self.cli("reject-wave", *arguments)
        self.assertFalse(stale["applied"])
        self.assertEqual(stale["state"]["active_count"], 3)
        self.assertIsNone(self.cli("reserve")["dispatch"])

    def test_rejected_wave_blocks_after_bounded_retry(self):
        self.cli("init", "--mode", "wave")
        first = [self.cli("reserve")["dispatch"] for _ in range(5)]
        rejected = self.cli("reject-wave", *(task["task_id"] for task in first),
                            "--reason", "capacity unknown")
        self.assertEqual(rejected["state"]["limit"], 1)
        self.assertFalse(rejected["state"]["done"])
        retry = self.cli("reserve")["dispatch"]
        blocked = self.cli("reject-wave", retry["task_id"], "--reason", "no slots")
        self.assertTrue(blocked["state"]["done"])
        self.assertEqual(blocked["state"]["peak_active"], 0)
        self.assertTrue(all(task["status"] == "blocked" for task in blocked["state"]["chunks"]))

    def test_each_report_section_requires_evidence_and_description(self):
        self.cli("init", "--mode", "sequential")
        invalid_reports = (
            ("SHA: {sha}", "report_sections_missing"),
            ("### Find\nSHA: {sha}\nEvidence.\n### Candidate\nNo source.",
             "report_evidence_missing"),
            ("### Empty\nSHA: {sha}", "report_description_missing"),
        )
        for body, reason in invalid_reports:
            with self.subTest(reason=reason):
                task = self.start()
                self.report(task, body=body.format(sha=task["shas"][0]))
                result = self.cli("complete", *self.identity(task), "--outcome", "success")
                self.assertEqual(result["state"]["chunks"][task["id"] - 1]["reason"], reason)
                retry = self.start()
                self.assertEqual(retry["id"], task["id"])
                self.assertEqual(retry["attempt"], 2)
                sha = retry["shas"][0]
                self.report(retry, body=f"### Find\nSHA: {sha}\nEvidence.\n"
                                        f"### Candidate\nSHA: {sha}\nImpact.")
                accepted = self.cli("complete", *self.identity(retry), "--outcome", "success")
                self.assertEqual(accepted["state"]["chunks"][task["id"] - 1]["status"], "accepted")

    def test_fenced_quote_does_not_define_report_sections_or_evidence(self):
        self.cli("init", "--mode", "sequential")
        task = self.start()
        sha = task["shas"][0]
        self.report(task, body=f"### No evidence yet\n```text\nSHA: {sha}\n"
                               "quoted evidence\n```")
        result = self.cli("complete", *self.identity(task), "--outcome", "success")
        self.assertEqual(result["state"]["chunks"][0]["reason"], "report_evidence_missing")
        retry = self.start()
        self.report(retry, body=f"### Finding\nSHA: {sha}\n"
                                f"````text\n### Quoted heading\n```\nSHA: {self.base}\n````\n"
                                f"### Candidate\nSHA: {sha}\n~~~md\n### Quoted\nSHA: text\n~~~")
        result = self.cli("complete", *self.identity(retry), "--outcome", "success")
        self.assertEqual(result["state"]["chunks"][0]["status"], "accepted")

    def test_launch_failure_retries_a_reservation_then_releases_the_slot(self):
        self.cli("init", "--mode", "sequential")
        first = self.cli("reserve")["dispatch"]
        result = self.cli("fail-launch", *self.identity(first), "--outcome", "recoverable",
                          "--reason", "temporary error")
        self.assertEqual(result["state"]["active_count"], 0)
        retry = self.cli("reserve")["dispatch"]
        self.assertEqual(retry["attempt"], 2)
        result = self.cli("fail-launch", *self.identity(retry), "--outcome", "recoverable")
        self.assertEqual(result["state"]["chunks"][0]["status"], "failed")
        self.assertEqual(self.cli("reserve")["dispatch"]["id"], 2)

    def test_init_rejects_missing_invalid_and_duplicate_commit_shas(self):
        manifest = json.loads(self.manifest_path.read_text())
        original = manifest["chunks"][0]["shas"]
        for shas in (None, [], ["bad"], original * 2, manifest["chunks"][1]["shas"]):
            with self.subTest(shas=shas):
                manifest["chunks"][0]["shas"] = shas
                self.manifest_path.write_text(json.dumps(manifest))
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), "--manifest", str(self.manifest_path),
                     "init", "--mode", "async"], capture_output=True, text=True, timeout=5,
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn("SHA", result.stderr)
                self.assertFalse((self.run_dir / "queue-state.json").exists())

    def test_concurrent_reservations_cannot_exceed_limit(self):
        self.cli("init", "--mode", "async", "--available-slots", 3)
        with ThreadPoolExecutor(max_workers=8) as executor:
            reservations = list(executor.map(lambda _: self.cli("reserve"), range(8)))
        ids = sorted(row["dispatch"]["id"] for row in reservations if row["dispatch"])
        self.assertEqual(ids, [1, 2, 3])
        self.assertEqual(self.cli("status")["state"]["active_count"], 3)

    def test_missing_delegation_marks_all_chunks_blocked(self):
        result = self.cli("init", "--mode", "unavailable")
        self.assertTrue(result["state"]["done"])
        self.assertTrue(all(chunk["reason"] == "delegation_unavailable"
                            for chunk in result["state"]["chunks"]))
        self.assertIsNone(self.cli("reserve")["dispatch"])

    def test_empty_manifest_is_done(self):
        self.write_manifest(0)
        state = self.cli("init", "--mode", "async")["state"]
        self.assertTrue(state["done"])
        self.assertEqual(state["chunks"], [])
        self.assertIsNone(self.cli("reserve")["dispatch"])


if __name__ == "__main__":
    unittest.main()
