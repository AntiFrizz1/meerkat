# meerkat — changelog-скрипты

Набор скриптов для сбора release notes библиотек в единый Markdown-changelog:
с GitHub (API + HTML-fallback без квоты), напрямую с сайтов проектов (boost.org)
и из коммитов репозитория (локальный git-клон, без квот API).

## Возможности

- Отбор всех версий **>= заданной** (включительно) или **диапазона `A..B`** (обе границы включительно), новые сверху.
- Несуществующая начальная версия → старт с **ближайшей более старой** + обязательный ворнинг.
- Несуществующая конечная B → включаются все существующие версии **≤ B** + ворнинг с фактическим верхом диапазона.
- Полный просмотр страниц списка релизов. GitHub сортирует их по дате, поэтому нужная версия может оказаться на любой странице.
- GitHub API с автоматическим fallback на HTML при rate limit (60 запросов/час без токена) или сетевой ошибке.
- Кэш тел релизов по репозиториям. Скрипт использует одни и те же API-страницы для отбора и добавления новых тел в кэш.
- Сравнение версий с учётом SemVer prerelease, префиксов (`v`, `openssl-`, `pegtl-`, `boost-`), подчёркиваний (`OpenSSL_1_1_1` → `1.1.1`), буквенных патчей OpenSSL и четырёхсегментных версий Boost. В ссылках и заголовках сохраняются полные теги, включая `release/1.2.0`.
- HTML→Markdown конвертер на stdlib Python: списки, код-блоки с языком, таблицы, ссылки, emoji, GitHub-alerts.
- Changelog из коммитов после заданного (для репозиториев без релизов): облегчённый git-клон без файлов, полные сообщения коммитов, группировка по месяцам.

## Требования

- bash, curl, jq, GNU grep
- python3 (только стандартная библиотека)
- git (для changelog из коммитов)

## Структура

```
scripts/                        рабочие скрипты
output/                         результаты прогонов (в git не попадает)
cache/                          кэши тел релизов и облегчённые git-клоны (в git не попадает)
.qwen/skills/site-changelog/    скилл: методология сбора changelog с сайтов/GitHub
.qwen/skills/upgrade-analysis/  скилл: делегирование анализа обновления субагентам
```

## Использование

### Ссылки на release notes (GitHub)

```bash
scripts/get_release_links.sh <repo> <версия|A..B> [выходной_файл] [--output-dir DIR]
# <repo>: https://github.com/owner/repo, github.com/owner/repo, owner/repo, owner/repo.git
scripts/get_release_links.sh https://github.com/fmtlib/fmt 11.1.0
scripts/get_release_links.sh https://github.com/fmtlib/fmt 11.0.0..12.0.0
```

### Changelog с GitHub

```bash
scripts/get_release_changelog.sh <repo> <версия|A..B> [выходной.md] [--output-dir DIR] [--cache-dir DIR]
scripts/get_release_changelog.sh https://github.com/nlohmann/json 3.11.3
scripts/get_release_changelog.sh https://github.com/fmtlib/fmt 11.0.0..12.0.0
```

Переменные окружения:
- `MODE=api|html|auto` (по умолчанию `auto`) — принудительный путь получения данных;
- `REFRESH=1` — обновить уже сохранённые тела релизов. Новые релизы добавляются в кэш автоматически;
- `CACHE=путь` — точный файл кэша (перекрывает `--cache-dir`);
- `LOCAL_PAGE1=путь` — уже скачанная HTML-страница releases этого репозитория (переиспользуется как страница 1).

### Changelog Boost с boost.org

GitHub-релизы boostorg/boost пусты — настоящие notes публикуются на boost.org:

```bash
scripts/get_boost_changelog.py <версия|A..B> [выходной.md] [--output-dir DIR]
scripts/get_boost_changelog.py 1.92.0
scripts/get_boost_changelog.py 1.90.0..1.92.0
```

Список версий берётся с `boost.org/releases/latest/` (доступна история с 1.16.1),
тела — со страниц `/releases/<версия>/`. Ретраи с backoff, сбой одной версии не прерывает сборку.

### Changelog из коммитов (git)

Для репозиториев без релизов (например, scylladb/seastar) или когда нужен диапазон коммитов:

