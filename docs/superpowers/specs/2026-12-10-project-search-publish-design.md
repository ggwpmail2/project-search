# Project Search — Этап 5: публикация (дизайн)

## Зачем

Проект работает локально, но установка и MCP-конфиги зашиты на домашние пути и
исходный клон. Этап 5 делает его устанавливаемым как обычный инструмент и
готовым к публичному GitHub-репозиторию: имя, лицензия, установка без `/home/...`,
примеры для трёх сценариев и переход с `codesearch`/`textsearch`.

## Цели

- Публичный репозиторий `ggwpmail2/project-search`, имя остаётся `project-search`.
- Лицензия MIT; `LICENSE` и метаданные в `pyproject.toml`.
- Установка одной командой без клона и без абсолютных путей:
  `uv tool install "project-search @ git+https://github.com/ggwpmail2/project-search"`.
- Консольная команда `project-search` (CLI, `serve`, `mcp`) из установленного пакета.
- MCP-конфиги всех клиентов используют `project-search mcp` вместо
  `uv run --project /home/... python /home/.../mcp_server.py`.
- README: установка, три сценария (код, книга/заметки, wiki/смешанный),
  миграция с `codesearch` и `textsearch`, откат на клон.

## Не-цели

- PyPI и `.mcpb`-пакет — позже, после стабилизации имени/API.
- Переписывание движка или смена формата реестра/индекса.
- Автоматический импорт старых конфигов: миграция — командами из README.
- Поддержка Python < 3.12 и Windows-инсталлятора.

## Подходы

1. **Hatchling + flat-модули (выбран).** `[project.scripts] project-search =
"project_search:main"`; wheel собирается hatchling с `only-include` для
   `project_search.py`, `mcp_server.py`, `panel.html`, `panel.js`, чтобы файлы
   лежали рядом в site-packages (`Path(__file__).with_name(...)` продолжает
   работать). Минимум изменений, установка из git работает.
2. **Перенос кода в пакет `project_search/`.** Чище для будущего, но большой
   рефакторинг импортов, тестов и MCP-путей; риск сломать Этапы 1–4.
3. **Только wrapper-скрипты поверх клона.** Не требует сборки, но не даёт
   `uv tool install` и оставляет зависимость от пути к репозиторию.

Для публикации рассматривались GitHub-only, GitHub+PyPI и приватный вариант;
выбран GitHub-only: PyPI-имя `project-search` может быть занято, а `.mcpb`
пока не нужен.

## Решения

- `pyproject.toml`: build-system hatchling; `[project.scripts]`;
  `license = "MIT"`; `license-files = ["LICENSE"]`; версия остаётся `0.1.0`;
  добавить `readme = "README.md"` и `description`.
- `LICENSE`: стандартный MIT, copyright `2026 ggwpmail2`.
- MCP-примеры: локальная команда `project-search mcp`; для приложений без PATH —
  абсолютный путь из `which project-search`. Клон-вариант (`uv run --project ...`)
  остаётся запасным и явно помечен.
- Три сценария: (а) код-репозиторий; (б) книга/заметки; (в) wiki или смешанный
  проект с code+wiki; для каждого — `add`, `index`, `search`, MCP.
- Миграция: старые `codesearch`/`textsearch` не удаляются; в README — таблица
  соответствия (code → `--kind code`, book → `--kind text`, wiki → `--kind wiki`)
  и команды `add`/`index`, затем замена MCP-сервера на `project-search`.
- Проверка установки: `uv build`, установка wheel в чистый venv/tool и запуск
  `project-search --help`, `serve` со статикой панели, `mcp` handshake.

## Ограничения

- Сборка офлайн не требуется; сеть нужна только `uv tool install` из git.
- Панель и MCP-файлы должны попадать в wheel: без них `serve`/`mcp` сломаются
  после установки.
- Не менять поведение CLI/API/движка; все 262 теста остаются зелёными.
- Секреты и домашние пути не попадают в пакет/документацию.

## Проверка

- `uv build` собирает wheel и sdist.
- `uv tool install --force <wheel>` в изолированном окружении; `project-search
--help`, `status`, `serve` отдаёт `panel.html`, `mcp` отвечает на initialize.
- Тест в наборе: `project_search` имеет консольную точку входа (`pyproject`),
  а `main(["selftest"])` работает без установки.
- README: ни одного `/home/...` в инструкциях установки; три сценария и
  миграция проверены командами.

## Уточнения после builder-check

- README — русский. Эмбеддинги: основной путь — облачный OpenAI-совместимый
  endpoint через `providers add` + `api_key_env`; локальный llama.cpp описан
  опционально и обобщённо (без домашних скриптов). Реранкер везде опционален.
- CI: минимальный GitHub Actions (`uv run pytest -q`, `uv build`).
- История не переписывается. Внутренние `docs/superpowers` остаются как запись
  разработки; единственный реальный домашний путь в старом дизайне заменяется
  на нейтральный. Force-push не делается.
- Публикация (push/тег) — отдельный шаг после локальной приёмки и с явным
  подтверждением.
