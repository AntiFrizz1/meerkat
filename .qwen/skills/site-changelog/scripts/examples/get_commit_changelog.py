#!/usr/bin/env python3
"""Changelog любого GitHub-репозитория из коммитов: сообщения коммитов после заданного.

Использование: ./get_commit_changelog.py <repo> <base-rev|A..B> [выходной.md]
               [--output-dir DIR] [--cache-dir DIR] [--branch BRANCH] [--split-index]
  <repo>: https://github.com/owner/repo, github.com/owner/repo или owner/repo
  <base-rev|A..B>: SHA (полный/короткий), тег или любая ревизия, понятная git;
              либо диапазон A..B (обе границы — ревизии, B включается);
              сам базовый коммит в changelog не включается
  --output-dir DIR — каталог результатов (по умолчанию output)
  --cache-dir DIR — каталог клонов (по умолчанию cache)
  --branch BRANCH — ветка сравнения (по умолчанию ветка репозитория по умолчанию)
  --split-index — сохранить рядом с changelog индекс границ коммитов

Репозиторий клонируется без рабочих файлов и деревьев (--bare --filter=tree:0
--single-branch) в <cache-dir>/<owner>_<repo>.commits.git; повторные запуски
обновляют клон инкрементальным git fetch. Квоты GitHub API не расходуются.
Коммиты группируются по месяцам, новые сверху; каждый коммит — заголовок,
ссылка, автор, дата и полное сообщение. Дата — дата коммиттера (когда коммит
попал в ветку): авторские даты при ребейзах/мержах могут быть сильно старше.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import html2md as rn

GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
DEFAULT_BRANCH_CONFIG = "meerkat.defaultBranch"


def git(*args, cwd=None, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV,
                       capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or f"git {args[0]} завершился с кодом {r.returncode}")
    return r


def git_retry(*args, cwd=None, attempts=3):
    last = None
    for i in range(attempts):
        try:
            return git(*args, cwd=cwd)
        except RuntimeError as e:
            last = e
            if i + 1 < attempts:
                print(f"Повтор {i + 2}/{attempts}: git {args[0]} ({e})", file=sys.stderr)
                time.sleep(2 * (i + 1))
    raise last


def cached_branch(clone):
    cached = git("config", "--local", "--get", DEFAULT_BRANCH_CONFIG,
                 cwd=clone, check=False).stdout.strip()
    head = git("symbolic-ref", "HEAD", cwd=clone, check=False).stdout.strip()
    head = head.removeprefix("refs/heads/") if head.startswith("refs/heads/") else ""
    for branch in (cached, head):
        if branch and local_branch_exists(clone, branch):
            return branch
    sys.exit(f"Ошибка: в {clone} нет доступной сохранённой ветки; укажите --branch")


def local_branch_exists(clone, branch):
    return git("show-ref", "--verify", "--quiet", f"refs/heads/{branch}",
               cwd=clone, check=False).returncode == 0


def remote_default_branch(clone):
    try:
        refs = git_retry("ls-remote", "--symref", "origin", "HEAD", cwd=clone).stdout
        prefix = "ref: refs/heads/"
        for line in refs.splitlines():
            ref, _, name = line.partition("\t")
            if name == "HEAD" and ref.startswith(prefix):
                return ref.removeprefix(prefix), True
        raise RuntimeError("HEAD origin не указывает на ветку")
    except RuntimeError as e:
        cached = cached_branch(clone)
        print(f"Внимание: не удалось определить ветку origin по умолчанию ({e}); "
              f"использую сохранённую ветку {cached}", file=sys.stderr)
        return cached, False


def usage():
    sys.exit(f"Использование: {sys.argv[0]} <repo> <base-rev|A..B> [выходной.md] "
             f"[--output-dir DIR] [--cache-dir DIR] [--branch BRANCH] [--split-index]\n"
             f"  например: {sys.argv[0]} https://github.com/scylladb/seastar "
             f"010e2199ccbbf8412157681a1b1099f61bc8a7cb --output-dir notes")


def parse_repo(raw):
    r = re.sub(r"^https?://", "", raw)
    r = re.sub(r"^github\.com/", "", r).rstrip("/")
    parts = r.split("/")
    if len(parts) < 2:
        sys.exit(f"Не удалось разобрать ссылку на репозиторий: {raw}")
    owner, name = parts[0], parts[1].removesuffix(".git")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        sys.exit(f"Не удалось разобрать ссылку на репозиторий: {raw}")
    return f"{owner}/{name}"


def main():
    opts = {"--output-dir": "output", "--cache-dir": "cache", "--branch": ""}
    split_index = False
    pos = []
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        a = args[i]
        key = a.split("=", 1)[0]
        if key in opts:
            if "=" in a:
                opts[key] = a.split("=", 1)[1]
            else:
                if i + 1 >= len(args):
                    sys.exit(f"Нет значения для {a}")
                opts[key] = args[i + 1]
                i += 1
        elif a == "--split-index":
            split_index = True
        elif a in ("-h", "--help"):
            usage()
        elif a.startswith("-"):
            sys.exit(f"Неизвестный флаг: {a}")
        else:
            pos.append(a)
        i += 1
    if len(pos) < 2:
        usage()
    repo = parse_repo(pos[0])
    base_arg = pos[1]
    base, _, end_rev = base_arg.partition("..")
    if ".." in base_arg and (not base or not end_rev):
        sys.exit(f"Неверный формат диапазона: {base_arg} (ожидается A..B)")
    slug = repo.replace("/", "_")
    branch = opts["--branch"]
    clone = Path(opts["--cache-dir"]) / f"{slug}.commits.git"
    url = f"https://github.com/{repo}.git"

    if not shutil.which("git"):
        sys.exit("Ошибка: git не найден в PATH")

    verified_default = False
    if clone.exists():
        print(f"Клон: {clone} (обновляю git fetch)", file=sys.stderr)
        online = True
        if not branch:
            branch, online = remote_default_branch(clone)
            verified_default = online
        if online:
            try:
                git_retry("fetch", "origin", f"+refs/heads/{branch}:refs/heads/{branch}", cwd=clone)
            except RuntimeError as e:
                if verified_default and not local_branch_exists(clone, branch):
                    branch = cached_branch(clone)
                    verified_default = False
                    print(f"Внимание: использую сохранённую ветку {branch}", file=sys.stderr)
                print(f"Внимание: fetch не удался ({e}); работаю на существующем клоне", file=sys.stderr)
    else:
        print(f"Клон: {url} -> {clone} (без файлов, только коммиты)", file=sys.stderr)
        clone.parent.mkdir(parents=True, exist_ok=True)
        cmd = ["clone", "--bare", "--filter=tree:0", "--single-branch"]
        if branch:
            cmd += ["--branch", branch]
        try:
            git_retry(*cmd, url, str(clone))
        except RuntimeError as e:
            sys.exit(f"Ошибка: не удалось клонировать {url}: {e}")
        if not branch:
            branch = git("symbolic-ref", "--short", "HEAD", cwd=clone).stdout.strip()
            verified_default = True

    branch_ref = f"refs/heads/{branch}"
    if not local_branch_exists(clone, branch):
        sys.exit(f"Ошибка: ветка {branch} не найдена в клоне {clone}")
    if verified_default:
        git("config", "--local", DEFAULT_BRANCH_CONFIG, branch, cwd=clone)
        git("symbolic-ref", "HEAD", branch_ref, cwd=clone)

    r = git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}", cwd=clone, check=False)
    if r.returncode != 0:
        sys.exit(f"Ошибка: коммит/ревизия {base} не найдена в {repo} (ветка {branch})")
    base_sha = r.stdout.strip()
    base_short = git("rev-parse", "--short", base_sha, cwd=clone).stdout.strip()

    end_sha = end_short = ""
    if end_rev:
        r = git("rev-parse", "--verify", "--quiet", f"{end_rev}^{{commit}}", cwd=clone, check=False)
        if r.returncode != 0:
            sys.exit(f"Ошибка: конечная ревизия {end_rev} не найдена в {repo}")
        end_sha = r.stdout.strip()
        end_short = git("rev-parse", "--short", end_sha, cwd=clone).stdout.strip()
    tip = end_sha or branch_ref
    tip_label = end_short or branch

    if git("merge-base", "--is-ancestor", base_sha, tip, cwd=clone, check=False).returncode != 0:
        print(f"Внимание: {base_short} не является предком {tip_label}; "
              f"диапазон может включать несвязанную историю", file=sys.stderr)

    count = int(git("rev-list", "--count", f"{base_sha}..{tip}", cwd=clone).stdout)
    if count == 0:
        sys.exit(f"Нет коммитов в диапазоне {base_short}..{tip_label}")

    raw = git("log", "--date=short", "--format=%H%x1f%an%x1f%cd%x1f%B%x1e",
              f"{base_sha}..{tip}", cwd=clone).stdout
    commits = []
    for rec in raw.split("\x1e"):
        rec = rec.lstrip("\n")
        if not rec.strip():
            continue
        sha, author, date, msg = rec.split("\x1f", 3)
        subject, _, body = msg.partition("\n")
        body = rn.demote_headings(body.strip("\n"), top=4, close_fence=True) if body.strip() else ""
        commits.append((sha, author, date, subject.strip(), body))

    suffix = f"{base_short}_to_{end_short}" if end_rev else base_short
    out = Path(pos[2]) if len(pos) > 2 else \
        Path(opts["--output-dir"]) / f"{slug}_commits_from_{suffix}.md"

    months = {}
    for c in commits:
        months.setdefault(c[2][:7], []).append(c)

    parts = [
        f"# {repo} — changelog из коммитов\n\n"
        f"Диапазон: {base_short}..{tip_label} (базовый коммит не включён).\n"
        f"Коммитов: {len(commits)}. Даты: {commits[-1][2]} … {commits[0][2]}.\n"
        f"Источник: https://github.com/{repo}"
    ]
    size = len(parts[0])
    spans = []
    separator = "\n\n---\n\n"
    for month, cs in months.items():
        entries = []
        month_header = f"## {month}\n\n"
        size += len(separator) + len(month_header)
        for sha, author, date, subject, body in cs:
            entry = (f"### {subject}\n\n"
                     f"[{sha[:7]}](https://github.com/{repo}/commit/{sha}) — {author}, {date}")
            if body:
                entry += f"\n\n{body}"
            spans.append((size, size + len(entry)))
            size += len(entry) + 2
            entries.append(entry)
        size -= 2
        parts.append(month_header + "\n\n".join(entries))

    out.parent.mkdir(parents=True, exist_ok=True)
    document = (separator.join(parts) + "\n").encode("utf-8")
    out.write_bytes(document)
    if split_index:
        index = {"sha256": hashlib.sha256(document).hexdigest(), "spans": spans}
        out.with_suffix(out.suffix + ".split.json").write_text(json.dumps(index) + "\n")
    print(f"Готово: {len(commits)} коммитов -> {out}", file=sys.stderr)


if __name__ == "__main__":
    main()