```bash
scripts/get_commit_changelog.py <repo> <base-rev|A..B> [выходной.md] [--output-dir DIR] [--cache-dir DIR] [--branch BRANCH] [--split-index]
scripts/get_commit_changelog.py https://github.com/scylladb/seastar 010e2199ccbbf8412157681a1b1099f61bc8a7cb
scripts/get_commit_changelog.py scylladb/seastar 010e2199..6a3b5f2
```

- `<base-rev|A..B>` — SHA (полный/короткий), тег или любая ревизия, понятная git; либо диапазон ревизий `A..B` (B включается, A — нет). Без B диапазон идёт до вершины ветки.
- Репозиторий клонируется без рабочих файлов и деревьев (`--bare --filter=tree:0 --single-branch`, у seastar ~5 МБ) в `cache/<owner>_<repo>.commits.git`. При повторном запуске инкрементальный `git fetch` обновляет локальную копию выбранной ветки. Квоты GitHub API не расходуются.
- `--branch` задаёт ветку сравнения. Без флага скрипт определяет ветку по `HEAD` в `origin`. При сетевом сбое скрипт предупреждает об использовании кэша. Если ветка по умолчанию ещё не подтверждена, автоматический режим может использовать локальный `HEAD`.
- Каждый коммит: заголовок-subject, ссылка, автор, дата (коммиттера — когда попал в ветку) и полное сообщение; заголовки внутри тел понижаются под уровень коммита. Группировка по месяцам, новые сверху.
- `--split-index` сохраняет рядом с Markdown файл `<выходной.md>.split.json`. Передайте его в `split_commits.py --index`, чтобы границы пачек брались из записей коммитов.

### Конвертер / хелпер

```bash
python3 scripts/release_notes.py html2md <page.html>    # JSON {"body": md, "date": ...}
```

Также предоставляет `extract_body_html(html, cls)`, `html_to_md`, `demote_headings`, `vkey`
для импорта и субкоманды `from-cache` / `assemble` для GitHub-потока.

## Формат результата

```markdown
# <repo> — changelog

Запрошены версии >= X. Фактический диапазон: A … B.
# (для диапазона: "Запрошены версии X … Y.")
Источник: [GitHub Releases](...)

---

## <tag> — <дата>

[Страница релиза](...)

<release notes, заголовки понижены на уровень>

---
...
```

Пустые notes помечаются явно: `_Release notes отсутствуют._`

## Проверено на

fmtlib/fmt, taocpp/PEGTL, openssl/openssl, boostorg/boost (GitHub и boost.org),
nlohmann/json, boost-ext/sml, Neargye/magic_enum, hanickadot/compile-time-regular-expressions,
libuv/libuv — включая бэкпорты, легаси-теги, beta-версии и реальный rate limit.
Диапазоны `A..B` — на fmtlib/fmt и boostorg/boost (включая несуществующую верхнюю границу).
scylladb/seastar — changelog из коммитов (53 и 385 коммитов после заданного SHA, диапазоны ревизий).

## Известные нюансы

- В HTML-fallback картинки `private-user-images.githubusercontent.com` имеют подписанные URL, живущие ~5 минут; API-тела дают постоянные ссылки.
- boost.org отдаёт историю только с 1.16.1; у `1.91.0.1` notes на сайте нет (заглушка).
- В changelog из коммитов используется дата **коммиттера**, не автора: при ребейзах/мержах авторские даты могут быть сильно старше попадания в ветку. Диапазон `base..branch` — топологический, поэтому отдельные коммиты могут иметь даты раньше базового коммита.

## Скиллы

- `.qwen/skills/site-changelog/` — самодостаточная методология + bundled-конвертер и рабочие
  примеры для написания аналогичного скрипта под любой другой сайт или библиотеку.
- `.qwen/skills/upgrade-analysis/` — делегирование анализа «стоит ли обновляться» фоновым
  субагентам: шаблон ТЗ с обязательными критериями (безопасность, перфоманс, поддержка,
  критичные баги, цена миграции), параллельный режим для больших диапазонов коммитов
  (нарезка по 50, сплиттер в комплекте), синтез и верификация финального вердикта главным потоком.

## Офлайн-тесты

```bash
python3 -m unittest discover -s tests -v
scripts/sync_skill.sh --check
```

Тесты используют временный локальный Git-репозиторий и подмену `curl`.

## Лицензия

MIT — см. [LICENSE](LICENSE).
