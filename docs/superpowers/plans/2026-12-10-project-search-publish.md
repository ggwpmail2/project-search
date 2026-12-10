# Project Search — Этап 5 (публикация) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Пакет ставится через `uv tool install` из GitHub, CLI/MCP/панель работают без клона и домашних путей; README ведёт нового пользователя от установки до поиска и миграции.

**Architecture:** Hatchling собирает flat-модули `project_search.py`, `mcp_server.py` и файлы панели в wheel; `[project.scripts]` даёт команду `project-search`. README переписывается в установочный документ; добавляется MIT и минимальный CI.

**Tech Stack:** Python 3.12, uv, hatchling, pytest, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-10-project-search-publish-design.md`

## Global Constraints

- Никаких `/home/<user>` в README и новых файлах; старый реальный путь в `docs/superpowers/specs/2026-12-09-project-search-design.md` заменяется нейтральным.
- Поведение движка/CLI/API не меняется; все 262 теста остаются зелёными.
- Новых runtime-зависимостей нет; build-зависимость только hatchling.
- Панель (`panel.html`, `panel.js`) и `mcp_server.py` обязаны попадать в wheel: `serve` и `mcp` проверяются из установленного пакета.
- Секреты/ключи в README только через `api_key_env`; реранкер опционален.
- История git не переписывается; push и тег — только после отдельного подтверждения.

## Review Focus

- Установленный wheel: `project-search mcp` и `serve` находят `mcp_server.py`/`panel.html` рядом с модулем.
- `uv tool install` из git не тянет dev-зависимости и не требует клона.
- README: команды трёх сценариев выполняются как написано (add → index → search → MCP).
- Миграция: старый `codesearch`/`textsearch` не удаляется, соответствие видов верное.
- Ключи не попадают в файлы/примеры; реранкер можно не поднимать.

---

### Task 1: Упаковка, entry point, MIT

**Files:**

- Modify: `pyproject.toml`
- Create: `LICENSE`
- Test: сборка и установка (команды ниже)

**Interfaces:**

- Produces: `project-search` console script (`project_search:main`); wheel с четырьмя файлами в корне site-packages; MIT-метаданные.

- [ ] **Step 1: Baseline**

Run: `uv run pytest -q`
Expected: 262 passed.

- [ ] **Step 2: Add build config and metadata**

`pyproject.toml`:

```toml
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "project-search"
version = "0.1.0"
description = "Локальный поиск по коду, книгам и wiki с MCP и веб-панелью"
readme = "README.md"
license = "MIT"
license-files = ["LICENSE"]
requires-python = ">=3.12"
dependencies = ["numpy>=2.5.3", "mcp>=2.3.0"]

[project.scripts]
project-search = "project_search:main"

[tool.hatch.build.targets.wheel]
only-include = ["project_search.py", "mcp_server.py", "panel.html", "panel.js"]

[tool.hatch.build.targets.sdist]
include = [
  "project_search.py", "mcp_server.py", "panel.html", "panel.js",
  "README.md", "LICENSE", "pyproject.toml", "tests", "uv.lock",
]
```

`LICENSE` — стандартный MIT:

```
MIT License

Copyright (c) 2026 ggwpmail2

Permission is hereby granted, free of charge, to any person obtaining a copy
... (полный текст MIT)
```

- [ ] **Step 3: Build and inspect**

Run:

```bash
rm -rf dist
uv build
python3 - <<'EOF'
import zipfile, glob
w = glob.glob("dist/*.whl")[0]
names = zipfile.ZipFile(w).namelist()
for f in ("project_search.py", "mcp_server.py", "panel.html", "panel.js"):
    assert any(n.endswith(f) for n in names), (f, names)
