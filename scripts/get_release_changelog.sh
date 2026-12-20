#!/usr/bin/env bash
# Changelog любого GitHub-репозитория: release notes в Markdown для версий >= заданной
# или для диапазона A..B (включительно).
# Использует get_release_links.sh для отбора версий (включая fallback на
# ближайшую старую, если заданной нет). Тела релизов берутся из тех же
# страниц API и кэшируются в <owner>_<repo>_releases_cache.json. Если в API
# и кэше нет нужных данных, скрипт обращается к HTML-страницам релизов.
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
NOTES="$SCRIPT_DIR/release_notes.py"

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
SLUG="${REPO//\//_}"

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

RELEASES_JSON="$WORK/releases.json" "$SCRIPT_DIR/get_release_links.sh" "$RAW_REPO" "$RANGE" "$WORK/links.txt"
python3 "$NOTES" link-tags "$WORK/links.txt" > "$WORK/tags.txt"

: > "$WORK/meta.tsv"
missing="$WORK/tags.txt"

if [[ "$MODE" != html ]]; then
  if [[ -f "$WORK/releases.json" ]]; then
    python3 "$NOTES" update-cache "$WORK/releases.json" "$CACHE" "$REFRESH"
  fi
  if [[ -f "$CACHE" && ( -f "$WORK/releases.json" || "$REFRESH" != 1 ) ]]; then
    echo "Тела релизов: кэш $CACHE (REFRESH=1 для обновления)" >&2
    python3 "$NOTES" from-cache \
      "$CACHE" "$WORK/tags.txt" "$WORK/bodies" "$WORK/meta.tsv" > "$WORK/missing.txt"
    missing="$WORK/missing.txt"
  fi
fi

if [[ "$MODE" == api && -s "$missing" ]]; then
  echo "MODE=api: нет тел релизов для: $(tr '\n' ' ' < "$missing")" >&2
  exit 1
fi

if [[ -s "$missing" ]]; then
  python3 "$NOTES" link-tags "$WORK/links.txt" "$missing" > "$WORK/missing.tsv"
  while IFS=$'\t' read -r tag url; do
    echo "HTML: страница релиза $tag" >&2
    curl_retry -sSfL "$url" -o "$WORK/rel.html" || {
      echo "Не удалось скачать страницу релиза $tag" >&2; exit 1; }
    python3 "$NOTES" save-html "$WORK/rel.html" "$WORK/bodies" "$WORK/meta.tsv" "$tag" "$url"
  done < "$WORK/missing.tsv"
fi

python3 "$NOTES" assemble \
  "$WORK/links.txt" "$WORK/bodies" "$WORK/meta.tsv" "$WANT" "$REPO" "$OUT" "$END"
echo "Готово: $(wc -l < "$WORK/links.txt") релизов -> $OUT" >&2
