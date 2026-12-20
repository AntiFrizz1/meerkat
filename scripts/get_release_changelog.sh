#!/usr/bin/env bash
# Changelog любого GitHub-репозитория: release notes в Markdown для версий >= заданной
# или для диапазона A..B (включительно).
# Использует get_release_links.sh для отбора версий (включая fallback на
# ближайшую старую, если заданной нет). Тела релизов берутся одним запросом к
# списочному API (кэшируются в <owner>_<repo>_releases_cache.json), при отказе
# API — парсингом HTML-страниц релизов (без расхода квоты).
# Использование: ./get_release_changelog.sh <repo> <версия|A..B> [выходной.md]
#                [--output-dir DIR] [--cache-dir DIR]
#   <repo>: https://github.com/owner/repo, github.com/owner/repo или owner/repo
#   <версия|A..B>: одна версия (все >= неё) или диапазон A..B (включительно)
#   --output-dir DIR — каталог результатов (по умолчанию output)
#   --cache-dir DIR — каталог кэшей (по умолчанию cache)
#   MODE=api|html|auto (auto) — путь получения тел релизов
#   REFRESH=1 — обновить кэш тел релизов
#   CACHE=путь — точный файл кэша (перекрывает --cache-dir)
#   LOCAL_PAGE1 — передаётся links-скрипту (см. его описание)
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

usage() {
  echo "Использование: $0 <repo> <версия|A..B> [выходной.md] [--output-dir DIR] [--cache-dir DIR]" >&2
  echo "  например: $0 https://github.com/taocpp/PEGTL 3.2.0 --output-dir notes" >&2
  echo "            $0 https://github.com/taocpp/PEGTL 3.2.0..4.0.0" >&2
  exit 1
}

OUT_DIR="output"
CACHE_DIR="cache"
pos=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --output-dir) [[ $# -ge 2 ]] || { echo "Нет значения для $1" >&2; usage; }; OUT_DIR="$2"; shift 2 ;;
    --output-dir=*) OUT_DIR="${1#*=}"; shift ;;
    --cache-dir) [[ $# -ge 2 ]] || { echo "Нет значения для $1" >&2; usage; }; CACHE_DIR="$2"; shift 2 ;;
    --cache-dir=*) CACHE_DIR="${1#*=}"; shift ;;
    -h|--help) usage ;;
    -*) echo "Неизвестный флаг: $1" >&2; usage ;;
    *) pos+=("$1"); shift ;;
  esac
done
set -- "${pos[@]}"

