---
name: upgrade-analysis
description: Launch background subagents that collect a library's changes since a given version or commit, group them by category, and write an evidence-based upgrade verdict report. Split large commit ranges into configurable chunks and analyze them with a bounded worker pool. Use when the user asks whether to upgrade a dependency, wants changes since version X / commit Y analyzed and grouped, or asks to delegate an upgrade analysis to subagents.
---

# Upgrade Analysis (delegated to subagents)

Workflow: **parent does read-only recon → launches background subagent(s) with filled ТЗ prompts → waits for completion notifications → synthesizes (parallel mode) → verifies load-bearing claims → relays the verdict.** The final understanding is never delegated: synthesis, verification and the user-facing summary stay with the parent.

Two modes:
- **Single agent** — releases-based ranges, site notes, or commit ranges of at most `chunk-size` commits. One subagent collects and analyzes end-to-end (`templates/prompt-template.md`).
- **Parallel chunk mode** — commit ranges larger than `chunk-size`. The parent collects once, splits the changelog, schedules the parts within `max-agents`, and merges the partial reports into the final verdict (section 4).

Everything the skill needs is bundled:
- `templates/prompt-template.md` — full end-to-end ТЗ for the single-agent mode;
- `templates/partial-analysis-prompt.md` — ТЗ for one chunk in parallel mode;
- `scripts/split_commits.py` — stdlib splitter: commit-changelog MD → part files of N commits + manifest.

Collection scripts come from the `site-changelog` skill / meerkat `scripts/` (release changelog, commit changelog, site scrapers). This skill is about the delegation around them.

## 1. Recon before launch (parent, read-only, cheap)

- Identify the source type:
  - GitHub releases exist → `scripts/get_release_changelog.sh <repo> <from-version>`;
  - no releases/tags (e.g. scylladb/seastar) → commits: `scripts/get_commit_changelog.py <repo> <from-rev>` (range goes to branch HEAD; `A..B` bounds both ends);
  - notes live on a project site (e.g. boost.org) → site scraper per `site-changelog`.
- Verify the starting point exists (release list / `git rev-parse --verify <rev>^{commit}` in the cached clone).
- Determine the actual latest (top of a fresh release list / branch HEAD hash+date) and the range size (number of releases/commits). These facts go into the prompt so the subagent can sanity-check its own collection.
- Check caches (release-bodies JSON, bare commit clone) — the subagent can work offline if the network fails.
- **Read the worker limit and part size from the request.** Accept positive integers `max-agents` and `chunk-size` or their natural-language equivalents. Defaults are 4 concurrent workers and 50 commits per part. For example, «Запусти upgrade-analysis, максимум 2 воркера параллельно, по 20 коммитов на пачку». A worker limit of 1 processes the same parts sequentially. Announce both settings and the effective worker ceiling if the harness limits concurrency further.
- **Choose the mode by range size.** Commit ranges above the configured `chunk-size` use the chunk queue (section 4). Ranges that fit in one part use a single agent.
- Do NOT analyze the changes yourself — that duplicates the subagents' work. Collection: in single-agent mode the subagent runs the collection script; in parallel mode the parent runs it once and splits the result (collection is not analysis).

## 2. Hermetic run scope

An unconstrained agent roams the machine, finds artifacts from other sessions (a finished report from another pin, an unrelated repo clone) and silently adopts them instead of doing the analysis — a foreign or stale verdict contaminates the result. Constrain every run with a scope block in the prompt. This is portable across harnesses (pi, codex, claude, qwen): it lives in the task text, not in harness-specific config.

