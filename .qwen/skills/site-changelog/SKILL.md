---
name: site-changelog
description: Methodology for writing scripts that fetch release notes / changelogs from a project's website or GitHub and assemble one Markdown changelog. Use when the user asks to write a changelog or release-notes scraper for a library or site, convert release notes to Markdown, build a per-version release-notes downloader, or build a changelog from repository commits.
---

# Site Changelog

Build a script `<version> [out.md]` that collects release notes for all versions ≥ the given one into a single Markdown changelog. Follow this order: structured source first, reconnaissance before code, robust fetching, stdlib HTML→MD, verification.

Everything the skill needs is bundled:
- `scripts/html2md.py` — Python-stdlib HTML→Markdown converter and helpers (no third-party dependencies);
- `scripts/examples/` — four working reference scripts (site-only scraper, GitHub links, GitHub changelog, commit-based changelog). Copy them next to `html2md.py` when adapting; they resolve the converter relative to their own location.

## 0. Prefer a structured source over scraping

- **GitHub releases API**: `.body` is already Markdown. One list call (`/repos/<owner>/<repo>/releases?per_page=100`) returns bodies for 100 releases — never one call per tag. Cache the response per repo. Unauthenticated quota is 60 req/hour, so **always provide a quota-free HTML fallback** and use it automatically when the API refuses (403/429/network).
- **Raw changelog file in the repo**: `CHANGES.md`, `CHANGELOG.md`, `NEWS`, `HISTORY` via `raw.githubusercontent.com` — often cleaner than any scraping.
- **Notes may live outside GitHub**: e.g. boostorg/boost GitHub releases have empty bodies; real notes are on boost.org. Verify emptiness in both API and HTML before concluding, and tell the user where the real source is.
- Scrape HTML only when no structured source exists.

## 1. Reconnaissance before writing code (read-only)

- `curl` the version index (e.g. `/releases/`, `/users/history/`, news archive). Find how versions are listed, the per-release URL pattern, pagination.
- `curl` the **newest and the oldest** release pages. Locate the content container (class/id like `markdown-content`, `markdown-body`, `article`) and check whether markup differs between eras.
- Note: date elements, relative links, tables, code blocks, images.
- Save sample pages to a temp dir as fixtures for converter tests.

## 2. Script contract (keep consistent across projects)

- Args: `<version|A..B> [output.md]` (GitHub scripts also take `<repo>` first); validate the version format; default output name includes the version (and `_to_<B>` for a range).
- Directory flags: `--output-dir DIR` (default `output/`) in all scripts, `--cache-dir DIR` (default `cache/`) in the GitHub changelog script; both `--flag value` and `--flag=value` forms, any argument position. An explicit output-file positional overrides `--output-dir`; a `CACHE=<file>` env override beats `--cache-dir`. Create directories automatically; reject unknown flags and flags without values with a usage message.
- Selection semantics:
  - exact version exists → start there, include it;
  - **nonexistent → nearest OLDER version as the start, plus a mandatory stderr warning** naming the requested version and the substitute;
  - older than everything → all versions from the oldest, with a warning.
- Range `A..B` (both bounds inclusive): filter to `A <= v <= B`; `A > B` → clean error. Nonexistent B → include all existing versions ≤ B (the same set as nearest-older substitution) plus a stderr warning naming B and the actual top of the range. Two date-order pitfalls when an upper bound is set:
  - early-stop at exact A only after B has already been seen — B may have been published before A and appear later in the list; otherwise scan to the end;
  - versions **above B** must not enter the nearest-older fallback tracking — guard that branch with `v < A`, or a newer-than-B release gets appended as the "older boundary".
- Normalize tags before comparing: strip the leading non-digit prefix (`v`, `openssl-`, `pegtl-`, `boost-`), replace `_` with `.` (legacy `OpenSSL_1_1_1`). Keep the original tag for URLs.
- Compare with GNU `sort -V` (bash) or a numeric-tuple key (Python). Caveat: `sort -V` places prereleases **after** the release (`4.0.0-beta.1` > `4.0.0`), unlike semver — flag this if strict semver is required.
- Output format: newest first; header with requested range, actual range, source link; per version `## <tag> — <date>` (date if available) + link to the release page + body; `---` separators. Demote body headings one level so they nest under the version heading — but skip lines inside code fences. Empty body → explicit placeholder.

## 3. Fetching robustness

- Retries: 3 attempts with backoff, timeout ~90 s, browser-like User-Agent. Real sites are slow and flaky (boost.org: ~7 s/page, random SSL/read timeouts).
- Per-version failure → placeholder section + continue; abort only if everything failed; report the failure count.
- Dozens of pages → run in background, progress to stderr.
- **Release lists are usually date-ordered, not version-ordered** (backports of old branches appear after newer releases). Never assume version ordering; early-stop pagination only on an exact match with the requested version, otherwise scan to the end.
- Stop fetching pages once the target is reached — don't download the whole history when an exact match ends the range.