[[ $# -ge 2 ]] || usage
RAW_REPO="$1"
RANGE="$2"
if [[ "$RANGE" == *..* ]]; then
  WANT="${RANGE%%..*}"; END="${RANGE#*..}"
else
  WANT="$RANGE"; END=""
fi
WANT="${WANT#v}"; END="${END#v}"
[[ "$WANT" =~ ^[0-9]+(\.[0-9]+)*$ ]] || { echo "Неверный формат версии: $2" >&2; usage; }
if [[ -n "$END" && ! "$END" =~ ^[0-9]+(\.[0-9]+)*$ ]]; then
  echo "Неверный формат конечной версии: $2" >&2; usage
fi
if [[ -n "$END" && "$(printf '%s\n%s\n' "$WANT" "$END" | sort -V | head -1)" != "$WANT" ]]; then
  echo "Ошибка: начало диапазона $WANT новее конца $END" >&2
  exit 1
fi

r="${RAW_REPO#http://}"; r="${r#https://}"
r="${r#github.com/}"; r="${r%/}"
owner="${r%%/*}"; rest="${r#*/}"; name="${rest%%/*}"; name="${name%.git}"
if [[ "$r" != */* || ! "$owner" =~ ^[A-Za-z0-9_.-]+$ || ! "$name" =~ ^[A-Za-z0-9_.-]+$ ]]; then
  echo "Не удалось разобрать ссылку на репозиторий: $RAW_REPO" >&2
  usage
fi
REPO="$owner/$name"
SLUG="${REPO//\//_}"

RANGE_SUFFIX="$WANT"
[[ -n "$END" ]] && RANGE_SUFFIX="${WANT}_to_${END}"
OUT="${3:-$OUT_DIR/${SLUG}_changelog_from_${RANGE_SUFFIX}.md}"
MODE="${MODE:-auto}"
CACHE="${CACHE:-$CACHE_DIR/${SLUG}_releases_cache.json}"
REFRESH="${REFRESH:-0}"
mkdir -p "$(dirname "$OUT")" "$(dirname "$CACHE")"
export MODE
export LOCAL_PAGE1="${LOCAL_PAGE1:-}"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
mkdir "$WORK/bodies"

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

"$SCRIPT_DIR/get_release_links.sh" "$RAW_REPO" "$RANGE" "$WORK/links.txt"
sed 's|.*/||' "$WORK/links.txt" > "$WORK/tags.txt"

: > "$WORK/meta.tsv"
missing="$WORK/tags.txt"

if [[ "$MODE" != html ]]; then
  if [[ -f "$CACHE" && "$REFRESH" != 1 ]]; then
    echo "Тела релизов: кэш $CACHE (REFRESH=1 для обновления)" >&2
  else
    echo "Тела релизов: GitHub API (один списочный запрос на 100 релизов)" >&2
    ok=1 page=1
    while :; do
      status=$(curl_retry -sS -o "$WORK/api_page" -w '%{http_code}' \
        -H 'Accept: application/vnd.github+json' \
        "https://api.github.com/repos/$REPO/releases?per_page=100&page=$page") || { ok=0; break; }
      if [[ "$status" != 200 ]]; then
        echo "API: HTTP $status (вероятно, rate limit)" >&2
        ok=0
        break
      fi
      count=$(jq 'length' "$WORK/api_page") || { ok=0; break; }
      cp "$WORK/api_page" "$WORK/page_$page.json"
      (( count < 100 )) && break
      page=$((page + 1))
    done
    if (( ok )); then
      jq -s 'add' "$WORK"/page_*.json > "$WORK/cache_new.json"
      mv "$WORK/cache_new.json" "$CACHE"
    else
      if [[ "$MODE" == api ]]; then
        echo "MODE=api: fallback отключён" >&2
        exit 1
      fi
      echo "API недоступен — тела будут извлечены из HTML-страниц релизов" >&2
      CACHE=""
    fi
  fi
  if [[ -n "$CACHE" ]]; then
    python3 "$SCRIPT_DIR/release_notes.py" from-cache \
      "$CACHE" "$WORK/tags.txt" "$WORK/bodies" "$WORK/meta.tsv" > "$WORK/missing.txt"
    missing="$WORK/missing.txt"
  fi
fi

if [[ "$MODE" == api && -s "$missing" ]]; then
  echo "MODE=api: нет тел релизов для: $(tr '\n' ' ' < "$missing")" >&2
  exit 1
fi

while IFS= read -r tag; do
  [[ -n "$tag" ]] || continue
  echo "HTML: страница релиза $tag" >&2
  curl_retry -sSfL "https://github.com/$REPO/releases/tag/$tag" -o "$WORK/rel.html" || {
    echo "Не удалось скачать страницу релиза $tag" >&2; exit 1; }
  python3 "$SCRIPT_DIR/release_notes.py" html2md "$WORK/rel.html" > "$WORK/rel.json"
  jq -r '.body' "$WORK/rel.json" > "$WORK/bodies/$tag.md"
  printf '%s\t%s\t%s\n' "$tag" "$(jq -r '.date' "$WORK/rel.json")" \
    "https://github.com/$REPO/releases/tag/$tag" >> "$WORK/meta.tsv"
done < "$missing"

python3 "$SCRIPT_DIR/release_notes.py" assemble \
  "$WORK/links.txt" "$WORK/bodies" "$WORK/meta.tsv" "$WANT" "$REPO" "$OUT" "$END"
echo "Готово: $(wc -l < "$WORK/links.txt") релизов -> $OUT" >&2