#!/usr/bin/env python3
"""Changelog Boost с сайта boost.org: release notes для версий >= заданной
или для диапазона A..B (включительно).

Использование: ./get_boost_changelog.py <версия|A..B> [выходной.md] [--output-dir DIR]

Список версий берётся со страницы https://www.boost.org/releases/latest/,
тела релизов — со страниц /releases/<версия>/. GitHub и его квоты не используются.
Если заданной версии нет среди релизов, точкой старта становится ближайшая
более старая (с предупреждением); если нет конечной B — включаются все
существующие <= B (с предупреждением). Новые версии в файле идут сверху.
"""
import re
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import html2md as rn

BASE = "https://www.boost.org"
UA = {"User-Agent": "Mozilla/5.0 (compatible; release-notes-fetcher)"}


def fetch(url, attempts=3):
    last = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=90) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:
            last = e
            if i + 1 < attempts:
                print(f"Повтор {i + 2}/{attempts} для {url} ({e})", file=sys.stderr)
                time.sleep(2 * (i + 1))
    raise last


def usage():
    sys.exit(f"Использование: {sys.argv[0]} <версия|A..B> [выходной.md] [--output-dir DIR]\n"
             f"  например: {sys.argv[0]} 1.92.0 --output-dir notes\n"
             f"            {sys.argv[0]} 1.90.0..1.92.0")


def main():
    out_dir, pos = "output", []
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--output-dir":
            if i + 1 >= len(args):
                usage()
            out_dir = args[i + 1]
            i += 2
            continue
        if a.startswith("--output-dir="):
            out_dir = a.split("=", 1)[1]
        elif a in ("-h", "--help"):
            usage()
        elif a.startswith("-"):
            sys.exit(f"Неизвестный флаг: {a}")
        else:
            pos.append(a)
        i += 1
    if not pos:
        usage()
    raw = pos[0]
    want_raw, _, end_raw = raw.partition("..")
    want, end = want_raw.lstrip("v"), end_raw.lstrip("v")
    if not re.fullmatch(r"[0-9]+(\.[0-9]+)*", want):
        sys.exit(f"Неверный формат версии: {raw}")
    if end and not re.fullmatch(r"[0-9]+(\.[0-9]+)*", end):
        sys.exit(f"Неверный формат конечной версии: {raw}")
    if end and rn.vkey(want) > rn.vkey(end):
        sys.exit(f"Ошибка: начало диапазона {want} новее конца {end}")
    suffix = f"{want}_to_{end}" if end else want
    out = Path(pos[1]) if len(pos) > 1 else Path(out_dir) / f"boost_changelog_from_{suffix}.md"

    print("Список версий: boost.org/releases/latest/", file=sys.stderr)
    try:
        index = fetch(BASE + "/releases/latest/")
    except Exception as e:
        sys.exit(f"Ошибка: не удалось загрузить список версий с boost.org: {e}")
    versions = sorted(set(re.findall(r'href="/releases/([0-9]+(?:\.[0-9]+)*)/"', index)),
                      key=rn.vkey)
    if not versions:
        sys.exit("Ошибка: не удалось извлечь список версий со страницы boost.org")

    if want in versions:
        start = want
    else:
        older = [v for v in versions if rn.vkey(v) < rn.vkey(want)]
        if older:
            start = older[-1]
            print(f"Внимание: версии {want} нет среди релизов; использована ближайшая более старая {start}",
                  file=sys.stderr)
        else:
            start = versions[0]
            print(f"Внимание: версии {want} нет среди релизов и более старых тоже нет; "
                  f"выгружаю все версии начиная с самой старой {start}", file=sys.stderr)

    selected = [v for v in versions if rn.vkey(v) >= rn.vkey(start)]
    if end:
        selected = [v for v in selected if rn.vkey(v) <= rn.vkey(end)]
        if not selected:
            sys.exit(f"Ошибка: в диапазоне {want} … {end} нет релизов")
        if end not in versions:
            print(f"Внимание: версии {end} нет среди релизов; фактический верх диапазона: {selected[-1]}",
                  file=sys.stderr)
    selected.reverse()  # новые сверху

    requested = f"Запрошены версии {want} … {end}." if end else f"Запрошены версии >= {want}."
    parts = [
        "# Boost — changelog\n\n"
        f"{requested} Фактический диапазон: {selected[-1]} … {selected[0]}.\n"
        f"Источник: [boost.org/releases]({BASE}/releases/)."
    ]
    failures = 0
    for i, v in enumerate(selected, 1):
        url = f"{BASE}/releases/{v}/"
        print(f"Загружаю {v} ({i}/{len(selected)})", file=sys.stderr)
        try:
            html = fetch(url)
            body_html = rn.extract_body_html(html, "markdown-content")
            body_html = re.sub(r'(href|src)="/', rf'\1="{BASE}/', body_html)
            body = rn.html_to_md(body_html).strip()
            body = rn.demote_headings(body) if body else "_Release notes отсутствуют._"
        except Exception as e:
            print(f"Не удалось загрузить {url}: {e}", file=sys.stderr)
            body = f"_Не удалось загрузить release notes: {e}._"
            failures += 1
        parts.append(f"## {v}\n\n[Страница релиза]({url})\n\n{body}")

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n\n---\n\n".join(parts) + "\n")
    print(f"Готово: {len(selected)} релизов -> {out}"
          + (f" (с ошибками загрузки: {failures})" if failures else ""), file=sys.stderr)
    if failures == len(selected):
        sys.exit(1)


if __name__ == "__main__":
    main()