## 4. HTML → Markdown (stdlib only)

- Do not assume pandoc or python-html2text are installed. Use the bundled `scripts/html2md.py` (copy it next to the new script or import it). It provides:
  - `extract_body_html(html, cls)` — depth-counting extraction of a container div (handles nested divs); default class `markdown-body` (GitHub), pass e.g. `markdown-content` for boost.org;
  - `html_to_md` / `Md` — headings, nested lists, fenced code with language from `highlight-source-*` classes, tables, links, strong/em, emoji images, GitHub alerts, hr/br;
  - `demote_headings(body, top=3)` — fence-aware heading demotion relative to the body's minimum heading level (top body heading becomes `top`, capped at h6);
  - `vkey(tag)` — prefix-stripping, underscore-normalizing version key;
  - CLI: `html2md.py html2md <page.html>` → JSON `{"body": md, "date": "YYYY-MM-DD"}`; `from-cache` and `assemble <links> <dir> <meta> <want> <repo> <out> [end]` subcommands for the GitHub flow (`end` switches the header to the requested-range wording).
- Absolutize relative `href`/`src` against the site base **before** conversion (`re.sub(r'(href|src)="/', ...)`).
- When a known-good Markdown source exists (API `.body`), diff one converted section against it to validate the converter.
- Signed image URLs (GitHub `private-user-images.githubusercontent.com`) expire in ~5 minutes — prefer API bodies for durable artifacts; warn about this for HTML-only output.

## 5. Verification checklist

- Exact version; nonexistent version (warning + nearest older); newer than everything; older than everything.
- Newest and oldest release pages both parse with content.
- Ordering: multi-component versions (`1.91.0.1` > `1.91.0`), legacy tags, prereleases.
- If the shared converter changed, regress a previously supported project.
- Empty sections: confirm the upstream page really has no notes before reporting.

## 6. Commit-based changelog (repos without releases, or a commit range)

When the project has no releases (e.g. scylladb/seastar) or the user asks for history since a given commit, build the changelog from commit messages. Simplest and quota-free: a local git clone, then everything offline.

- Clone once into the cache dir: `git clone --bare --filter=tree:0 --single-branch [--branch BR] <url> <cache>/<owner>_<repo>.commits.git` — commit objects only, no trees/blobs/working files (a few MB even for large repos). Re-runs update it with incremental `git fetch`; on network failure warn and work from the existing clone. Retry clone/fetch 3× with backoff; set `GIT_TERMINAL_PROMPT=0`.
- Contract: `<repo> <base-rev|A..B> [out.md] [--output-dir DIR] [--cache-dir DIR] [--branch BRANCH]`. `<base-rev>` is any rev git understands (full/short SHA, tag); validate with `git rev-parse --verify <rev>^{commit}` and give a clean error if unknown. Default branch = the clone's HEAD (`git symbolic-ref --short HEAD`). The base argument also accepts `A..B` (two revs): the range becomes `A..B` with B included and A excluded; validate both revs, check ancestry against B, and name the output `<slug>_commits_from_<A>_to_<B>.md`.
- Range `<base>..<branch>` excludes the base commit. If base is not an ancestor (`git merge-base --is-ancestor`), warn that the range may include unrelated history. Zero commits → clear message, non-zero exit.
- Extract with record separators, never line-based parsing: `git log --date=short --format=%H%x1f%an%x1f%cd%x1f%B%x1e` → split on `\x1e`, fields on `\x1f` (maxsplit=3), `%B` gives the full message (subject = first line).
- **Use committer date (`%cd`), not author date (`%ad`)**: rebases/merges keep old author dates, which scrambles month grouping and the displayed range. The range is topological, so individual commits may still carry dates older than the base — that is normal.
- Format: newest first, grouped by month (`## YYYY-MM`, first-appearance order); each commit `### <subject>` + `[short-sha](commit-url) — author, date` + full body. Demote body headings with `demote_headings(body, top=4)` so they nest under the `###` commit heading (commit bodies often contain their own `## Why` / `## Testing` markdown).
- Verify the commit count against `GET /repos/<o>/<r>/compare/<base>...<branch>` (`ahead_by`, one API call) and diff one commit body against the API message.

## Bundled reference scripts

- `scripts/examples/get_boost_changelog.py` — site-only scraper (boost.org): index parsing, retries, per-version failure tolerance. Template for any non-GitHub site.
- `scripts/examples/get_release_links.sh` — GitHub release links for versions ≥ given: API with quota-free HTML fallback, early stop, nearest-older semantics, tag normalization.
- `scripts/examples/get_release_changelog.sh` — GitHub changelog: uses the links script, one list-API call for bodies with per-repo cache, HTML fallback via the converter.
- `scripts/examples/get_commit_changelog.py` — commit-based changelog: bare treeless clone in cache, incremental fetch, full commit messages grouped by month. Template for repos without releases.