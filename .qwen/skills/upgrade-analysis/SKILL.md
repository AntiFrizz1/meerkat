---
name: upgrade-analysis
description: Launch background subagents that collect a library's changes since a given version or commit, group them by category, and write an evidence-based upgrade verdict report; large commit ranges are split into 50-commit chunks analyzed in parallel, with the parent synthesizing the final verdict. Use when the user asks whether to upgrade a dependency, wants changes since version X / commit Y analyzed and grouped, or asks to delegate an upgrade analysis to subagents.
---

# Upgrade Analysis (delegated to subagents)

Workflow: **parent does read-only recon → launches background subagent(s) with filled ТЗ prompts → waits for completion notifications → synthesizes (parallel mode) → verifies load-bearing claims → relays the verdict.** The final understanding is never delegated: synthesis, verification and the user-facing summary stay with the parent.

Two modes:
- **Single agent** — releases-based ranges, site notes, or commit ranges ≤ 50 commits: one subagent collects and analyzes end-to-end (`templates/prompt-template.md`).
- **Parallel chunk mode** — commit ranges > 50 commits: the parent collects once, splits the changelog into 50-commit parts, launches one subagent per part in parallel, then merges the partial reports into the final verdict (section 3).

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
- **Choose the mode by range size**: commit range > 50 → parallel chunk mode (section 3); otherwise single agent. For very large ranges (thousands of commits) consider a larger chunk size to keep the agent count sane (e.g. ≤ ~8 agents); 50 is the default.
- Do NOT analyze the changes yourself — that duplicates the subagents' work. Collection: in single-agent mode the subagent runs the collection script; in parallel mode the parent runs it once and splits the result (collection is not analysis).

## 2. Launch

- Agent tool: `subagent_type: general-purpose`, `run_in_background: true`, short description (3–5 words). Regular subagents inherit the session model; there is no model override.
- Prompt: fill `templates/prompt-template.md` (single agent) or `templates/partial-analysis-prompt.md` (one chunk). Russian base — adapt to the user's language. A fresh subagent sees none of the conversation, so the prompt must be self-contained: goal and the user's current version/commit, absolute working directory, exact collection command or chunk-file path, cache facts, analysis scope, grouping categories, mandatory criteria, evidence rules, boundaries, report path, response format.
- Parallel launches go in **one message with multiple Agent tool calls**; give concurrent agents **disjoint write scopes** (each writes only its own part report).
- Show the filled ТЗ to the user before launching when they asked to agree on it first; otherwise a one-paragraph summary of what was launched is enough.

## 3. Parallel chunk mode (commit ranges > 50)

Parent-owned steps (collection and synthesis are never delegated):

1. **Collect once**: run `scripts/get_commit_changelog.py <repo> <base-rev> --output-dir output --cache-dir cache` (clone/fetch + full changelog with full commit messages). Record HEAD hash+date and the commit count.
2. **Split**: `python3 <skill>/scripts/split_commits.py output/<slug>_commits_from_<short>.md --chunk-size 50 --out-dir output` → `..._partNN.md` files + a manifest (part path, commit count, first/last hash and date). The splitter is fence-aware and splits only on top-level `### ` commit blocks; month headers are dropped (each commit keeps its own date).
3. **Launch N agents in one message**, one per part, each with `templates/partial-analysis-prompt.md` filled: its part file, the overall range context (repo, base, HEAD, total count, part i/N), and a **unique** partial-report path `output/<slug>_analysis_partNN.md`. Chunk agents do not collect, do not fetch, do not check advisories, and do not give an overall verdict — they analyze their 50 commits and flag findings by category.
4. **Wait for ALL completion notifications.** Don't synthesize from a subset; don't relaunch agents whose notification hasn't arrived (check `list_agents`).
5. **Synthesize the final report yourself**: read all partial reports, merge categories, **deduplicate across chunk boundaries** (a PR's merge commit and its individual commits can land in different parts — treat them as one change), build the criteria table and the for/against lists, and give the verdict. Do the shared external checks once yourself: Security Advisories HTML, branch/backport existence, release recency. Write `output/<slug>_upgrade_analysis_from_<short>.md`.
6. **Verify, then relay** (section 6) — spot-check hashes, subjects and numbers against the full changelog before passing claims on.

## 4. Mandatory evaluation criteria (always in the ТЗ)

- **Serious security fixes** (CVE/GHSA, memory safety, UB): is the user's version inside the affected range, do backports to their branch exist?
- **Significant performance improvements** — with numbers from the notes when available.
- **Maintenance status**: release/commit recency and cadence, backports to the user's branch, whether the project is abandoned.
- **Critical bug fixes**: crashes, data corruption, races, UB.
- **Migration cost**: breaking changes, removed API, changed behavior, new compiler/standard requirements.

Verdict: upgrade / don't upgrade / upgrade with caveats. Two lists — reasons «for» and «against» — each tied to a concrete change with its version/commit hash. Absent data is stated explicitly, never invented. Grouping categories: security; performance; bug fixes; new features/API; breaking changes & compatibility; dependencies & build; misc (docs/tests/CI). Adapt to content; don't invent empty groups. For commit-based changelogs, merge commits give the PR/feature level and individual commits the detail — use both; subsystem subgroups (e.g. io_queue, http, tls) help for large frameworks.

## 5. While the subagents run

- Don't read/tail their transcripts mid-flight (tool noise pollutes the parent context); don't predict their results; don't relaunch because no notification arrived yet.
- Status: `list_agents`; redirect/query: `send_message` with the task_id.
- The user can watch live: `tail -f` the transcript JSONL (path returned at launch) or `ls output/` for artifacts (changelog appears first, part reports next, final report last).
- Between notifications do non-overlapping work or wait; never start synthesizing until every part has reported.

## 6. After completion: verify, then relay

Treat the agent's output as evidence, not truth. Before relaying:
- grep the collected changelog for the cited fixes and performance numbers;
- for security claims, fetch the advisory HTML page (GHSA id, severity, affected range, patched version, CVE status) — release notes often omit advisory ids;
- check release dates against the cache/API.
Then relay: verdict, top reasons, caveats, report path, and what was verified. If a claim fails verification, say so and correct it rather than passing it on.

## Worked examples (condensed)

- **fmtlib/fmt 12.0.0 → latest (releases-based).** Recon: cache had 59 releases, latest 12.2.1; three releases after the base. Subagent collected via `get_release_changelog.sh fmtlib/fmt 12.0.0`, grouped ~70 changes, verdict «upgrade»: GHSA-vp42-wr8v-475c heap overflow affects 12.0.0 (32-bit), fix only in 12.2.1, no 12.0.x backports; +10–25% float formatting; migration caveat — `<fmt/core.h>` became lightweight in 12.2.0. Parent verified the advisory page, the changelog lines and the dates before relaying.
- **scylladb/seastar from a pinned commit (commit-based).** No releases — recon via the cached bare clone: base commit date, `rev-list --count base..master` (116), HEAD hash+date. Subagent collected via `get_commit_changelog.py`, instructed to use merge commits as PR level and subgroup by subsystem; report `output/seastar_upgrade_analysis_from_<short>.md`. A 116-commit range is a parallel-mode candidate: the splitter produces 50/50/16 parts (verified on this changelog); each part agent flags security/perf/breaking findings, the parent merges them into the verdict.
