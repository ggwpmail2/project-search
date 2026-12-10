# Состояние и следующий шаг

Обновлено: 2026-12-10, HEAD `b5f1a8b`, 226 тестов (`uv run pytest -q`).

## Сделано

- **Этап 1**: движок `project_search.py` (code/text/wiki, гибридный поиск), реестр,
  SQLite-индекс на проект, CLI, read-only JSON API, панель.
- **MCP**: `mcp_server.py`, инструмент `project_recall` (read-only), команда
  `project-search mcp`; тест JSON-RPC по stdio.
- **Этап 2**: профили `providers.json` (embed/rerank), ключи только из env,
  назначение проектам, безопасный `reindex` со сменой указателя, reranker off без
  переиндексации, API `/api/providers|/api/model|/api/reindex`, вкладка «Модели».

## Важно перед работой

- После Этапа 2 старые индексы не подходят: один раз выполнить
  `./project-search index <id>` для каждого проекта (`kniga`, `plitka`, …).
  До этого MCP/панель честно ответят «индекс не создан».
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

1. **Этап 3 — MCP и шесть клиентов**: проверить установку в Codex CLI/Desktop,
   Claude Code/Desktop, OpenCode CLI/Desktop; смешанный проект, возврат file:lines.
   - 2026-12-10: индексы `kniga`, `plitka`, `plitka-wiki`, `mixed` пересобраны
     `index` под `local-embed`; `project_recall` возвращает `file:lines`.
   - Зарегистрировано в конфигах: Claude Code (`-s user`), Codex (`~/.codex/config.toml`),
     OpenCode (`~/.config/opencode/opencode.json`), Claude Desktop
     (`claude_desktop_config.json`, бэкап рядом).
   - CLI-приёмка пройдена: Claude Code, Codex CLI, OpenCode (все три вернули
     `local/classes/Plitkamoscow/CollectionsImport/DTO/Tile.php:31-70`).
   - Осталось: перезапустить десктопы (Claude, Codex, OpenCode) и проверить
     вызов `project_recall` в каждом.
2. Этап 4 — графы wiki/кода/сущностей и настройки в панели.
3. Этап 5 — публикация: имя, лицензия, перенос с `codesearch`/`textsearch`.

## Модели

- Реализация: `mimo-v2.6-flash`, `gpt-6.2-sol`; ревью: `gpt-6.2-sol`, `glm-5.4`.
- Claude-модели не использовать.
