# Repository Guidelines

## Project Structure

- `scripts/` contains the Bash and Python entry points for collecting GitHub releases, Boost release notes, and Git commit history. `release_notes.py` handles version comparison and HTML-to-Markdown conversion.
- `.qwen/skills/` contains the `site-changelog`, `upgrade-analysis`, and `upgrade-analysis-deep` skills, including their templates and bundled scripts. `plans/upgrade-analysis-deep/` documents the deep-analysis workflow and its data contracts.
- `tests/` contains offline unit and integration tests. `cache/` and `output/` hold local inputs and generated reports and are Git-ignored.

## Development Commands

This repository runs directly from source. Use Python 3, Bash, Git, curl, jq, and GNU grep. The deep-analysis scripts require Git with `--no-lazy-fetch` support.

- `python3 -B -m unittest discover -s tests -v` runs the full offline suite.
- `scripts/sync_skill.sh` regenerates the bundled site-changelog examples from `scripts/`. Run `scripts/sync_skill.sh --check` to verify synchronization.
- `bash -n scripts/get_release_links.sh` checks Bash syntax. Run it on any shell script you edit.
- `scripts/publish_skills.sh --all --check` checks the installed copies. Removing `--check` updates the local mirrors and Qwen and Claude links.

## Coding Style and Tests

Use four spaces and `snake_case` for Python, and two spaces for Bash block indentation. Keep Python dependencies in the standard library. Quote Bash paths and variables, and pass Git arguments as lists in Python subprocess calls. Edit canonical scripts before regenerating bundled copies.

Use `unittest` with `tests/test_*.py` files and `test_*` methods. Use temporary Git repositories and stub HTTP responses for regression tests. Cover the affected CLI behavior, including failure paths where relevant.

## Commits and Pull Requests

Follow recent history with a short, imperative commit subject, such as `Fix Git cache updates, release selection and changelog formatting`. In pull requests, describe the behavior change, list the verification commands and results, and link related issues when available. Call out changes to CLI flags, report formats, or skill contracts.
