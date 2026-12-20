#!/usr/bin/env bash
# Ссылки на release notes любого GitHub-репозитория для версий >= заданной.
# Если заданной версии нет среди релизов, точкой старта становится ближайшая
# более старая (с предупреждением). Сначала GitHub API, при отказе — HTML.
# Страницы качаются только до точного совпадения с заданной версией (релизы
# идут от новых к старым по дате); если версии нет — просматриваются все.
# Использование: ./get_release_links.sh <repo> <версия|A..B> [выходной_файл] [--output-dir DIR]
#   <repo>: https://github.com/owner/repo, github.com/owner/repo или owner/repo
#   <версия|A..B>: одна версия (все >= неё) или диапазон A..B (включительно);
#     если B нет среди релизов — включаются все существующие <= B (с ворнингом)
#   --output-dir DIR — каталог результатов по умолчанию (по умолчанию output)
#   MODE=api|html|auto (по умолчанию auto) — принудительный выбор пути
#   LOCAL_PAGE1=путь — уже скачанная страница releases ЭТОГО репозитория
set -euo pipefail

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

r="${RAW_REPO#http://}"; r="${r#https://}"
r="${r#github.com/}"; r="${r%/}"
owner="${r%%/*}"; rest="${r#*/}"; name="${rest%%/*}"; name="${name%.git}"
if [[ "$r" != */* || ! "$owner" =~ ^[A-Za-z0-9_.-]+$ || ! "$name" =~ ^[A-Za-z0-9_.-]+$ ]]; then
  echo "Не удалось разобрать ссылку на репозиторий: $RAW_REPO" >&2
  usage
fi
REPO="$owner/$name"

RANGE_SUFFIX="$WANT"
[[ -n "$END" ]] && RANGE_SUFFIX="${WANT}_to_${END}"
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

ACC=""
BOUNDARY_VER=""
BOUNDARY_URL=""
BOUNDARY_KIND=""   # exact | older | пусто = просмотрели все релизы, границы нет
OLDEST_VER=""
OLDEST_URL=""
END_SEEN=0

ver_le() {
  [[ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | head -1)" == "$1" ]]
}

if [[ -n "$END" ]] && ! ver_le "$WANT" "$END"; then
  echo "Ошибка: начало диапазона $WANT новее конца $END" >&2
  exit 1
fi

# Читает строки "ver\turl", копит все WANT <= ver <= END (END пуст = без верха).
# Релизы упорядочены по дате, а не по версии (бэкпорты старых веток выходят
# позже новых), поэтому:
# - ранняя остановка только при точном совпадении с WANT (и, если задан END,
#   после того как END уже встретился — иначе он может оказаться дальше);
# - среди ver < WANT отслеживается максимальная (ближайшая старая), но поиск
#   не останавливается: нужные версии могут встретиться и дальше.
# 0 = точное совпадение найдено; 1 = страница кончилась, совпадения нет.
process_lines() {
  local ver url
  while IFS=$'\t' read -r ver url; do
    if [[ -z "$OLDEST_VER" ]] || ver_le "$ver" "$OLDEST_VER"; then
      OLDEST_VER=$ver; OLDEST_URL=$url
    fi
    if [[ -n "$END" && "$ver" == "$END" ]]; then END_SEEN=1; fi
    if ver_le "$WANT" "$ver" && { [[ -z "$END" ]] || ver_le "$ver" "$END"; }; then
      ACC+="${ver}"$'\t'"${url}"$'\n'
      if [[ "$ver" == "$WANT" ]]; then
        BOUNDARY_VER=$ver; BOUNDARY_URL=$url; BOUNDARY_KIND=exact
        # Если END задан, но ещё не встретился, сканируем дальше: он может
        # быть опубликован раньше WANT и встретиться позже (порядок по дате).
        if [[ -z "$END" ]] || (( END_SEEN )); then
          return 0
        fi
      fi
    elif ver_le "$ver" "$WANT" && { [[ -z "$BOUNDARY_VER" ]] || ver_le "$BOUNDARY_VER" "$ver"; }; then
      BOUNDARY_VER=$ver; BOUNDARY_URL=$url; BOUNDARY_KIND=older
    fi
  done
  return 1
}

reset_acc() { ACC=""; BOUNDARY_VER=""; BOUNDARY_URL=""; BOUNDARY_KIND=""; OLDEST_VER=""; OLDEST_URL=""; END_SEEN=0; }

fetch_api() {
  local page=1 status count body="$TMPDIR_WORK/api_page" lines="$TMPDIR_WORK/api_lines"
  while :; do
    status=$(curl_retry -sS -o "$body" -w '%{http_code}' \
      -H 'Accept: application/vnd.github+json' \
      "https://api.github.com/repos/$REPO/releases?per_page=100&page=$page") || {
        echo "API: сетевая ошибка на странице $page" >&2; return 1; }
    if [[ "$status" != 200 ]]; then
      echo "API: HTTP $status на странице $page (вероятно, rate limit)" >&2
      jq -r '.message // empty' "$body" >&2 2>/dev/null || true
      return 1
    fi
    count=$(jq 'length' "$body") || { echo "API: битый JSON на странице $page" >&2; return 1; }
    jq -r '.[] | (.tag_name | sub("^[^0-9]*"; "") | gsub("_"; ".")) as $v | select($v != "") | $v + "\t" + .html_url' "$body" > "$lines" || return 1
    process_lines < "$lines" && return 0
    (( count < 100 )) && return 0
    page=$((page + 1))
  done
}

extract_lines() {
  grep -oP "href=\"\K/\Q$REPO\E/releases/tag/[^\"]+" "$1" \
    | awk '{u="https://github.com" $0; t=$0; sub(/.*\//,"",t); sub(/^[^0-9]*/,"",t); gsub(/_/,".",t); if (t!="") print t "\t" u}' || true
}

