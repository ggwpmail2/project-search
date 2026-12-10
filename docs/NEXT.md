# Состояние и следующий шаг

Обновлено: 2026-12-10, 262 теста (`uv run pytest -q`).

## Сделано

- **Этап 1**: движок `project_search.py` (code/text/wiki, гибридный поиск), реестр,
  SQLite-индекс на проект, CLI, read-only JSON API, панель.
- **MCP**: `mcp_server.py`, инструмент `project_recall` (read-only), команда
  `project-search mcp`; тест JSON-RPC по stdio.
- **Этап 2**: профили `providers.json` (embed/rerank), ключи только из env,
  назначение проектам, безопасный `reindex` со сменой указателя, reranker off без
  переиндексации, API `/api/providers|/api/model|/api/reindex`, вкладка «Модели».
- **Этап 3**: `project_recall` принят во всех шести клиентах — Claude Code/Desktop,
  Codex CLI/Desktop, OpenCode CLI/Desktop. Регистрация: Claude Code `-s user`,
  `~/.codex/config.toml`, `~/.config/opencode/opencode.json`,
  `~/.config/Claude/claude_desktop_config.json` (бэкап `*.bak-project-search`).
  Индексы `kniga`, `plitka`, `plitka-wiki`, `mixed` пересобраны под `local-embed`;
  поиск возвращает `file:lines`.
- **Этап 4**: read-only API `/api/records` и `/api/graph?type=wiki|code|text`,
  вкладки «Записи» (фильтры и пагинация) и «Графы» (зум, перетаскивание,
  просмотр соседей и переход к записям узла). Живая приёмка на `kniga` и `mixed`:
  API проверен через `curl`, панель — в headless Chrome.
- **Этап 5**: пакет `project-search` с лицензией MIT, README с установкой,
  сценариями и миграцией с `codesearch`/`textsearch`. Добавлен workflow CI
  с тестами и сборкой; на GitHub он ещё не запускался и ждёт push.
  Wheel принят локально: `METADATA` без домашних путей; CLI, веб-панель,
  `/api/graph` и MCP `initialize` работают из установленного пакета.

## Важно перед работой

- Локальные серверы: `~/dev/ai/llama/run-embed.sh` (:8086), `run-rerank.sh` (:8087).
- Секреты: только `api_key_env`; API создаёт профили без ключей.

## Известные хвосты (запаркованы)

- Denylist query-параметров неполный (`secret`, `password`, `apikey`); панель
  вырезает query целиком. `providers list` может показать такую query.
- Поиск модели больше не кэшируется: лишний `GET /models` на каждый поиск.
- Панель: браузерный прогон пока только приёмочный; в наборе тестов есть
  node-тесты чистых функций.
- Windows: тесты частично скипаются, живой прогон не делался.
- Wiki-граф отбрасывает неразрешённые ссылки, в том числе когда в ссылке
  стоят пробелы, а в имени файла — дефисы; ghost-узлов для них нет.
- Графы обрезаются до 300 узлов и 2000 рёбер; для графа сущностей предел —
  90 узлов. Панель не показывает, что граф усечён.
- Граф сущностей: пороги числа упоминаний и веса рёбер заданы в коде,
  настроек в панели нет.
- Видимый граф продолжает запрашивать кадры (`requestAnimationFrame`), даже
  когда узлы перестали заметно двигаться.
- Граф кода не разрешает относительные импорты Python (`from . import …`,
  `from .module import …`).
- Wiki-граф и граф кода сопоставляют текст на границах перекрывающихся
  фрагментов после `strip()`; одинаковые обрезанные границы могут быть неоднозначны.
- Wiki-граф: markdown-ссылки с заголовком (`[x](y.md "t")`) не распознаются;
  `.md` без связей не попадают в узлы (узлы отбираются по степени).
- Граф сущностей: перекрытие чанков завышает вес рёбер; полный пересчёт на
  `kniga` — около 1.3 с на запрос.
- `/api/records`/`/api/graph` читают индекс по указателю проекта или свежему
  файлу в кэше; legacy-БД без префикса проекта видны только при `db` в реестре.
- Публикация на PyPI и пакет `.mcpb` для Claude Desktop — после стабилизации
  имени и API.

## Дальше по плану README

1. Публикация на GitHub (push и тег) — после явного подтверждения.
2. После push проверить команду установки из README:
   `uv tool install "project-search @ git+https://github.com/ggwpmail2/project-search"`.
   Пока в `origin/main` нет `[build-system]` и `[project.scripts]`,
   эта команда не установит бинарь `project-search`.

## Модели

- Реализация: `mimo-v2.6-flash`, `gpt-6.2-sol`; ревью: `gpt-6.2-sol`, `glm-5.4`.
- Claude-модели не использовать.
