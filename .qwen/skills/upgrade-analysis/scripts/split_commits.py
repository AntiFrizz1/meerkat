#!/usr/bin/env python3
"""Нарезка commit-changelog (формат get_commit_changelog.py) на части по N коммитов.

Использование: ./split_commits.py <changelog.md> [--chunk-size 50] [--out-dir DIR]

Режет только по заголовкам верхнего уровня "### " (коммиты), игнорируя строки
внутри код-блоков; заголовки месяцев "## " отбрасываются (дата есть у каждого
коммита). Каждая часть — самодостаточный MD со своей шапкой. В stdout — манифест:
путь части, число коммитов, первый/последний хэш и даты.
"""
import argparse
import re
import sys
from pathlib import Path

META_RE = re.compile(r"^\[([0-9a-f]+)\]\((\S+)\) — (.*), (\d{4}-\d{2}-\d{2})\s*$")
MONTH_RE = re.compile(r"^## [0-9]{4}-[0-9]{2}\s*$")
FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")


def split_blocks(text):
    header, blocks, cur, fence = [], [], None, ""
    for line in text.split("\n"):
        if not fence and MONTH_RE.fullmatch(line):
            previous = header if cur is None else cur
            while previous and not previous[-1].strip():
                previous.pop()
            if previous and previous[-1] == "---":
                previous.pop()
            if cur is not None:
                blocks.append(cur)
                cur = None
            continue
        if not fence and line.startswith("### "):
            if cur is not None:
                blocks.append(cur)
            cur = [line]
        elif cur is not None:
            cur.append(line)
        else:
            header.append(line)
        marker = FENCE_RE.match(line)
        if marker:
            ticks, info = marker.groups()
            if not fence and (ticks[0] == "~" or "`" not in info):
                fence = ticks
            elif fence and ticks.startswith(fence) and not info.strip():
                fence = ""
    if cur is not None:
        blocks.append(cur)
    return header, blocks


def block_meta(block):
    for line in block[1:4]:
        m = META_RE.match(line)
        if m:
            return m.group(1), m.group(4)
    return "?", "?"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("changelog")
    ap.add_argument("--chunk-size", type=int, default=50)
    ap.add_argument("--out-dir")
    a = ap.parse_args()
    if a.chunk_size < 1:
        sys.exit("Ошибка: --chunk-size должен быть >= 1")
    src = Path(a.changelog)
    text = src.read_text()
    header, blocks = split_blocks(text)
    if not blocks:
        sys.exit(f"Ошибка: в {src} не найдено ни одного коммита (заголовки '### ')")
    title = next((l[2:].strip() for l in header if l.startswith("# ")), src.stem)
    out_dir = Path(a.out_dir) if a.out_dir else src.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    parts = [blocks[i:i + a.chunk_size] for i in range(0, len(blocks), a.chunk_size)]
    width = max(2, len(str(len(parts))))
    for i, part in enumerate(parts, 1):
        metas = [block_meta(b) for b in part]
        first_sha, first_date = metas[0]
        last_sha, last_date = metas[-1]
        body = "\n\n".join("\n".join(b).rstrip() for b in part)
        head = (f"# {title} — часть {i}/{len(parts)}\n\n"
                f"Коммитов в части: {len(part)}. Диапазон части: {first_sha} … {last_sha} "
                f"(даты {first_date} … {last_date}).\n"
                f"Источник: {src.name}. Новые сверху; базовый коммит всего диапазона не включён.\n\n---\n\n")
        out = out_dir / f"{src.stem}_part{i:0{width}d}.md"
        out.write_text(head + body + "\n")
        print(f"{out}\t{len(part)}\t{first_sha} ({first_date})\t{last_sha} ({last_date})")
    print(f"Итого: {len(blocks)} коммитов -> {len(parts)} частей по <= {a.chunk_size}", file=sys.stderr)


if __name__ == "__main__":
    main()
