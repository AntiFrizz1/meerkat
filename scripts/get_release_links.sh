#!/usr/bin/env bash
# Ссылки на release notes любого GitHub-репозитория для версий >= заданной.
# Если заданной версии нет среди релизов, точкой старта становится ближайшая
# более старая (с предупреждением). Сначала GitHub API, при отказе — HTML.
# Просматривает все страницы: GitHub сортирует релизы по дате публикации.
# Использование: ./get_release_links.sh <repo> <версия|A..B> [выходной_файл] [--output-dir DIR]
#   <repo>: https://github.com/owner/repo, github.com/owner/repo или owner/repo
#   <версия|A..B>: одна версия (все >= неё) или диапазон A..B (включительно);
#     если B нет среди релизов — включаются все существующие <= B (с ворнингом)
#   --output-dir DIR — каталог результатов по умолчанию (по умолчанию output)
#   MODE=api|html|auto (по умолчанию auto) — принудительный выбор пути
#   LOCAL_PAGE1=путь — уже скачанная страница releases ЭТОГО репозитория
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
NOTES="$SCRIPT_DIR/release_notes.py"

usage() {
  echo "Использование: $0 <repo> <версия|A..B> [выходной_файл] [--output-dir DIR]" >&2
  echo "  например: $0 https://github.com/taocpp/PEGTL 3.2.0 --output-dir notes" >&2
  echo "            $0 https://github.com/taocpp/PEGTL 3.2.0..4.0.0" >&2
  exit 1
}

OUT_DIR="output"
pos=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --output-dir) [[ $# -ge 2 ]] || { echo "Нет значения для $1" >&2; usage; }; OUT_DIR="$2"; shift 2 ;;
    --output-dir=*) OUT_DIR="${1#*=}"; shift ;;
    -h|--help) usage ;;
    -*) echo "Неизвестный флаг: $1" >&2; usage ;;
    *) pos+=("$1"); shift ;;
  esac
done
set -- "${pos[@]}"

[[ $# -ge 2 ]] || usage
RAW_REPO="$1"
RANGE="$2"
range=$(python3 "$NOTES" range "$RANGE") || usage
read -r RANGE_SUFFIX WANT END <<< "$range"

r="${RAW_REPO#http://}"; r="${r#https://}"
r="${r#github.com/}"; r="${r%/}"
owner="${r%%/*}"; rest="${r#*/}"; name="${rest%%/*}"; name="${name%.git}"
if [[ "$r" != */* || ! "$owner" =~ ^[A-Za-z0-9_.-]+$ || ! "$name" =~ ^[A-Za-z0-9_.-]+$ ]]; then
  echo "Не удалось разобрать ссылку на репозиторий: $RAW_REPO" >&2
  usage
fi
REPO="$owner/$name"

OUT="${3:-$OUT_DIR/${REPO//\//_}_links_from_${RANGE_SUFFIX}.txt}"
MODE="${MODE:-auto}"
LOCAL_PAGE1="${LOCAL_PAGE1:-}"

TMPDIR_WORK=$(mktemp -d)
trap 'rm -rf "$TMPDIR_WORK"' EXIT

curl_retry() {
  local attempt out
  for attempt in 1 2 3; do
    if out=$(curl "$@"); then
      printf '%s' "$out"
      return 0
    fi
    if (( attempt < 3 )); then
      echo "Повтор $((attempt + 1))/3: $*" >&2
      sleep $((attempt * 2))
    fi
  done
  return 1
}

fetch_api() {
  local page=1 status count body
  local pages=()
  while :; do
    body="$TMPDIR_WORK/api_$page.json"
    status=$(curl_retry -sS -o "$body" -w '%{http_code}' \
      -H 'Accept: application/vnd.github+json' \
      "https://api.github.com/repos/$REPO/releases?per_page=100&page=$page") || {
        echo "API: сетевая ошибка на странице $page" >&2; return 1; }
    if [[ "$status" != 200 ]]; then
      echo "API: HTTP $status на странице $page (вероятно, rate limit)" >&2
      jq -r '.message // empty' "$body" >&2 2>/dev/null || true
      return 1
    fi
    count=$(jq 'if type == "array" then length else error("expected an array") end' "$body") || {
      echo "API: битый JSON на странице $page" >&2; return 1; }
    pages+=("$body")
    (( count < 100 )) && break
    page=$((page + 1))
  done
  jq -s 'add' "${pages[@]}" > "$TMPDIR_WORK/releases.json"
}

fetch_html() {
  local page=2 total p1="$TMPDIR_WORK/page1"
  HTML_PAGES=("$p1")
  if [[ -n "$LOCAL_PAGE1" && -f "$LOCAL_PAGE1" ]] && grep -qiF "/$REPO/releases" "$LOCAL_PAGE1"; then
    echo "HTML: страница 1 из локального файла $LOCAL_PAGE1" >&2
    cp "$LOCAL_PAGE1" "$p1"
  else
    if [[ -n "$LOCAL_PAGE1" && -f "$LOCAL_PAGE1" ]]; then
      echo "HTML: $LOCAL_PAGE1 не содержит релизов $REPO — игнорирую" >&2
    fi
    echo "HTML: качаю страницу 1" >&2
    curl_retry -sSfL "https://github.com/$REPO/releases" -o "$p1" || return 1
  fi
  total=$(grep -oP 'data-total-pages="\K[0-9]+' "$p1" | head -1 || true)
  total=${total:-1}
  echo "HTML: всего страниц: $total" >&2
  while (( page <= total )); do
    echo "HTML: качаю страницу $page/$total" >&2
    curl_retry -sSfL "https://github.com/$REPO/releases?page=$page" -o "$TMPDIR_WORK/page$page" || return 1
    HTML_PAGES+=("$TMPDIR_WORK/page$page")
    page=$((page + 1))
  done
}

if [[ "$MODE" != html ]]; then
  if fetch_api; then
    echo "Источник: GitHub API" >&2
    python3 "$NOTES" select-links api "$REPO" "$WANT" "$END" "$OUT" "$TMPDIR_WORK/releases.json"
    if [[ -n "${RELEASES_JSON:-}" ]]; then
      cp "$TMPDIR_WORK/releases.json" "$RELEASES_JSON"
    fi
    exit 0
  fi
  if [[ "$MODE" == api ]]; then
    echo "API не сработал, MODE=api — fallback отключён" >&2
    exit 1
  fi
  echo "API не сработал, перехожу на HTML-парсинг" >&2
fi
fetch_html || { echo "HTML-путь тоже не сработал" >&2; exit 1; }
echo "Источник: HTML-страницы" >&2
python3 "$NOTES" select-links html "$REPO" "$WANT" "$END" "$OUT" "${HTML_PAGES[@]}"
