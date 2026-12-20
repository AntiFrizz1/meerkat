#!/usr/bin/env bash
# Синхронизирует рабочие скрипты scripts/ с самодостаточными примерами скилла
# site-changelog (.qwen/skills/site-changelog/scripts/).
#
# Репо — источник истины. Примеры в скилле отличаются от репозитных скриптов
# ровно двумя вещами: способом подключить конвертер (import release_notes из
# каталога рядом  ->  import html2md из ../) и именем самого конвертера
# (release_notes.py -> html2md.py). Скрипт переносит эти отличия детерминированно,
# поэтому правки в scripts/ не нужно переносить в скилл руками.
#
# Использование:
#   scripts/sync_skill.sh            # перезаписать примеры из scripts/
#   scripts/sync_skill.sh --check    # только показать, есть ли рассинхрон (exit 1 если есть)
set -euo pipefail

CHECK=0
case "${1:-}" in
  --check|-n|--dry-run) CHECK=1 ;;
  -h|--help)
    sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
    exit 0 ;;
  "") ;;
  *) echo "Неизвестный аргумент: $1 (см. --help)" >&2; exit 2 ;;
esac

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
SKILL_DIR="$REPO_ROOT/.qwen/skills/site-changelog/scripts"
EX_DIR="$SKILL_DIR/examples"

if [[ ! -d "$EX_DIR" ]]; then
  echo "Каталог примеров скилла не найден: $EX_DIR" >&2
  exit 1
fi

# Применяет к файлу замены, превращающие репозный скрипт в пример скилла.
transform_py() {  # python-примеры: подключить конвертер как ../html2md
  sed -E \
    -e 's#^sys\.path\.insert\(0, str\(Path\(__file__\)\.resolve\(\)\.parent\)\)$#sys.path.insert(0, str(Path(__file__).resolve().parent.parent))#' \
    -e 's#^import release_notes as rn$#import html2md as rn#'
}
transform_sh() {  # shell-пример: путь к конвертеру ../html2md.py
  sed -E \
    -e 's#"\$SCRIPT_DIR/release_notes\.py"#"$SCRIPT_DIR/../html2md.py"#g'
}

# source_dest_transform — трансформ пустой означает «копировать как есть».
# Конвертер переименовывается: scripts/release_notes.py -> .../html2md.py.
PAIRS=(
  "scripts/release_notes.py|.qwen/skills/site-changelog/scripts/html2md.py|"
  "scripts/get_release_links.sh|examples/get_release_links.sh|sh"
  "scripts/get_boost_changelog.py|examples/get_boost_changelog.py|py"
  "scripts/get_commit_changelog.py|examples/get_commit_changelog.py|py"
  "scripts/get_release_changelog.sh|examples/get_release_changelog.sh|sh"
)

apply_transform() {  # <$1 source> <$2 kind>  -> stdout
  case "$2" in
    py) transform_py < "$1" ;;
    sh) transform_sh < "$1" ;;
    *)  cat "$1" ;;
  esac
}

changed=0
for pair in "${PAIRS[@]}"; do
  IFS='|' read -r src dest kind <<< "$pair"
  src_path="$REPO_ROOT/$src"
  if [[ "$dest" == examples/* ]]; then
    dest_path="$SKILL_DIR/$dest"
  else
    dest_path="$REPO_ROOT/$dest"
  fi

  if [[ ! -f "$src_path" ]]; then
    echo "ПРОПУСК: нет источника $src" >&2
    changed=1
    continue
  fi

  tmp="$(mktemp)"
  trap 'rm -f "$tmp"' RETURN
  apply_transform "$src_path" "$kind" > "$tmp"

  if cmp -s "$tmp" "$dest_path"; then
    : # уже синхронно
  elif [[ "$CHECK" -eq 1 ]]; then
    echo "РАССИНХРОН: $dest"
    diff -u "$dest_path" "$tmp" --label "скилл: $dest" --label "ожидалось из $src" || true
    changed=1
  else
    cp "$tmp" "$dest_path"
    # сохраняем бит исполняемости для примеров-скриптов
    [[ "$kind" == "sh" || "$src" == *.sh || "$src" == *.py ]] && chmod +x "$dest_path"
    echo "ОБНОВЛЕНО: $dest"
    changed=1
  fi
  rm -f "$tmp"
done

if [[ "$CHECK" -eq 1 ]]; then
  if [[ "$changed" -eq 0 ]]; then
    echo "Синхронно: примеры скилла соответствуют scripts/"
  else
    echo "Найдены отличия. Запусти scripts/sync_skill.sh без --check, чтобы обновить." >&2
    exit 1
  fi
elif [[ "$changed" -eq 0 ]]; then
  echo "Синхронно: изменений не потребовалось."
else
  echo "Готово. Не забудь закоммитить .qwen/skills/site-changelog/"
fi
