# Project Search — MCP-адаптер Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Локальный stdio-MCP с инструментом `project_recall`, ищущим по реестру проектов в процессе.

**Architecture:** Новый модуль `mcp_server.py` импортирует `project_search`, поднимает `MCPServer("project-search")` и регистрирует `project_recall`. Движок и API не меняются. CLI получает команду `mcp`.

**Tech Stack:** Python 3.12, `mcp>=2.3.0`, `numpy`, pytest.

**Spec:** `docs/superpowers/specs/2026-12-09-project-search-mcp.md`

## Global Constraints

- Имя тула ровно `project_recall`; сервер `project-search`.
- Сигнатура: `project_recall(query: str, project: str = "", kind: str = "auto", path: str = "", k: int = 8) -> str`.
- `project` пустой → резолв по cwd; ошибка резолва возвращает строку со списком id, не исключение.
- `EmbedDown` возвращает текст, не падает.
- Движок не меняется; новые зависимости — только `mcp`.
- Файлы читаются движком как есть; адаптер ничего не пишет.

## Review Focus

- `project_recall` должен быть вызываем как обычная функция в тестах (не только как MCP-тул).
- Описание тула должно направлять на смысловой поиск и не конкурировать с `grep`.
- Неизвестный `project`/`kind` не должен ронять сервер.
- stdio-сервер не должен писать в stdout ничего, кроме JSON-RPC (логи — stderr).
- Инструмент возвращает `file:lines`, вид и отрывок, как CLI.

---

### Task 1: `project_recall` и MCP-сервер

**Files:**

- Modify: `pyproject.toml` (add `mcp>=2.3.0`; run `uv lock`)
- Create: `mcp_server.py`
- Create: `tests/test_mcp.py`

**Interfaces:**

- Produces:
  - `recall(query: str, project: str = "", kind: str = "auto", path: str = "", k: int = 8) -> str`
  - `serve() -> None` (stdio)
- Consumes: `resolve_project`, `load_registry`, `Index.search`, `fmt`, `EmbedDown`, `KINDS`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_mcp.py
import project_search as ps
import mcp_server

def test_recall_by_project_id(project):
    ps.save_registry({"p": project})
    ps.update(project)
    out = mcp_server.recall("текст", project="p", k=3)
    assert "a.md:1-" in out and "[text]" in out

def test_recall_resolves_by_cwd(project, monkeypatch):
    ps.save_registry({"p": project})
    ps.update(project)
    monkeypatch.chdir(project["root"])
    assert "a.md" in mcp_server.recall("текст", k=3)

def test_recall_unknown_project_lists_ids(project):
    ps.save_registry({"p": project})
    out = mcp_server.recall("текст", project="nope")
    assert "nope" in out and "p" in out

def test_recall_embed_down_returns_message(project, monkeypatch):
    ps.save_registry({"p": project})
    def down(*a, **k):
        raise ps.EmbedDown("эмбеддинги недоступны")
    monkeypatch.setattr(mcp_server, "_search", down)
    assert "эмбеддинги недоступны" in mcp_server.recall("x", project="p")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_mcp.py -q`
Expected: FAIL (`ModuleNotFoundError: mcp_server`)

- [ ] **Step 3: Implement `mcp_server.py` and add dependency**

Add `"mcp>=2.3.0"` to `dependencies` in `pyproject.toml`, run `uv lock`.

```python
import sys
import project_search as ps

DESCRIPTION = """Смысловой поиск по проекту: код, книги/заметки и LLM wiki.
Используй, когда не знаешь точных имён/слов: «где обновляется статус заказа»,
«откуда у Бейна шрам», «что описано про заказы». Для точных имён и строк — grep.
Возвращает file:lines, вид, главу/раздел и отрывок."""

def _search(project, query, kind, path, k):
    if kind != "auto" and kind not in ps.KINDS:
        return f"Неизвестный kind: {kind}. Доступно: auto, {', '.join(ps.KINDS)}."
    cfg = _resolve(project)
    if isinstance(cfg, str):
        return cfg
    return ps.fmt(*ps.Index(cfg).search(query, k=k, kind=kind, path=path))

def _resolve(project):
    reg = ps.load_registry()
    if project:
        cfg = reg.get(project)
        if cfg is None:
            return f"Проект «{project}» не найден. Доступны: {', '.join(sorted(reg)) or '—'}."
        return cfg
    try:
        return ps.resolve_project(None, reg=reg)
    except SystemExit as e:
        return str(e) or f"Укажи project. Доступны: {', '.join(sorted(reg))}."

def recall(query: str, project: str = "", kind: str = "auto", path: str = "", k: int = 8) -> str:
    """DESCRIPTION"""
    try:
        return _search(project, query, kind, path, k)
    except ps.EmbedDown as e:
        return str(e)

def make_app():
    from mcp.server.mcpserver import MCPServer
    app = MCPServer("project-search")
    app.tool()(recall)
    return app

def serve():
    make_app().run()
```

`DESCRIPTION` вставить в docstring `recall` буквально (MCP берёт описание из docstring).

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_mcp.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml uv.lock mcp_server.py tests/test_mcp.py
git commit -m "feat: MCP-инструмент project_recall"
```

---

### Task 2: CLI `mcp` и подключение клиентов

**Files:**

- Modify: `project_search.py` (subcommand `mcp`)
- Modify: `tests/test_cli.py`
- Modify: `README.md`

**Interfaces:**

- Consumes: `mcp_server.serve`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_cli.py (добавить)
def test_mcp_command_dispatch(monkeypatch):
    import mcp_server
    called = []
    monkeypatch.setattr(mcp_server, "serve", lambda: called.append(True))
    assert ps.main(["mcp"]) == 0
    assert called == [True]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_cli.py::test_mcp_command_dispatch -q`
Expected: FAIL (unknown command / exit 2)

- [ ] **Step 3: Wire CLI and document**

In `main`, add subparser `mcp`; in dispatch, `import mcp_server; mcp_server.serve(); return 0` (import inside branch so engine CLI stays usable without mcp deps? mcp is a dependency, plain import is fine).

README: add section «MCP»:

- OpenCode: `opencode.json` snippet with `"type": "local"`, `"command": ["uv", "run", "--project", "<repo>", "python", "<repo>/mcp_server.py"]`.
- Claude Code: `claude mcp add project-search -- uv run --project <repo> python <repo>/mcp_server.py`.
- Claude Desktop `.mcpb` — позже; локально тот же command.
- Note: `project` выбирается по cwd или передаётся явно; инструмент `project_recall`.

- [ ] **Step 4: Run tests**

Run: `uv run pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add project_search.py tests/test_cli.py README.md
git commit -m "feat: команда mcp и инструкции подключения"
```

---

### Task 3: Проверка по протоколу

**Files:**

- Create: `tests/test_mcp_protocol.py`

- [ ] **Step 1: Write the protocol test**

Запустить `python mcp_server.py` (или `project-search mcp`) subprocess, отправить JSON-RPC `initialize` (`protocolVersion` из ответа сервера, `capabilities: {}`, `clientInfo`), затем `tools/list`, затем `tools/call` с `{"name":"project_recall","arguments":{"query":"...","project":"<id>"}}`. Проверить: в `tools/list` есть `project_recall`; `tools/call` вернул непустой текст; stdout — только JSON-RPC строки.

- [ ] **Step 2: Run the test**

Run: `uv run pytest tests/test_mcp_protocol.py -q`
Expected: PASS

- [ ] **Step 3: Commit**

```bash
git add tests/test_mcp_protocol.py
git commit -m "test: MCP-протокол initialize/list/call"
```
