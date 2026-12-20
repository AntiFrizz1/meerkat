#!/usr/bin/env bash
# Зеркалирует скиллы из репы (.qwen/skills/) в глобальный стор (~/.agents/skills/)
# и прописывает симлинки, чтобы скиллы видели другие харнесы.
#
# Репа (.qwen/skills/) — источник истины; ~/.agents/skills/ — зеркало.
# Симлинки ~/.qwen/skills/<name>, ~/.claude/skills/<name> указывают на зеркало
# через относительный путь ../../.agents/skills/<name> — так же, как у остальных
# скиллов на этой машине.
#
# Использование:
#   scripts/publish_skills.sh            # все скиллы, симлинки в ~/.qwen (Qwen Code)
#   scripts/publish_skills.sh --check    # только показать рассинхрон (exit 1)
#   scripts/publish_skills.sh --claude   # плюс симлинки в ~/.claude/skills
#   scripts/publish_skills.sh --all      # симлинки во все харнесы (qwen + claude)
#   scripts/publish_skills.sh --skills "a b"   # только выбранные скиллы
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC_ROOT="$REPO_ROOT/.qwen/skills"
AGENTS_DIR="$HOME/.agents/skills"
QWEN_DIR="$HOME/.qwen/skills"
CLAUDE_DIR="$HOME/.claude/skills"

CHECK=0
SKILLS=()
for skill_dir in "$SRC_ROOT"/*; do
  if [[ -f "$skill_dir/SKILL.md" ]]; then
    SKILLS+=("${skill_dir##*/}")
  fi
done
# Целевые харнес-директории для симлинков. По умолчанию — только Qwen Code.
LINK_DIRS=("$QWEN_DIR")
ALL_HARNESSES=("$QWEN_DIR" "$CLAUDE_DIR")   # сюда же добавляй новые харнесы

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check|-n|--dry-run) CHECK=1 ;;
    --claude) LINK_DIRS+=("$CLAUDE_DIR") ;;
    --all) LINK_DIRS=("${ALL_HARNESSES[@]}") ;;
    --skills) shift; read -r -a SKILLS <<< "${1:-}" ;;
    -h|--help) awk 'NR>1 && /^#/{sub(/^# ?/,"");print;next} !/^#/{exit}' "$0"; exit 0 ;;
    *) echo "Неизвестный аргумент: $1 (см. --help)" >&2; exit 2 ;;
  esac
  shift
done

# Убирает дубли, если --claude задан вместе с --all.
mapfile -t LINK_DIRS < <(printf '%s\n' "${LINK_DIRS[@]}" | awk '!seen[$0]++')

drift=0

# Проверяет/чинит относительный симлинк <link> -> <rel-target>.
ensure_link() {  # <$1 link-path> <$2 relative-target>
  local link="$1" rel="$2"
  if [[ -L "$link" ]]; then
    [[ "$(readlink "$link")" == "$rel" ]] && return 0
    if [[ "$CHECK" -eq 1 ]]; then echo "РАССИНХРОН: симлинк $link -> $(readlink "$link") (ожидалось $rel)"; drift=1; return 0; fi
    ln -sfn "$rel" "$link"; echo "ИСПРАВЛЕНО: $link -> $rel"; drift=1; return 0
  elif [[ -e "$link" ]]; then
    echo "ВНИМАНИЕ: $link — не симлинск (реальный каталог/файл), пропускаю. Разберитесь вручную." >&2
    drift=1; return 0
  fi
  if [[ "$CHECK" -eq 1 ]]; then echo "РАССИНХРОН: нет симлинка $link"; drift=1; return 0; fi
  mkdir -p "$(dirname "$link")"; ln -s "$rel" "$link"; echo "СОЗДАН: $link -> $rel"; drift=1
}

for name in "${SKILLS[@]}"; do
  src="$SRC_ROOT/$name"
  dst="$AGENTS_DIR/$name"
  if [[ ! -f "$src/SKILL.md" ]]; then
    echo "ПРОПУСК: в репе нет $src/SKILL.md" >&2; drift=1; continue
  fi

  if [[ "$CHECK" -eq 1 ]]; then
    if diff -rq -- "$src" "$dst" >/tmp/pubskills.$$ 2>&1; then
      echo "синхронно: $name"
    else
      echo "РАССИНХРОН: ~/.agents/skills/$name отличается от репы:"
      sed 's/^/    /' /tmp/pubskills.$$
      drift=1
    fi
    rm -f /tmp/pubskills.$$
  else
    rsync -a --delete -- "$src/" "$dst/"
    echo "ОБНОВЛЕНО зеркало: $dst"
  fi

  # симлинк в каждую выбранную харнес-директорию
  for d in "${LINK_DIRS[@]}"; do
    ensure_link "$d/$name" "../../.agents/skills/$name"
  done
done

echo
if [[ "$CHECK" -eq 1 ]]; then
  if [[ "$drift" -eq 0 ]]; then
    echo "Глобально синхронно с репой."
  else
    echo "Есть рассинхрон. Запусти scripts/publish_skills.sh (без --check)." >&2
    exit 1
  fi
else
  disp=()
  for d in "${LINK_DIRS[@]}"; do
    if [[ "$d" == "$HOME"/* ]]; then disp+=("~/${d#"$HOME"/}"); else disp+=("$d"); fi
  done
  echo "Готово. Симлинки проставлены в: ${disp[*]}"
  exit 0
fi