print("wheel files ok")
EOF
```

Expected: wheel собран, все четыре файла внутри.

- [ ] **Step 4: Install into an isolated tool dir and smoke CLI**

```bash
rm -rf /tmp/opencode/ps-tool
UV_TOOL_DIR=/tmp/opencode/ps-tool UV_TOOL_BIN_DIR=/tmp/opencode/ps-tool/bin \
  uv tool install --force dist/*.whl
/tmp/opencode/ps-tool/bin/project-search --help | head
```

Expected: `--help` перечисляет `add,index,status,search,serve,selftest,mcp,providers,model,reindex`.

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml LICENSE
git commit -m "build: пакет project-search с console script и MIT"
```

---

### Task 2: README для нового пользователя

**Files:**

- Modify: `README.md`
- Modify: `docs/superpowers/specs/2026-12-09-project-search-design.md:41`
- Test: проверки grep/команды

**Interfaces:**

- Consumes: CLI из Task 1 (`project-search ...`).

- [ ] **Step 1: Write the failing checks**

Run:

```bash
! grep -q "/home/" README.md
grep -q "uv tool install" README.md
grep -q "project-search mcp" README.md
grep -q "## Миграция" README.md
grep -q "## Сценарии" README.md
```

Expected: падают на текущем README.

- [ ] **Step 2: Rewrite README**

Структура (русский, без домашних путей):

1. Что это и чем отличается (код/текст/wiki, гибридный поиск, MCP, панель).
2. Установка:
   ```bash
   uv tool install "project-search @ git+https://github.com/ggwpmail2/project-search"
   project-search --help
   ```
   обновление `uv tool install --force ...`, удаление `uv tool uninstall project-search`.
3. Модели: облачный OpenAI-совместимый endpoint (основной путь)
   `project-search providers add cloud --type embed --url https://api.example/v1/embeddings --model ... --key-env CLOUD_KEY`
   - `export CLOUD_KEY=...`; локальный llama.cpp — опционально, generic
     `llama-server --embeddings -m model.gguf --port 8086`; реранкер опционален.
4. Сценарии (три):
   - код: `project-search add --id repo --root ~/src/repo --kind code`, `index`, `search`.
   - книга/заметки: `--kind text`.
   - wiki/смешанный: `--kind code --kind wiki` или `--kind text --kind wiki`.
     Для каждого — `index`, `search`, `serve`.
5. MCP: `project-search mcp`; конфиги Claude Code/Desktop, Codex, OpenCode с
   `command: project-search`, `args: ["mcp"]`; если приложение не видит PATH —
   `which project-search` и абсолютный путь. Клон-вариант (`uv run --project ...`)
   — запасной, в конце раздела.
6. Панель: `project-search serve`, вкладки (Проекты, Модели, Поиск, Записи, Графы).
7. Миграция (`## Миграция`): таблица
   `codesearch → --kind code`, `textsearch-книга → --kind text`, wiki → `--kind wiki`;
   `add` + `index`; заменить MCP-сервер на `project-search`; старые инструменты
   и их кэши не удаляются.
8. Ограничения/этапы — кратко, без внутренних планов.
9. Ссылки на лицензию MIT.

Заменить в старом дизайне `"/home/themaetak/dev/rubix/plitkamoscow"` на
`"/path/to/project"`.

- [ ] **Step 3: Re-run checks**

Run: те же grep-проверки из Step 1.
Expected: все проходят.

- [ ] **Step 4: Commit**

```bash
git add README.md docs/superpowers/specs/2026-12-09-project-search-design.md
git commit -m "docs: установка, три сценария и миграция"
```

---

### Task 3: CI

**Files:**

- Create: `.github/workflows/ci.yml`
- Test: локальная проверка YAML и команд

- [ ] **Step 1: Write workflow**

```yaml
name: CI
on:
  push:
  pull_request:
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v5
      - run: uv sync --dev
      - run: uv run pytest -q
      - run: uv build
```

- [ ] **Step 2: Validate locally**

Run: `python3 -c "import yaml,sys; yaml.safe_load(open('.github/workflows/ci.yml'))"` (если PyYAML есть) либо `uv run python -c "import tomllib..."`; и `uv run pytest -q`.
Expected: YAML валиден, тесты 262 passed.

- [ ] **Step 3: Commit**

```bash
git add .github/workflows/ci.yml
git commit -m "ci: pytest и сборка пакета"
```

---

### Task 4: Приёмка установленного пакета и публикация

**Files:**

- Test: установка/CLI/serve/mcp из wheel
- Modify: `docs/NEXT.md` (итог этапа)

- [ ] **Step 1: Install wheel into clean tool env**

```bash
rm -rf /tmp/opencode/ps-acc
UV_TOOL_DIR=/tmp/opencode/ps-acc UV_TOOL_BIN_DIR=/tmp/opencode/ps-acc/bin \
  uv tool install --force dist/*.whl
export PATH=/tmp/opencode/ps-acc/bin:$PATH
project-search --help
```

Expected: команда доступна.

- [ ] **Step 2: Serve panel from installed package in a neutral cwd**

```bash
cd /tmp/opencode
project-search serve --port 8767 &
sleep 1
curl -sf http://127.0.0.1:8767/ | grep -q "panel.js"
curl -sf http://127.0.0.1:8767/api/graph | python3 -c 'import json,sys; print(json.load(sys.stdin)["type"])'
kill %1
```

Expected: HTML с `panel.js`, `/api/graph` отдаёт JSON.

- [ ] **Step 3: MCP handshake from installed binary**

```bash
printf '%s\n' \
 '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}' \
 | timeout 30 project-search mcp | head -c 300
```

Expected: JSON-RPC `initialize` с `serverInfo.name = "project-search"`.

- [ ] **Step 4: Update NEXT.md and commit**

Отметить Этап 5: пакет/README/CI сделаны; публикация — после подтверждения;
хвосты (PyPI, `.mcpb`) остаются.

```bash
git add docs/NEXT.md
git commit -m "docs: этап 5 — публикация"
```

- [ ] **Step 5: Report**

В отчёте: реальные выводы команд, что осталось (push/тег — по подтверждению).
