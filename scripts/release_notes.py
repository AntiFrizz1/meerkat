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
from tempfile import NamedTemporaryFile
from urllib.parse import quote, unquote, urlsplit

GH = "https://github.com"


def extract_body_html(html, cls="markdown-body"):
    class Ex(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=False)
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

        # Этот этап возвращает HTML. Сущности декодирует только Md.
        def handle_entityref(self, name):
            self.handle_data(f"&{name};")

        def handle_charref(self, name):
            self.handle_data(f"&#{name};")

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


FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
HEADING_RE = re.compile(r"^( {0,3})(#{1,6})(?=[ \t]|$)")


def demote_headings(body, top=3, *, close_fence=False):
    # Сдвиг относительно минимального заголовка тела: верхний уровень тела
    # всегда становится top (вложен под родительскую секцию), но не глубже h6.
    lines = body.split("\n")
    fence, min_level = "", 7
    headings = {}
    for i, line in enumerate(lines):
        if marker := FENCE_RE.match(line):
            ticks, info = marker.groups()
            if fence and ticks.startswith(fence) and not info.strip():
                fence = ""
            elif not fence and (ticks[0] == "~" or "`" not in info):
                fence = ticks
            continue
        if not fence and (heading := HEADING_RE.match(line)):
            min_level = min(min_level, len(heading[2]))
            headings[i] = heading
    shift = max(0, top - min_level)
    if shift:
        for i, heading in headings.items():
            lines[i] = heading[1] + "#" * min(6, len(heading[2]) + shift) + lines[i][heading.end():]
    if fence and close_fence:
        lines.append(fence)
    return "\n".join(lines)


VERSION_RE = re.compile(
    r"([0-9]+(?:\.[0-9]+)*)"
    r"(-[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*|\.?[A-Za-z][A-Za-z0-9-]*(?:\.[A-Za-z0-9-]+)*)?"
    r"(?:\+[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)?"
)


def vkey(tag):
    version = tag.rsplit("/", 1)[-1]
    normalized = re.sub(r"^[^0-9]*", "", version).replace("_", ".")
    match = VERSION_RE.fullmatch(normalized)
    if not match:
        return None
    digits, suffix = match.groups()
    core = tuple(map(int, digits.split(".")))
    if not suffix:
        return core, 1, ()
    if re.fullmatch(r"[a-z]{1,2}", suffix) and suffix != "rc":
        # Буквенные патчи OpenSSL: 1.1.1 < 1.1.1a < 1.1.1b.
        return core, 2, (len(suffix), suffix)
    if suffix.startswith("-"):
        suffix = suffix[1:]
    else:
        # Старые теги вроде boost-1.93.0.beta1 и 1.2.3rc2.
        suffix = re.sub(r"^([A-Za-z]+)([0-9]+)(?=\.|$)", r"\1.\2", suffix.removeprefix("."))
    identifiers = suffix.split(".")
    return core, 0, tuple((0, int(x)) if x.isdigit() else (1, x) for x in identifiers)


def cmd_range(raw):
    want, sep, end = raw.partition("..")
    want = re.sub(r"^v(?=[0-9])", "", want)
    end = re.sub(r"^v(?=[0-9])", "", end)
    lower, upper = vkey(want), vkey(end)
    if lower is None or re.search(r"\s", want):
        sys.exit(f"Неверный формат версии: {raw}")
    if sep and (upper is None or re.search(r"\s", end)):
        sys.exit(f"Неверный формат конечной версии: {raw}")
    if upper is not None and lower > upper:
        sys.exit(f"Ошибка: начало диапазона {want} новее конца {end}")
    suffix = f"{want}_to_{end}" if end else want
    print(quote(suffix, safe=""), want, end)


def release_tag(url):
    return unquote(urlsplit(url).path.partition("/releases/tag/")[2])


def release_url(url):
    return GH + quote(urlsplit(url).path, safe="/%")


def html_release_links(repo, pages):
    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.links = {}

        def handle_starttag(self, tag, attrs):
            if tag != "a":
                return
            href = dict(attrs).get("href") or ""
            try:
                parsed = urlsplit(href)
            except ValueError:
                return
            if parsed.netloc and parsed.netloc.lower() != "github.com":
                return
            if parsed.path.casefold().startswith(f"/{repo}/releases/tag/".casefold()):
                self.links.setdefault(release_tag(href), release_url(href))

    parser = Links()
    for path in pages:
        parser.feed(Path(path).read_text(errors="replace"))
    parser.close()
    return parser.links