- **Run dir = an isolated fresh directory OUTSIDE the project tree, and it is the agent's cwd.** The parent creates it via `mktemp -d` (e.g. `<tmp>/run-<slug>-<from-short>-<UTC YYYYMMDDTHHMM>/`) and puts every artifact of this run there — collected changelog, part files, part reports, final report. The first command in every ТЗ is `cd "$RUN_DIR"`. Because the cwd is this clean dir, the project's `output/` (with past reports) is not under the agent's feet — it cannot stumble on stale reports by listing the current folder. Recommended for every run; mandatory for parallel/long runs.
- **Allowed paths, listed explicitly and absolutely in the prompt:** the run dir (read/write, = cwd); the cache dir `{{CACHE_DIR}}` (absolute, chosen by the parent — may point at an existing/shared cache to avoid re-downloading; only that dir is in scope, not its whole project); the exact collection scripts under `scripts/` by absolute path (run only). The project tree as a whole — including `output/` with other runs' reports — is OUT of scope: no listing it, no reading its reports.
- **Scope block wording (both templates):** read and write only the listed paths; do not search the filesystem (`find`/`glob`/`ls` beyond the listed paths, no home-directory browsing); a file not listed does not exist for this task even if it looks relevant; never adopt another run's report or another repo copy as a finding — the only source of truth is the input files given in this prompt.
- **Self-audit:** if a file outside the list seems necessary, stop and report the blocker to the parent — do not read it silently.
- **Absolute paths everywhere** in the prompt; relative paths provoke "where does this resolve?" exploration.

These are prompt-level guardrails, not a sandbox — they keep honest agents deterministic and stop curious ones from contaminating findings; a hard filesystem boundary is a harness/OS concern outside this skill. Portability: the collection scripts must exist in the project; in a foreign project the parent copies them in first (as `site-changelog` bundles its own).

## 3. Launch

- Agent tool: `subagent_type: general-purpose`, `run_in_background: true`, short description (3–5 words). Regular subagents inherit the session model; there is no model override.
- Prompt: fill `templates/prompt-template.md` (single agent) or `templates/partial-analysis-prompt.md` (one chunk). Russian base — adapt to the user's language. A fresh subagent sees none of the conversation, so the prompt must be self-contained: goal and the user's current version/commit, absolute run dir and working directory, exact collection command or chunk-file path, cache facts, analysis scope, grouping categories, mandatory criteria, evidence rules, the section-2 scope block (allowed paths, no filesystem search, self-audit), report path, response format.
- Launch only as many part tasks as there are free slots. If the harness supports multiple Agent calls in one message, batch the launches for those slots. Give concurrent agents disjoint write scopes. Each writes only its own part report.
- Show the filled ТЗ to the user before launching when they asked to agree on it first; otherwise a one-paragraph summary of what was launched is enough.

## 4. Parallel chunk mode (commit range exceeds the configured part size)

Parent-owned steps (collection and synthesis are never delegated). `RUN_DIR` = the absolute run dir of section 2:

1. **Create the isolated run dir and collect once**: `RUN_DIR=$(mktemp -d)/run-<slug>-<from-short>-<UTC>` (outside the project); pick `CACHE_DIR` (reuse an existing/shared cache to avoid re-downloading, or a fresh one), then `scripts/get_commit_changelog.py <repo> <base-rev> --output-dir "$RUN_DIR" --cache-dir "$CACHE_DIR" --split-index`. Record HEAD hash, date and commit count. The collector writes a `<changelog.md>.split.json` index alongside the Markdown.
2. **Split using the configured part size.** Set `CHUNK_SIZE` to the validated `chunk-size` and run `python3 <skill>/scripts/split_commits.py "$CHANGELOG" --index "$CHANGELOG.split.json" --chunk-size "$CHUNK_SIZE" --out-dir "$RUN_DIR"`. The command produces part files and a manifest with part path, commit count, first/last hash and date. The index supplies commit boundaries and lets the splitter preserve complete commit entries while omitting month headers. The last part can be shorter.
3. **Queue the parts in manifest order.** Launch at most `max-agents` unfinished part tasks, within the harness's available capacity. Keep a mapping of part, attempt, task identity, and unique report path. Fill `templates/partial-analysis-prompt.md` for each task with its part file, range context, and report destination. For a retry, use a separate report path. Each worker reviews its assigned messages and returns a partial report.
4. **Refill available slots and account for every part.** On an asynchronous harness, wait for any active task to reach a confirmed terminal state, then launch the next queued part immediately. For eight parts at a limit of five, launch 1–5, then start 6 when any of those five finishes. If the harness can only return a group result, run bounded waves. With only synchronous delegation, process one part at a time. An accepted launch occupies one slot until confirmed completion or failure. Ignore duplicate or stale notifications, and check status before retrying an unresponsive task. Validate its report against the expected part and range. Give a recoverable failure one retry, then record the missing part if it still fails. Use a retained worker for another part only if the harness supports distinct task identities or a synchronous result bound to that task. If the harness refuses a launch for lack of capacity, keep the part queued, use the lower achievable concurrency, and report a blocker if no slot opens after a bounded retry. Begin synthesis after every part has a validated report or an explicit failure or blocker.
5. **Synthesize the final report yourself**: read all partial reports, merge categories, **deduplicate across chunk boundaries** (a PR's merge commit and its individual commits can land in different parts — treat them as one change), build the criteria table and the for/against lists, and give the verdict. Do the shared external checks once yourself: Security Advisories HTML, branch/backport existence, release recency. Write `<RUN_DIR>/<slug>_upgrade_analysis_from_<short>.md`.
6. **Verify, then relay** (section 7) — spot-check hashes, subjects and numbers against the full changelog before passing claims on.

## 5. Mandatory evaluation criteria (always in the ТЗ)

- **Serious security fixes** (CVE/GHSA, memory safety, UB): is the user's version inside the affected range, do backports to their branch exist?
- **Significant performance improvements** — with numbers from the notes when available.
- **Maintenance status**: release/commit recency and cadence, backports to the user's branch, whether the project is abandoned.
- **Critical bug fixes**: crashes, data corruption, races, UB.
- **Migration cost**: breaking changes, removed API, changed behavior, new compiler/standard requirements.

Verdict: upgrade / don't upgrade / upgrade with caveats. Two lists — reasons «for» and «against» — each tied to a concrete change with its version/commit hash. Absent data is stated explicitly, never invented. Grouping categories: security; performance; bug fixes; new features/API; breaking changes & compatibility; dependencies & build; misc (docs/tests/CI). Adapt to content; don't invent empty groups. For commit-based changelogs, merge commits give the PR/feature level and individual commits the detail — use both; subsystem subgroups (e.g. io_queue, http, tls) help for large frameworks.

## 6. While the subagents run

- Don't read/tail their transcripts mid-flight (tool noise pollutes the parent context); don't predict their results; don't relaunch because no notification arrived yet.
- Status: `list_agents`; redirect/query: `send_message` with the task_id.
- The user can watch live: `tail -f` the transcript JSONL (path returned at launch) or `ls <RUN_DIR>/` for artifacts (changelog appears first, part reports next, final report last).
- Between notifications do non-overlapping work or wait. In the final report, record the configured part size and worker limit, actual peak concurrency, and any missing parts with their reasons. Qualify the verdict when gaps affect its evidence.

## 7. After completion: verify, then relay

Treat the agent's output as evidence, not truth. Before relaying:
- grep the collected changelog for the cited fixes and performance numbers;
- for security claims, fetch the advisory HTML page (GHSA id, severity, affected range, patched version, CVE status) — release notes often omit advisory ids;
- check release dates against the cache/API.
Then relay: verdict, top reasons, caveats, report path, and what was verified. If a claim fails verification, say so and correct it rather than passing it on.

## Worked examples (condensed)

- **fmtlib/fmt 12.0.0 → latest (releases-based).** Recon: cache had 59 releases, latest 12.2.1; three releases after the base. Subagent collected via `get_release_changelog.sh fmtlib/fmt 12.0.0`, grouped ~70 changes, verdict «upgrade»: GHSA-vp42-wr8v-475c heap overflow affects 12.0.0 (32-bit), fix only in 12.2.1, no 12.0.x backports; +10–25% float formatting; migration caveat — `<fmt/core.h>` became lightweight in 12.2.0. Parent verified the advisory page, the changelog lines and the dates before relaying.
- **scylladb/seastar from a pinned commit (commit-based).** No releases — recon via the cached bare clone: base commit date, `rev-list --count base..master` (116), HEAD hash+date. Subagent collected via `get_commit_changelog.py`, instructed to use merge commits as PR level and subgroup by subsystem; report `output/seastar_upgrade_analysis_from_<short>.md`. A 116-commit range is a parallel-mode candidate: the splitter produces 50/50/16 parts (verified on this changelog); each part agent flags security/perf/breaking findings, the parent merges them into the verdict.
