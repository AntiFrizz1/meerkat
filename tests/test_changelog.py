import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from git_fixture_env import git_fixture_env
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
LINKS = SCRIPTS / "get_release_links.sh"
CHANGELOG = SCRIPTS / "get_release_changelog.sh"
NOTES = SCRIPTS / "release_notes.py"
COMMIT_LOG = SCRIPTS / "get_commit_changelog.py"
BOOST_LOG = SCRIPTS / "get_boost_changelog.py"
SPLITTER = ROOT / ".qwen/skills/upgrade-analysis/scripts/split_commits.py"
REPO = "example/project"
WEB = f"https://github.com/{REPO}/releases"
API = f"https://api.github.com/repos/{REPO}/releases?per_page=100&page="
CURL = """\
#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
url = next(arg for arg in args if arg.startswith("https://"))
root = Path(os.environ["CURL_FIXTURES"])
with (root / "requests").open("a") as log:
    print(url, file=log)
status, body = json.loads((root / "responses.json").read_text()).get(url, [404, ""])
Path(args[args.index("-o") + 1]).write_text(body)
if "-w" in args:
    print(status, end="")
elif status >= 400:
    sys.exit(22)
"""


def release(tag, path=None, body=None):
    return {"tag_name": tag, "html_url": f"{WEB}/tag/{path or tag}",
            "published_at": "2025-01-02T03:04:05Z",
            "body": body if body is not None else f"Notes for {tag}"}


class ChangelogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.env = {**git_fixture_env(), "PYTHONDONTWRITEBYTECODE": "1"}
        for name in ("MODE", "LOCAL_PAGE1", "CACHE", "REFRESH", "GIT_CONFIG_COUNT"):
            self.env.pop(name, None)

    def cli(self, *args, check=True, env=None, cwd=None):
        result = subprocess.run(args, cwd=cwd or self.tmp,
                                env=self.env if env is None else env,
                                capture_output=True, text=True)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def fixtures(self, mode, responses):
        curl = self.tmp / "curl"
        curl.write_text(CURL)
        curl.chmod(0o755)
        # Expected HTTP failures need no backoff in the fake transport.
        sleep = self.tmp / "sleep"
        sleep.write_text("#!/bin/sh\nexit 0\n")
        sleep.chmod(0o755)
        (self.tmp / "responses.json").write_text(json.dumps(responses))
        self.env.update(MODE=mode, CURL_FIXTURES=str(self.tmp),
                        PATH=f"{self.tmp}{os.pathsep}{self.env['PATH']}")

    def test_api_links_search_past_exact_lower_bound_on_all_pages(self):
        first = [release("1.2.3"), release("1.2.0"), release("1.2.1")]
        first += [release(f"0.0.{i}") for i in range(97)]
        self.fixtures("api", {f"{API}1": [200, json.dumps(first)],
                              f"{API}2": [200, json.dumps([release("1.2.2")])]})
        out = self.tmp / "links.txt"

        for query in ("1.2.0", "1.2.0..1.2.3"):
            with self.subTest(query=query):
                self.cli(LINKS, REPO, query, out)
                self.assertEqual(set(out.read_text().splitlines()),
                                 {f"{WEB}/tag/1.2.{i}" for i in range(4)})

    def test_html_links_search_past_exact_bound_on_all_pages(self):
        page1 = f'<div data-total-pages="2"><a href="/{REPO}/releases/tag/1.2.0">old</a></div>'
        page2 = f'<a href="/{REPO}/releases/tag/1.2.1">new</a>'
        self.fixtures("html", {WEB: [200, page1], f"{WEB}?page=2": [200, page2]})
        out = self.tmp / "links.txt"
        self.cli(LINKS, REPO, "1.2.0", out)
        self.assertEqual(set(out.read_text().splitlines()),
                         {f"{WEB}/tag/1.2.0", f"{WEB}/tag/1.2.1"})

    def test_html_converter_decodes_entities_once(self):
        page = self.tmp / "release.html"
        page.write_text('<div class="markdown-body"><p>Use &lt;T&gt; &amp;amp; '
                        '<code>std::vector&lt;int&gt;</code></p>'
                        '<pre><code>#include &lt;vector&gt;\n&lt;T&gt; &amp;lt;</code></pre>'
                        '</div>')
        body = json.loads(self.cli(sys.executable, NOTES, "html2md", page).stdout)["body"]
        self.assertIn("Use <T> &amp; `std::vector<int>`", body)
        self.assertIn("#include <vector>\n<T> &lt;", body)

    def test_from_cache_prints_only_actual_missing_tags(self):
        cache = self.tmp / "releases.json"
        tags = self.tmp / "tags.txt"
        meta = self.tmp / "meta.tsv"
        cache.write_text(json.dumps([release("1.2.0", body="")]))
        tags.write_text("1.2.0\n")
        args = (sys.executable, NOTES, "from-cache", cache, tags, self.tmp, meta)
        self.assertEqual(self.cli(*args).stdout, "")
        tags.write_text("1.2.0\n1.2.1\n")
        self.assertEqual(self.cli(*args).stdout, "1.2.1\n")

    def test_api_changelog_shares_pages_and_preserves_full_tags(self):
        self.fixtures("api", {f"{API}1": [200, json.dumps([
            release("release/1.2.0", "release%2F1.2.0"),
            release("v1.2.1", body=""),
        ])]})
        out = self.tmp / "changelog.md"
        self.cli(CHANGELOG, REPO, "1.2.0", out)
        requests = self.tmp / "requests"
        self.assertEqual(requests.read_text().splitlines(), [f"{API}1"])
        content = out.read_text()
        self.assertIn("## release/1.2.0 — 2025-01-02", content)
        self.assertIn(f"]({WEB}/tag/release%2F1.2.0)", content)
        self.assertIn("Notes for release/1.2.0", content)
        self.assertIn("_Release notes отсутствуют._", content)
        cache = self.tmp / "cache/example_project_releases_cache.json"
        self.assertIn("release/1.2.0", {r["tag_name"] for r in json.loads(cache.read_text())})

    def test_html_changelog_preserves_namespaced_tags_and_safe_output_filename(self):
        tag = "lib2/release/1.2.0"
        url = f"{WEB}/tag/lib2/release%2F1.2.0"
        page = f'<a href="https://[">broken link</a><a href="{url}">release</a>'
        self.fixtures("html", {WEB: [200, page],
                               url: [200, '<div class="markdown-body"><p>Scoped tag</p></div>']})
        self.cli(CHANGELOG, REPO, tag, "--output-dir", self.tmp)
        content = (self.tmp / "example_project_changelog_from_lib2%2Frelease%2F1.2.0.md").read_text()
        self.assertIn(f"## {tag}", content)
        self.assertIn(f"]({url})", content)
        self.assertIn("Scoped tag", content)

    def test_api_adds_new_tags_to_cache_and_refresh_replaces_existing_notes(self):
        self.fixtures("api", {f"{API}1": [200, json.dumps([release("1.2.0"),
                                                         release("1.2.1")])]})
        cache = self.tmp / "saved.json"
        cache.write_text(json.dumps([release("1.2.0", body="Cached 1.2.0 notes")]))
        out = self.tmp / "notes.md"
        self.cli(CHANGELOG, REPO, "1.2.0", out, env={**self.env, "CACHE": str(cache)})
        content = out.read_text()
        self.assertIn("Cached 1.2.0 notes", content)
        self.assertIn("Notes for 1.2.1", content)
        self.assertEqual(len(json.loads(cache.read_text())), 2)

        self.cli(CHANGELOG, REPO, "1.2.0", out,
                 env={**self.env, "CACHE": str(cache), "REFRESH": "1"})
        self.assertIn("Notes for 1.2.0", out.read_text())
        self.assertNotIn("Cached 1.2.0 notes", out.read_text())

    def test_auto_fallback_fetches_only_tags_missing_from_cache(self):
        page = "".join(f'<a href="/{REPO}/releases/tag/{tag}">{tag}</a>'
                       for tag in ("1.2.0", "release/1.2.1"))
        url = f"{WEB}/tag/release/1.2.1"
        self.fixtures("auto", {f"{API}1": [403, '{"message": "rate limit"}'],
                               WEB: [200, page],
                               url: [200, '<div class="markdown-body">New notes</div>']})
        cache = self.tmp / "saved.json"
        cache.write_text(json.dumps([release("1.2.0")]))
        out = self.tmp / "notes.md"
        self.cli(CHANGELOG, REPO, "1.2.0", out, env={**self.env, "CACHE": str(cache)})
        self.assertEqual((self.tmp / "requests").read_text().splitlines(), [f"{API}1", WEB, url])
        self.assertIn("Notes for 1.2.0", out.read_text())
        self.assertIn("## release/1.2.1\n", out.read_text())
        self.assertIn("New notes", out.read_text())

    def test_semver_order_filter_and_fallback(self):
        tags = ("v1.2.3", "boost-1.2.3.1", "1.2.3-beta.2", "1.2.3-beta.10", "1.2.2",
                "boost-1.2.3.beta1", "1.2.3-alpha")
        self.fixtures("api", {f"{API}1": [200, json.dumps([release(tag) for tag in tags])]})
        links = self.tmp / "links.txt"
        expected = ["v1.2.3", "1.2.3-beta.10", "1.2.3-beta.2", "boost-1.2.3.beta1"]
        result = self.cli(LINKS, REPO, "1.2.3-beta.1..1.2.3", links)
        self.assertNotIn("Внимание", result.stderr)
        self.assertEqual(links.read_text().splitlines(), [f"{WEB}/tag/{tag}" for tag in expected])
        out = self.tmp / "notes.md"
        result = self.cli(CHANGELOG, REPO, "1.2.3-beta.3..1.2.3", out)
        self.assertIn("более старая 1.2.3-beta.2", result.stderr)
        sections = [line.split()[1] for line in out.read_text().splitlines() if line.startswith("## ")]
        self.assertEqual(sections, expected[:-1])

    def test_legacy_tags_and_four_segment_versions(self):
        tags = ("OpenSSL_1_1_1", "OpenSSL_1_1_1a", "v1.1.0", "boost-1.1.1.1")
        self.fixtures("api", {f"{API}1": [200, json.dumps([release(tag) for tag in tags])]})
        path = self.tmp / "links.txt"
        self.cli(LINKS, REPO, "1.1.1", path)
        self.assertEqual(path.read_text().splitlines(),
                         [f"{WEB}/tag/{tag}" for tag in [tags[3], tags[1], tags[0]]])

    def test_splitter_removes_month_dividers_and_keeps_message_markup(self):
        full = self.tmp / "commits.md"
        full.write_text("""\
# Commits

---

## 2025-02

### New

[aaa](https://example.com/aaa) — Author, 2025-02-01

Body

---

````text
```
---
## 2025-11
### Fenced
````

---

## 2025-01

### Old

[bbb](https://example.com/bbb) — Author, 2025-01-31

~~~~
---
## 2024-11
### Fenced too
~~~~
""")
        result = self.cli(sys.executable, SPLITTER, full, "--chunk-size", "2")
        body = (self.tmp / "commits_part01.md").read_text()
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertIn("Body\n\n---\n", body)
        self.assertIn("## 2025-11\n### Fenced", body)
        self.assertIn("## 2024-11\n### Fenced too", body)
        self.assertNotIn("## 2025-01", body)
        self.assertNotIn("## 2025-02", body)
        self.assertIn("````\n\n### Old", body)

    def local_repo(self):
        remote = self.tmp / "upstream"
        self.cli("git", "init", "-b", "main", remote)
        self.cli("git", "config", "user.name", "Author", cwd=remote)
        self.cli("git", "config", "user.email", "author@example.com", cwd=remote)
        self.cli("git", "commit", "--allow-empty", "-m", "Base", cwd=remote)
        base = self.cli("git", "rev-parse", "HEAD", cwd=remote).stdout.strip()
        self.cli("git", "commit", "--allow-empty", "-m", "Main first", cwd=remote)
        self.cli("git", "switch", "-c", "dev", base, cwd=remote)
        self.cli("git", "commit", "--allow-empty", "-m", "Dev only", cwd=remote)
        self.cli("git", "switch", "main", cwd=remote)
        self.env.update(GIT_CONFIG_COUNT="1",
                        GIT_CONFIG_KEY_0=f"url.{remote.as_uri()}.insteadOf",
                        GIT_CONFIG_VALUE_0=f"https://github.com/{REPO}.git")
        return remote, base

    def test_commit_log_reuses_bare_clone_and_updates_branch_tip(self):
        remote, base = self.local_repo()
        out = self.tmp / "commits.md"
        self.cli(COMMIT_LOG, REPO, base, out)
        self.cli("git", "commit", "--allow-empty", "-m", "Main later", cwd=remote)
        self.cli(COMMIT_LOG, REPO, base, out)
        self.assertIn("### Main later", out.read_text())

    def test_commit_log_uses_remote_default_after_explicit_branch_clone(self):
        _, base = self.local_repo()
        out = self.tmp / "commits.md"
        clone = self.tmp / "cache/example_project.commits.git"
        # Start with a bare clone from before the tool persisted default-branch metadata.
        clone.parent.mkdir()
        self.cli("git", "clone", "--bare", "--single-branch", "--branch", "dev",
                 f"https://github.com/{REPO}.git", clone)
        self.cli(COMMIT_LOG, REPO, base, out, "--branch", "dev")
        self.assertIn("### Dev only", out.read_text())
        self.cli(COMMIT_LOG, REPO, base, out)
        self.assertIn("### Main first", out.read_text())
        self.assertNotIn("### Dev only", out.read_text())

    def test_commit_log_reuses_known_default_branch_offline(self):
        remote, base = self.local_repo()
        out = self.tmp / "commits.md"
        self.cli(COMMIT_LOG, REPO, base, out)
        remote.rename(self.tmp / "offline-upstream")
        result = self.cli(COMMIT_LOG, REPO, base, out)
        self.assertIn("использую сохранённую ветку main", result.stderr)
        self.assertIn("### Main first", out.read_text())

    def test_commit_log_uses_unverified_local_head_offline_without_saving_it_as_default(self):
        remote, base = self.local_repo()
        clone = self.tmp / "cache/example_project.commits.git"
        clone.parent.mkdir()
        self.cli("git", "clone", "--bare", "--single-branch", "--branch", "dev", remote, clone)
        remote.rename(self.tmp / "offline-upstream")
        out = self.tmp / "notes.md"
        result = self.cli(COMMIT_LOG, REPO, base, out)
        self.assertIn("использую сохранённую ветку dev", result.stderr)
        self.assertIn("### Dev only", out.read_text())
        config = self.cli("git", "-C", clone, "config", "--get", "meerkat.defaultBranch", check=False)
        self.assertEqual(config.returncode, 1)

    def test_commit_log_recovers_if_fetch_fails_after_origin_branch_was_resolved(self):
        remote, base = self.local_repo()
        clone = self.tmp / "cache/example_project.commits.git"
        clone.parent.mkdir()
        self.cli("git", "clone", "--bare", "--single-branch", "--branch", "dev", remote, clone)
        git_wrapper = self.tmp / "git"
        git_wrapper.write_text(
            "#!/usr/bin/env python3\nimport os, sys\n"
            "if sys.argv[1:3] == ['fetch', 'origin']:\n"
            "    sys.exit('fetch unavailable')\n"
            "os.execv(os.environ['FIXTURE_REAL_GIT'], sys.argv)\n"
        )
        git_wrapper.chmod(0o755)
        env = {**self.env, "FIXTURE_REAL_GIT": shutil.which("git"),
               "PATH": f"{self.tmp}{os.pathsep}{self.env['PATH']}"}
        out = self.tmp / "notes.md"
        result = self.cli(COMMIT_LOG, REPO, base, out, env=env)
        self.assertIn("использую сохранённую ветку dev", result.stderr)
        self.assertIn("### Dev only", out.read_text())
        config = self.cli("git", "-C", clone, "config", "--get", "meerkat.defaultBranch", check=False)
        self.assertEqual(config.returncode, 1)

    def test_indexed_split_preserves_commit_bodies_with_month_and_fence_syntax(self):
        remote, base = self.local_repo()
        self.cli("git", "commit", "--allow-empty", "-m", "Indented",
                 "-m", "    ```\n    literal fence", cwd=remote)
        self.cli("git", "commit", "--allow-empty", "-m", "Month in body",
                 "-m", "~~~\n```\n~~~\n## 2025-12\n\nТекст после заголовка.", cwd=remote)
        out = self.tmp / "notes.md"
        self.cli(COMMIT_LOG, REPO, base, out, "--split-index")
        index = out.with_suffix(".md.split.json")
        self.cli(sys.executable, SPLITTER, out, "--index", index, "--chunk-size", "1")
        chunks = sorted(self.tmp.glob("notes_part*.md"))
        self.assertEqual(len(chunks), 3)
        combined = "\n".join(chunk.read_text() for chunk in chunks)
        self.assertIn("Текст после заголовка.", combined)
        self.assertIn("    ```\n    literal fence", combined)
        for title in ("Main first", "Indented", "Month in body"):
            self.assertEqual(combined.count(f"### {title}"), 1)
        out.write_text(out.read_text() + "\n")
        result = self.cli(sys.executable, SPLITTER, out, "--index", index, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("индекс не соответствует", result.stderr)

    def test_legacy_split_keeps_indented_code_and_month_like_body_lines(self):
        out = self.tmp / "legacy.md"
        out.write_text("# Notes\n\nКоммитов: 2.\n\n---\n\n## 2025-12\n\n### First\n"
                       "\n    ```\n    literal\n\n## 2025-11\n\nKeep this.\n\n"
                       "### Second\n\nLast message.\n")
        self.cli(sys.executable, SPLITTER, out, "--chunk-size", "1")
        chunks = sorted(self.tmp.glob("legacy_part*.md"))
        self.assertEqual(len(chunks), 2)
        self.assertIn("## 2025-11\n\nKeep this.", chunks[0].read_text())
        self.assertIn("### Second", chunks[1].read_text())

    def test_boost_index_skips_malformed_version_links(self):
        # Feed the production main() an index with two valid releases and a broken URL.
        code = """
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv.pop(1)).parent))
import get_boost_changelog as boost
pages = iter(['<a href="/releases/1.2.0/"></a><a href="/releases/1.2./"></a>'
              '<a href="/releases/1.2.1/"></a>'] +
             ['<div class="markdown-content">Release notes</div>'] * 2)
boost.fetch = lambda _url: next(pages)
boost.main()
"""
        out = self.tmp / "boost.md"
        self.cli(sys.executable, "-c", code, BOOST_LOG, "1.2.0", out)
        self.assertIn("## 1.2.0\n", out.read_text())
        self.assertIn("## 1.2.1\n", out.read_text())
        self.assertNotIn("/releases/1.2./", out.read_text())


if __name__ == "__main__":
    unittest.main()
