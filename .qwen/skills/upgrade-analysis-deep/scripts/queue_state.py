#!/usr/bin/env python3
"""Persist the main agent's dispatch queue independently of its agent tools."""

import argparse
import fcntl
import json
from pathlib import Path
import re
import sys
import tempfile
from uuid import uuid4


ACTIVE = {"reserved", "running"}
TERMINAL = {"accepted", "failed", "blocked"}
MODES = ("async", "wave", "sequential", "unavailable")
FULL_SHA = re.compile(r"\b(?:[0-9a-f]{64}|[0-9a-f]{40})\b", re.IGNORECASE)
REPORT_HEADING = re.compile(r"^###(?:[ \t]|$)")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
EVIDENCE_PREFIX = "SHA: "
NO_FINDINGS = "Существенных находок нет."


def active_count(state):
    return sum(chunk["status"] in ACTIVE for chunk in state["chunks"])


def initialize(manifest_path, mode, slots):
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["schema_version"] != 1:
        raise ValueError("unsupported manifest version")
    run_dir = Path(manifest["run_dir"])
    if run_dir != manifest_path.parent:
        raise ValueError("manifest must be in its declared run directory")
    requested = manifest["settings"]["max_agents"]
    if type(requested) is not int or requested <= 0:
        raise ValueError("manifest max_agents must be positive")
    limit = min(requested, slots) if slots is not None else requested
    if mode == "sequential":
        limit = 1
    elif mode == "unavailable":
        limit = 0

    chunks = []
    ids = set()
    reports = set()
    commit_shas = set()
    for entry in sorted(manifest["chunks"], key=lambda chunk: chunk["id"]):
        chunk_id = entry["id"]
        if type(chunk_id) is not int or chunk_id <= 0 or chunk_id in ids:
            raise ValueError("manifest chunk IDs must be unique positive integers")
        ids.add(chunk_id)
        shas = entry.get("shas")
        if (not isinstance(shas, list) or not shas
                or any(not isinstance(sha, str) or not FULL_SHA.fullmatch(sha) for sha in shas)):
            raise ValueError(f"invalid commit SHAs for chunk {chunk_id}")
        normalized = {sha.lower() for sha in shas}
        if len(normalized) != len(shas) or normalized & commit_shas:
            raise ValueError(f"duplicate commit SHA in chunk {chunk_id}")
        commit_shas.update(normalized)
        input_path = Path(entry["input_path"])
        if not input_path.is_absolute() or run_dir not in input_path.resolve().parents:
            raise ValueError(f"input path outside run directory: {input_path}")
        report = Path(entry["report_path"])
        retry = report.with_name(f"{report.stem}.attempt-2{report.suffix}")
        for path in (report, retry):
            if (not path.is_absolute() or run_dir not in path.resolve().parents
                    or path.resolve() in reports):
                raise ValueError(f"invalid or duplicate report path: {path}")
            reports.add(path.resolve())

        chunks.append({
            **entry,
            "report_paths": [str(report), str(retry)],
            "report_path": str(report),
            "attempt": 1,
            "task_id": None,
            "handle": None,
            "status": "blocked" if mode == "unavailable" else "pending",
            "reason": "delegation_unavailable" if mode == "unavailable" else None,
            "previous_attempts": [],
        })
    return {
        "manifest_path": str(manifest_path),
        "run_dir": str(run_dir),
        "repo": manifest["repo"],
        "base_sha": manifest["base_sha"],
        "tip_sha": manifest["tip_sha"],
        "mode": mode,
        "max_agents": requested,
        "limit": limit,
        "peak_active": 0,
        "wave_closed": False,
        "idle_slot_rejections": 0,
        "chunks": chunks,
    }


def reserve(state):
    active = active_count(state)
    if active >= state["limit"] or (active and state["wave_closed"]):
        return None
    chunk = next((chunk for chunk in state["chunks"] if chunk["status"] == "pending"), None)
    if chunk is None:
        return None
    state["wave_closed"] = False
    chunk.update(status="reserved", task_id=uuid4().hex, handle=None, reason=None)
    return chunk


def report_sections(body):
    preamble = []
    sections = [preamble]
    fence = ""
    for line in body.splitlines():
        marker = FENCE.match(line)
        if marker:
            ticks, info = marker.groups()
            if fence and ticks.startswith(fence) and not info.strip():
                fence = ""
                continue
            if not fence and (ticks[0] == "~" or "`" not in info):
                fence = ticks
                continue
        if not fence and REPORT_HEADING.match(line):
            sections.append([])
        if line.strip():
            sections[-1].append((line, not fence))
    return sections


def report_problem(state, chunk):
    path = Path(chunk["report_path"])
    if path.is_symlink() or Path(state["run_dir"]) not in path.resolve().parents:
        return "report_path_outside_run"
    if not path.is_file():
        return "report_missing"
    try:
        with path.open(encoding="utf-8") as report:
            header = report.readline().rstrip("\r\n")
            body = report.read()
        if not header.startswith("<!-- ") or not header.endswith(" -->"):
            return "report_header_invalid"
        metadata = json.loads(header[5:-4])
    except (OSError, ValueError):
        return "report_unreadable"
    expected = {
        "chunk_id": chunk["id"],
        "base_sha": state["base_sha"],
        "tip_sha": state["tip_sha"],
        "shas": chunk["shas"],
    }
    if metadata != expected:
        return "report_header_mismatch"
    if body.strip() == NO_FINDINGS:
        return None
    preamble, *sections = report_sections(body)
    if preamble or not sections:
        return "report_sections_missing"
    allowed = {sha.lower() for sha in chunk["shas"]}
    for section in sections:
        (heading, _), *lines = section
        if not heading.startswith("### ") or not heading[4:].strip():
            return "report_heading_invalid"
        if not lines or not lines[0][1] or not lines[0][0].startswith(EVIDENCE_PREFIX):
            return "report_evidence_missing"
        (reference, _), *description = lines
        for sha in reference[len(EVIDENCE_PREFIX):].split(","):
            sha = sha.strip().lower()
            if not FULL_SHA.fullmatch(sha):
                return "report_sha_invalid"
            if sha not in allowed:
                return "report_sha_outside_chunk"
        if not description:
            return "report_description_missing"
        if any(outside and line.startswith(EVIDENCE_PREFIX) for line, outside in description):
            return "report_evidence_misplaced"
    return None


