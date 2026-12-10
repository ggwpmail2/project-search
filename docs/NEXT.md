# Состояние и следующий шаг

Обновлено: 2026-12-10, 226 тестов (`uv run pytest -q`).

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

## Важно перед работой

- Локальные серверы: `~/dev/ai/llama/run-embed.sh` (:8086), `run-rerank.sh` (:8087).
- Секреты: только `api_key_env`; API создаёт профили без ключей.

## Известные хвосты (запаркованы)

- Denylist query-параметров неполный (`secret`, `password`, `apikey`); панель
  вырезает query целиком. `providers list` может показать такую query.
- Поиск модели больше не кэшируется: лишний `GET /models` на каждый поиск.
- Панель: DOM-проводка без браузерных тестов (есть node-тесты чистых функций).
- Windows: тесты частично скипаются, живой прогон не делался.
- Графы (`/api/graph`) — пустая форма под Этап 4.

## Дальше по плану README

1. Этап 4 — графы wiki/кода/сущностей и настройки в панели.
2. Этап 5 — публикация: имя, лицензия, перенос с `codesearch`/`textsearch`.

## Модели

- Реализация: `mimo-v2.6-flash`, `gpt-6.2-sol`; ревью: `gpt-6.2-sol`, `glm-5.4`.
- Claude-модели не использовать.
