#!/usr/bin/env python3
"""Нарезка commit-changelog (формат get_commit_changelog.py) на части по N коммитов.

Использование: ./split_commits.py <changelog.md> [--index FILE] [--chunk-size 50] [--out-dir DIR]

С индексом берёт границы коммитов из сборщика. Без индекса читает прежний
Markdown-формат и сверяет число коммитов с шапкой, если оно указано.
Каждая часть — самодостаточный MD со своей шапкой. В stdout — манифест:
путь части, число коммитов, первый/последний хэш и даты.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

META_RE = re.compile(r"^\[([0-9a-f]+)\]\((\S+)\) — (.*), (\d{4}-\d{2}-\d{2})\s*$")
MONTH_RE = re.compile(r"^## [0-9]{4}-[0-9]{2}\s*$")
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
COUNT_RE = re.compile(r"^Коммитов: ([0-9]+)\.", re.M)


def split_blocks(text):
    header, blocks, cur, fence = [], [], None, ""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        previous = header if cur is None else cur
        if (not fence and MONTH_RE.fullmatch(line)
                and lines[i - 2:i] == ["---", ""]
                and lines[i + 1:i + 2] == [""]
                and lines[i + 2:i + 3] and lines[i + 2].startswith("### ")):
            del previous[-2:]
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


def indexed_blocks(document, index_file):
    index = json.loads(index_file.read_text(encoding="utf-8"))
    if hashlib.sha256(document).hexdigest() != index["sha256"]:
        raise ValueError("индекс не соответствует changelog")
    text = document.decode("utf-8")
    spans = index["spans"]
    if not spans:
        raise ValueError("индекс не содержит коммитов")
    header = text[:spans[0][0]].split("\n")
    blocks = []
    previous_end = 0
    for start, end in spans:
        if not (previous_end <= start < end <= len(text)):
            raise ValueError("некорректные границы коммита в индексе")
        block = text[start:end].split("\n")
        if not block[0].startswith("### ") or block_meta(block) == ("?", "?"):
            raise ValueError("некорректная запись коммита в индексе")
        blocks.append(block)
        previous_end = end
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
    ap.add_argument("--index", type=Path)
    ap.add_argument("--chunk-size", type=int, default=50)
    ap.add_argument("--out-dir")
    a = ap.parse_args()
    if a.chunk_size < 1:
        sys.exit("Ошибка: --chunk-size должен быть >= 1")
    src = Path(a.changelog)
    try:
        if a.index:
            header, blocks = indexed_blocks(src.read_bytes(), a.index)
        else:
            header, blocks = split_blocks(src.read_text(encoding="utf-8"))
    except (OSError, KeyError, TypeError, ValueError, IndexError) as error:
        sys.exit(f"Ошибка: {error}")
    if not blocks:
        sys.exit(f"Ошибка: в {src} не найдено ни одного коммита (заголовки '### ')")
    count = COUNT_RE.search("\n".join(header))
    if count and int(count[1]) != len(blocks):
        sys.exit(f"Ошибка: в шапке {count[1]} коммитов, распознано {len(blocks)}. "
                 "Пересоберите changelog с --split-index и передайте индекс через --index.")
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