def cmd_select_links(source, repo, want, end, out, *pages):
    if source == "api":
        releases = json.loads(Path(pages[0]).read_text())
        links = {}
        for release in releases:
            tag = release["tag_name"]
            url = release_url(release["html_url"])
            if release_tag(url) != tag:
                url = f"{GH}/{repo}/releases/tag/{quote(tag, safe='/')}"
            links.setdefault(tag, url)
    else:
        links = html_release_links(repo, pages)

    lower, upper = vkey(want), vkey(end)
    keys = {tag: key for tag in links if (key := vkey(tag)) is not None}
    ordered = sorted(keys, key=keys.get, reverse=True)
    selected = [tag for tag in ordered if keys[tag] >= lower
                and (upper is None or keys[tag] <= upper)]
    if lower not in keys.values():
        older = next((tag for tag in ordered if keys[tag] < lower), None)
        if older:
            print(f"Внимание: версии {want} нет среди релизов; использована ближайшая более старая {older}",
                  file=sys.stderr)
            selected.append(older)
        elif selected:
            print(f"Внимание: версии {want} нет среди релизов и более старых тоже нет; "
                  f"выгружаю все версии начиная с самой старой {selected[-1]}", file=sys.stderr)
    if not selected:
        sys.exit("Ошибка: не извлечено ни одной ссылки")
    if upper is not None and upper not in keys.values():
        print(f"Внимание: версии {end} нет среди релизов; фактический верх диапазона: {selected[0]}",
              file=sys.stderr)
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{links[tag]}\n" for tag in selected))
    print(f"Готово: {len(selected)} ссылок (версии {selected[-1]} … {selected[0]}) -> {out}",
          file=sys.stderr)


def cmd_link_tags(links_file, missing_file=None):
    missing = set(Path(missing_file).read_text().split()) if missing_file else None
    for url in Path(links_file).read_text().splitlines():
        tag = release_tag(url)
        if missing is None:
            print(tag)
        elif tag in missing:
            print(f"{tag}\t{url}")


def body_file(bodies_dir, tag):
    return Path(bodies_dir) / f"{quote(tag, safe='')}.md"


def write_body(bodies_dir, meta, tag, date, url, body):
    body_file(bodies_dir, tag).write_text(body)
    meta.write(f"{tag}\t{date}\t{url}\n")


def read_release_html(path):
    html = Path(path).read_text(errors="replace")
    return {"body": html_to_md(extract_body_html(html)), "date": extract_date(html)}


def cmd_html2md(path):
    print(json.dumps(read_release_html(path), ensure_ascii=False))


def cmd_save_html(path, bodies_dir, meta_file, tag, url):
    release = read_release_html(path)
    with open(meta_file, "a") as meta:
        write_body(bodies_dir, meta, tag, release["date"], url, release["body"])


def cmd_update_cache(fresh_file, cache_file, refresh):
    cache = Path(cache_file)
    fresh = {r["tag_name"]: r for r in json.loads(Path(fresh_file).read_text())}
    if cache.exists() and refresh != "1":
        cached = {r["tag_name"]: r for r in json.loads(cache.read_text())}
        if fresh.keys() <= cached.keys():
            return
        fresh.update(cached)
    with NamedTemporaryFile(mode="w", dir=cache.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            json.dump(list(fresh.values()), tmp, ensure_ascii=False)
            tmp.close()
            tmp_path.replace(cache)
        finally:
            tmp_path.unlink(missing_ok=True)


def cmd_from_cache(cache, tags_file, bodies_dir, meta_file):
    rels = {r["tag_name"]: r for r in json.loads(Path(cache).read_text())}
    with open(meta_file, "a") as meta:
        for tag in Path(tags_file).read_text().split():
            r = rels.get(tag)
            if r is None:
                print(tag)
                continue
            write_body(bodies_dir, meta, tag, (r.get("published_at") or "")[:10],
                       release_url(r["html_url"]), r.get("body") or "")


def cmd_assemble(links_file, bodies_dir, meta_file, want, repo, out_file, end=""):
    meta = {}
    for line in Path(meta_file).read_text().splitlines():
        tag, date, url = line.split("\t")
        meta[tag] = (date, url)
    links = {release_tag(url): url for url in Path(links_file).read_text().splitlines()}
    tags = sorted(links, key=lambda tag: vkey(tag) or ((), 0, ()), reverse=True)
    requested = f"Запрошены версии {want} … {end}." if end else f"Запрошены версии >= {want}."
    parts = [
        f"# {repo} — changelog\n\n"
        f"{requested} Фактический диапазон: {tags[-1]} … {tags[0]}.\n"
        f"Источник: [GitHub Releases](https://github.com/{repo}/releases)."
    ]
    for tag in tags:
        date, url = meta.get(tag, ("", links[tag]))
        if release_tag(url) != tag:
            url = links[tag]
        body = body_file(bodies_dir, tag).read_text().strip()
        body = demote_headings(body) if body else "_Release notes отсутствуют._"
        head = f"## {tag}" + (f" — {date}" if date else "")
        parts.append(f"{head}\n\n[Страница релиза]({url})\n\n{body}")
    Path(out_file).write_text("\n\n---\n\n".join(parts) + "\n")


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    {"range": cmd_range, "select-links": cmd_select_links, "link-tags": cmd_link_tags,
     "html2md": cmd_html2md, "save-html": cmd_save_html, "update-cache": cmd_update_cache,
     "from-cache": cmd_from_cache, "assemble": cmd_assemble}[cmd](*args)