fetch_html() {
  local page=2 total p1="$TMPDIR_WORK/page1" lines="$TMPDIR_WORK/html_lines"
  if [[ -n "$LOCAL_PAGE1" && -f "$LOCAL_PAGE1" ]] && grep -qF "/$REPO/releases" "$LOCAL_PAGE1"; then
    echo "HTML: страница 1 из локального файла $LOCAL_PAGE1" >&2
    cp "$LOCAL_PAGE1" "$p1"
  else
    if [[ -n "$LOCAL_PAGE1" && -f "$LOCAL_PAGE1" ]]; then
      echo "HTML: $LOCAL_PAGE1 не содержит релизов $REPO — игнорирую" >&2
    fi
    echo "HTML: качаю страницу 1" >&2
    curl_retry -sSfL "https://github.com/$REPO/releases" -o "$p1" || return 1
  fi
  extract_lines "$p1" > "$lines"
  process_lines < "$lines" && return 0
  total=$(grep -oP 'data-total-pages="\K[0-9]+' "$p1" | head -1 || true)
  total=${total:-1}
  echo "HTML: всего страниц: $total" >&2
  while (( page <= total )); do
    echo "HTML: качаю страницу $page/$total" >&2
    curl_retry -sSfL "https://github.com/$REPO/releases?page=$page" -o "$TMPDIR_WORK/page" || return 1
    extract_lines "$TMPDIR_WORK/page" > "$lines"
    process_lines < "$lines" && return 0
    page=$((page + 1))
  done
  return 0
}

ok=""
if [[ "$MODE" != html ]]; then
  if fetch_api; then
    ok=1
    echo "Источник: GitHub API" >&2
  else
    if [[ "$MODE" == api ]]; then
      echo "API не сработал, MODE=api — fallback отключён" >&2
      exit 1
    fi
    echo "API не сработал, перехожу на HTML-парсинг" >&2
    reset_acc
  fi
fi
if [[ -z "$ok" ]]; then
  fetch_html || { echo "HTML-путь тоже не сработал" >&2; exit 1; }
  echo "Источник: HTML-страницы" >&2
fi

if [[ "$BOUNDARY_KIND" == older ]]; then
  echo "Внимание: версии $WANT нет среди релизов; использована ближайшая более старая $BOUNDARY_VER" >&2
  ACC+="${BOUNDARY_VER}"$'\t'"${BOUNDARY_URL}"$'\n'
elif [[ -z "$BOUNDARY_KIND" && -n "$ACC" ]]; then
  BOUNDARY_VER=$OLDEST_VER
  echo "Внимание: версии $WANT нет среди релизов и более старых тоже нет; выгружаю все версии начиная с самой старой $BOUNDARY_VER" >&2
fi

if [[ -z "$ACC" ]]; then
  echo "Ошибка: не извлечено ни одной ссылки" >&2
  exit 1
fi

if [[ -n "$END" ]] && (( ! END_SEEN )); then
  top=$(printf '%s' "$ACC" | cut -f1 | sort -V | tail -1)
  echo "Внимание: версии $END нет среди релизов; фактический верх диапазона: $top" >&2
fi

mkdir -p "$(dirname "$OUT")"
printf '%s' "$ACC" | cut -f2 | sort -uV > "$OUT"
n=$(wc -l < "$OUT")
if [[ -n "$END" ]]; then
  echo "Готово: $n ссылок (версии $BOUNDARY_VER … $END) -> $OUT" >&2
else
  echo "Готово: $n ссылок (версии >= $BOUNDARY_VER) -> $OUT" >&2
fi