def complete(state, chunk, outcome, reason):
    if state["mode"] == "wave":
        state["wave_closed"] = True
    if outcome == "success":
        reason = report_problem(state, chunk)
        if reason is None:
            chunk.update(status="accepted", reason=None)
            return
        outcome = "recoverable"
    if outcome == "recoverable" and chunk["attempt"] == 1:
        chunk["previous_attempts"].append({
            "attempt": chunk["attempt"],
            "task_id": chunk["task_id"],
            "handle": chunk["handle"],
            "report_path": chunk["report_path"],
            "reason": reason or outcome,
        })
        chunk.update(status="pending", attempt=2, task_id=None, handle=None,
                     report_path=chunk["report_paths"][1], reason=reason or outcome)
    else:
        chunk.update(status="failed", reason=reason or outcome)


def reject_slots(state, chunks, reason, available_slots=None):
    for chunk in chunks:
        chunk.update(status="pending", task_id=None, handle=None, reason=reason)
    running = sum(chunk["status"] == "running" for chunk in state["chunks"])
    if running:
        state["limit"] = running
    if active_count(state):
        return
    if available_slots is not None:
        state["limit"] = min(state["max_agents"], available_slots)
    state["idle_slot_rejections"] += 1
    if state["idle_slot_rejections"] >= 2:
        for item in state["chunks"]:
            if item["status"] == "pending":
                item.update(status="blocked", reason=reason)


def transition(state, args):
    if args.command == "status":
        return {}
    if args.command == "reserve":
        return {"dispatch": reserve(state)}
    if args.command == "reject-wave":
        if state["mode"] != "wave":
            raise ValueError("reject-wave requires wave mode")
        # A group launch rejected as a whole has no confirmed running tasks.
        reserved = [chunk for chunk in state["chunks"] if chunk["status"] == "reserved"]
        if (len(reserved) != active_count(state) or len(reserved) != len(args.task_ids)
                or {chunk["task_id"] for chunk in reserved} != set(args.task_ids)):
            return {"applied": False}
        reject_slots(state, reserved, args.reason, args.available_slots or 1)
        return {"applied": True}

    chunk = next((chunk for chunk in state["chunks"] if chunk["id"] == args.chunk_id), None)
    if chunk is None:
        raise ValueError(f"unknown chunk ID: {args.chunk_id}")
    if (chunk["attempt"], chunk["task_id"]) != (args.attempt, args.task_id):
        return {"applied": False}
    if args.command == "started" and chunk["status"] == "reserved":
        chunk.update(status="running", handle=args.handle)
        state["idle_slot_rejections"] = 0
        running = sum(item["status"] == "running" for item in state["chunks"])
        state["peak_active"] = max(state["peak_active"], running)
    elif args.command == "complete" and chunk["status"] == "running":
        complete(state, chunk, args.outcome, args.reason)
    elif args.command == "reject" and chunk["status"] == "reserved":
        reject_slots(state, [chunk], args.reason)
    elif args.command == "fail-launch" and chunk["status"] == "reserved":
        complete(state, chunk, args.outcome, args.reason)
    else:
        return {"applied": False}
    return {"applied": True}


def save(path, state):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".queue-state-", delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            json.dump(state, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
            temporary.close()
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--mode", choices=MODES, required=True)
    init.add_argument("--available-slots", type=positive_int)
    commands.add_parser("status")
    commands.add_parser("reserve")
    reject_wave = commands.add_parser("reject-wave")
    reject_wave.add_argument("task_ids", nargs="+")
    reject_wave.add_argument("--reason", required=True)
    reject_wave.add_argument("--available-slots", type=positive_int)
    for command in ("started", "complete", "reject", "fail-launch"):
        subparser = commands.add_parser(command)
        subparser.add_argument("chunk_id", type=positive_int)
        subparser.add_argument("attempt", type=positive_int)
        subparser.add_argument("task_id")
        if command == "started":
            subparser.add_argument("--handle", required=True)
        elif command in {"complete", "fail-launch"}:
            outcomes = ("recoverable", "failed")
            if command == "complete":
                outcomes += ("success",)
            subparser.add_argument("--outcome", choices=outcomes, required=True)
            subparser.add_argument("--reason")
        else:
            subparser.add_argument("--reason", required=True)
    args = parser.parse_args()
    manifest = args.manifest.resolve()
    state_path = manifest.parent / "queue-state.json"
    try:
        with (manifest.parent / ".queue-state.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if args.command == "init" and not state_path.exists():
                state = initialize(manifest, args.mode, args.available_slots)
                save(state_path, state)
                result = {}
            else:
                state = json.loads(state_path.read_text(encoding="utf-8"))
                if state["manifest_path"] != str(manifest):
                    raise ValueError("queue belongs to another manifest")
                if args.command == "init":
                    raise ValueError("queue already initialized; use status to resume")
                result = transition(state, args)
                if result.get("dispatch") or result.get("applied"):
                    save(state_path, state)
        result["state"] = {
            **state,
            "active_count": active_count(state),
            "done": all(chunk["status"] in TERMINAL for chunk in state["chunks"]),
        }
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"queue_state: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
