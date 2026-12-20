#!/usr/bin/env python3
"""Утилиты changelog GitHub-релизов (stdlib):
  html2md <page.html>                                -> JSON {"body": md, "date": "YYYY-MM-DD"}
  from-cache <cache.json> <tags> <dir> <meta>        -> тела из кэша API; печатает недостающие теги
  assemble <links> <dir> <meta> <want> <repo> <out>  -> общий changelog (новые версии сверху)
"""
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

GH = "https://github.com"


def extract_body_html(html, cls="markdown-body"):
    class Ex(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.cap = False
            self.depth = 0
            self.out = []

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if not self.cap:
                if tag == "div" and cls in (a.get("class") or "").split():
                    self.cap = True
                    self.depth = 1
                return
            if tag == "div":
                self.depth += 1
            self.out.append(self.get_starttag_text())

        def handle_endtag(self, tag):
            if not self.cap:
                return
            if tag == "div":
                self.depth -= 1
                if self.depth == 0:
                    self.cap = False
                    return
            self.out.append(f"</{tag}>")

        def handle_data(self, d):
            if self.cap:
                self.out.append(d)

    p = Ex()
    p.feed(html)
    return "".join(p.out)


def extract_date(html):
    m = re.search(r'<relative-time[^>]*datetime="([^"]+)"', html)
    return m.group(1)[:10] if m else ""


class Md(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.lists = []
        self.divs = []
        self.in_pre = False
        self.pre_start = 0
        self.pending_lang = ""
        self.bq = 0
        self.li_first_p = False
        self.href = ""
        self.table = None
        self.cell = None

    def emit(self, s):
        if self.cell is not None:
            self.cell.append(s)
            return
        if self.bq:
            s = s.replace("\n", "\n> ")
        self.out.append(s)

    def handle_starttag(self, tag, attrs):
        if self.in_pre:
            return
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        if tag == "div":
            m = re.search(r"highlight-source-([\w+]+)", " ".join(cls))
            if m:
                self.pending_lang = m.group(1).replace("++", "pp")
            if "markdown-alert" in cls:
                kind = next((c[len("markdown-alert-"):] for c in cls
                             if c.startswith("markdown-alert-")), "note")
                self.divs.append("alert")
                self.bq += 1
                self.out.append(f"\n\n> [!{kind.upper()}]\n> ")
            else:
                self.divs.append("")
            return
        if tag == "table":
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.table.append([])
        elif tag in ("td", "th") and self.table is not None:
            self.cell = []
        elif tag == "pre":
            self.in_pre = True
            self.pre_start = len(self.out)
            self.emit(f"\n\n```{self.pending_lang}\n")
            self.pending_lang = ""
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.emit("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "p":
            if self.lists:
                if not self.li_first_p:
                    self.emit("\n" + "  " * len(self.lists) + "  ")
                self.li_first_p = False
            else:
                self.emit("\n\n")
        elif tag in ("ul", "ol"):
            self.lists.append([tag, 0])
            if len(self.lists) == 1:
                self.emit("\n")
        elif tag == "li":
            if self.lists:
                kind, n = self.lists[-1]
                self.lists[-1][1] = n + 1
                marker = "-" if kind == "ul" else f"{n + 1}."
                self.emit("\n" + "  " * (len(self.lists) - 1) + marker + " ")
                self.li_first_p = True
        elif tag in ("code", "tt"):
            self.emit("`")
        elif tag == "a":
            self.href = a.get("href") or ""
            self.emit("[")
        elif tag in ("strong", "b"):
            self.emit("**")
        elif tag in ("em", "i"):
            self.emit("*")
        elif tag == "br":
            self.emit("  \n")
        elif tag == "hr":
            self.emit("\n\n---\n\n")
        elif tag == "blockquote":
            self.bq += 1
            self.out.append("\n\n> ")
        elif tag == "img":
            alt, src = a.get("alt") or "", a.get("src") or ""
            self.emit(alt if "emoji" in cls else f"![{alt}]({src})")
        elif tag == "input" and "task-list-item-checkbox" in cls:
            self.emit("[x] " if "checked" in a else "[ ] ")

    def handle_endtag(self, tag):
        if self.in_pre:
            if tag == "pre":
                self.in_pre = False
                content = "".join(self.out[self.pre_start + 1:]).strip("\n")
                del self.out[self.pre_start + 1:]
                self.out.append(content)
                self.emit("\n```\n\n")
            return
        if tag in ("td", "th") and self.cell is not None:
            text = re.sub(r"\s+", " ", "".join(self.cell)).strip().replace("|", "\\|")
            self.table[-1].append(text)
            self.cell = None
            return
        if tag == "table" and self.table is not None:
            rows = self.table
            self.table = None
            if rows:
                ncol = max(len(r) for r in rows)
                rows = [r + [""] * (ncol - len(r)) for r in rows]
                lines = ["| " + " | ".join(rows[0]) + " |",
                         "| " + " | ".join(["---"] * ncol) + " |"]
                lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
                self.emit("\n\n" + "\n".join(lines) + "\n\n")
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.emit("\n\n")
        elif tag == "p":
            if not self.lists:
                self.emit("\n\n")
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            if not self.lists:
                self.emit("\n")
        elif tag in ("code", "tt"):
            self.emit("`")
        elif tag == "a":
            href = self.href
            if href.startswith("/"):
                href = GH + href
            self.emit(f"]({href})")
        elif tag in ("strong", "b"):
            self.emit("**")
        elif tag in ("em", "i"):
            self.emit("*")
        elif tag == "blockquote":
            self.bq = max(0, self.bq - 1)
            self.out.append("\n\n")
        elif tag == "div":
            if self.divs and self.divs.pop() == "alert":
                self.bq = max(0, self.bq - 1)
                self.out.append("\n\n")

    def handle_data(self, data):
        if self.in_pre:
            self.out.append(data)
        else:
            self.emit(re.sub(r"\s+", " ", data))

    def result(self):
        md = "".join(self.out)
        md = re.sub(r"[ \t]+\n", "\n", md)
        md = re.sub(r"\n{3,}", "\n\n", md)
        md = re.sub(r"(?m)^([ \t]*(?:-|\d+\.))[ \t]+", r"\1 ", md)
        return md.strip() + "\n"


def html_to_md(body_html):
    p = Md()
    p.feed(body_html)
    return p.result()


def demote_headings(body, top=3):
    # Сдвиг относительно минимального заголовка тела: верхний уровень тела
    # всегда становится top (вложен под родительскую секцию), но не глубже h6.
    lines = body.split("\n")
    fence, min_level = False, 7
    for line in lines:
        if line.lstrip().startswith("```"):
            fence = not fence
        elif not fence:
            m = re.match(r"^(#{1,6}) ", line)
            if m:
                min_level = min(min_level, len(m.group(1)))
    shift = max(0, top - min_level)
    out, fence = [], False
    for line in lines:
        if line.lstrip().startswith("```"):
            fence = not fence
        elif not fence and shift:
            line = re.sub(r"^(#{1,6}) ",
                          lambda m: "#" * min(6, len(m.group(1)) + shift) + " ", line)
        out.append(line)
    return "\n".join(out)


def vkey(tag):
    tag = re.sub(r"^[^0-9]*", "", tag).replace("_", ".")
    return tuple(int(x) if x.isdigit() else 0 for x in tag.split("."))


def cmd_html2md(path):
    html = Path(path).read_text(errors="replace")
    body = html_to_md(extract_body_html(html))
    print(json.dumps({"body": body, "date": extract_date(html)}, ensure_ascii=False))


def cmd_from_cache(cache, tags_file, bodies_dir, meta_file):
    rels = {r["tag_name"]: r for r in json.loads(Path(cache).read_text())}
    bodies, meta = Path(bodies_dir), open(meta_file, "a")
    missing = []
    for tag in Path(tags_file).read_text().split():
        r = rels.get(tag)
        if r is None:
            missing.append(tag)
            continue
        (bodies / f"{tag}.md").write_text(r.get("body") or "")
        meta.write(f"{tag}\t{(r.get('published_at') or '')[:10]}\t{r['html_url']}\n")
    meta.close()
    print("\n".join(missing))


def cmd_assemble(links_file, bodies_dir, meta_file, want, repo, out_file, end=""):
    meta = {}
    for line in Path(meta_file).read_text().splitlines():
        tag, date, url = line.split("\t")
        meta[tag] = (date, url)
    tags = [l.rsplit("/", 1)[-1] for l in Path(links_file).read_text().split()]
    tags.sort(key=vkey, reverse=True)
    requested = f"Запрошены версии {want} … {end}." if end else f"Запрошены версии >= {want}."
    parts = [
        f"# {repo} — changelog\n\n"
        f"{requested} Фактический диапазон: {tags[-1]} … {tags[0]}.\n"
        f"Источник: [GitHub Releases](https://github.com/{repo}/releases)."
    ]
    for tag in tags:
        date, url = meta.get(tag, ("", ""))
        body = (Path(bodies_dir) / f"{tag}.md").read_text().strip()
        body = demote_headings(body) if body else "_Release notes отсутствуют._"
        head = f"## {tag}" + (f" — {date}" if date else "")
        parts.append(f"{head}\n\n[Страница релиза]({url})\n\n{body}")
    Path(out_file).write_text("\n\n---\n\n".join(parts) + "\n")


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    {"html2md": cmd_html2md, "from-cache": cmd_from_cache, "assemble": cmd_assemble}[cmd](*args)