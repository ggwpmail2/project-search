# Project Search — Этап 1 (движок и CLI) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Один модуль `project_search.py` с реестром проектов и смешанным поиском по коду, тексту и wiki, плюс CLI.

**Architecture:** Копируем проверенные нарезчики и гибридный поиск из `codesearch.py`/`textsearch.py` в один файл. Вид файла (`code`/`text`/`wiki`) определяется секцией конфига проекта. Один SQLite-индекс на проект с колонкой `kind` и двумя FTS-таблицами (porter для кода, unicode61 для текста/wiki). `kind=auto` сливает кандидатов видов через RRF и один реранкер.

**Tech Stack:** Python 3.12, numpy, sqlite3 (FTS5), pytest.

**Spec:** `docs/superpowers/specs/2026-12-09-project-search-design.md`

## Global Constraints

- Python `>=3.12`; зависимости только `numpy`, `mcp` (позже), dev `pytest`.
- Кеш: `%LOCALAPPDATA%\project-search` на Windows, `~/.cache/project-search` иначе; переопределение `PROJECT_SEARCH_HOME`.
- Пути в индексе всегда с прямыми слэшами `/`.
- Файлы читаются `encoding="utf-8", errors="replace"`.
- Эмбеддинги: `PROJECT_SEARCH_EMBED_URL` (по умолчанию `http://127.0.0.1:8086/v1/embeddings`); реранкер `PROJECT_SEARCH_RERANK_URL` (по умолчанию `http://127.0.0.1:8087/v1/rerank`, `0` — выключен). Движок не запускает серверы.
- Дефолты нарезки/поиска копируются из исходников без изменения значений: `WINDOW,STEP=40,30`, `TARGET,OVERLAP=1200,250`, `BATCH=16`, `PER_SECTION=2`, `RRF_K=10`, `FTS_WEIGHT=0.5`, `RERANK_N=20`, `POOL=200`.

## Review Focus

- Файл с не-UTF8 байтами в кодовом корпусе не должен ронять индексацию (`errors="replace"`).
- CRLF и пути Windows не должны ломать нарезку/фильтры (нормализация к `/`, `splitlines`).
- Русский текст, попавший в `code`, и код, попавший в `text`, — вид задаётся конфигом, а не эвристикой; тест на маршрутизацию по первому совпадению.
- `auto` с разнородными видами: один промпт запроса и один реранк на всё, без двойного счёта позиции.
- `resolve_project` без `--project`: cwd-префикс; при ноле/неоднозначности — понятная ошибка со списком.
- API и панель только на loopback и только read-only; `/api/graph` возвращает зафиксированную пустую форму, а не 404.
- Ответы API в UTF-8 (`ensure_ascii=False`); не-ASCII запросы в `q` не ломают поиск.

---

### Task 1: Каркас, кеш, реестр, маршрутизация файлов

**Files:**

- Create: `pyproject.toml`
- Create: `project_search.py`
- Create: `tests/test_registry.py`

**Interfaces:**

- Produces:
  - `KINDS = ("code", "text", "wiki")`
  - `cache_dir() -> pathlib.Path`
  - `load_registry() -> dict[str, dict]`, `save_registry(reg: dict[str, dict]) -> None`
  - `default_config(pid: str, root: str, kinds: list[str]) -> dict`
  - `add_project(pid: str, root: str, kinds: list[str], config: dict | None = None) -> dict`
  - `resolve_project(pid: str | None, cwd: str | None = None, reg: dict | None = None) -> dict`
  - `list_files(cfg: dict) -> list[tuple[str, str]]` — `(relpath with "/", kind)`

- [ ] **Step 1: Create `pyproject.toml`, lock, and write the failing tests**

Create `pyproject.toml`:

```toml
[project]
name = "project-search"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["numpy>=2.5.3"]

[dependency-groups]
dev = ["pytest>=8"]
```

Run: `uv lock` (creates `uv.lock`).

```python
# tests/test_registry.py
import os, json
import project_search as ps

def test_default_config_shape(tmp_path):
    cfg = ps.default_config("p", str(tmp_path), ["code", "text"])
    assert cfg["id"] == "p"
    assert cfg["root"] == os.path.realpath(tmp_path)
    assert set(cfg) >= {"id", "root", "code", "text"}
    assert cfg["code"]["exts"][0] == ".php"
    assert cfg["text"]["exts"] == [".md", ".txt"]

def test_registry_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"x": ps.default_config("x", str(tmp_path), ["code"])})
    assert ps.load_registry()["x"]["root"] == os.path.realpath(tmp_path)

def test_kind_routing_first_match(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "book").mkdir()
    (tmp_path / "src" / "a.py").write_text("x", encoding="utf-8")
    (tmp_path / "book" / "a.md").write_text("x", encoding="utf-8")
    cfg = ps.default_config("p", str(tmp_path), ["code", "text"])
    cfg["text"]["paths"] = ["book"]
    files = dict(ps.list_files(cfg))
    assert files["src/a.py"] == "code"
    assert files["book/a.md"] == "text"

def test_resolve_project_by_cwd(tmp_path):
    reg = {"p": {**ps.default_config("p", str(tmp_path), ["code"])}}
    assert ps.resolve_project(None, str(tmp_path / "sub"), reg=reg)["id"] == "p"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_registry.py -q`
Expected: FAIL (`ModuleNotFoundError: project_search`)

- [ ] **Step 3: Implement scaffold in `project_search.py`**

Implement: `cache_dir()` (`PROJECT_SEARCH_HOME`, else `%LOCALAPPDATA%` on `os.name == "nt"`, else `~/.cache/project-search`, `mkdir(parents=True, exist_ok=True)`); `load_registry()/save_registry()` on `cache_dir()/"registry.json"`; `default_config` with per-kind defaults:

```python
CODE = {"exts": [".php", ".js", ".ts", ".vue", ".py", ".go"],
        "exclude": r"(^|/)(vendor|bitrix|node_modules|libs|dist|build|upload|uploads|cache|wp-admin|wp-includes|fontawesome|font-awesome|\.venv|__pycache__)/|\.min\.js$|(^|/)wp-[\w-]+\.php$",
        "max_file": 100000, "paths": ["."]}
TEXT = {"exts": [".md", ".txt"], "exclude": r"(^|/)(node_modules|\.?venv|dist|build|__pycache__)/",
        "max_file": 5000000, "paths": ["."]}
WIKI = {**TEXT, "exts": [".md"]}
```

`add_project` realpaths root, derives `pid = pid or basename`, builds config with sections in `KINDS` order, saves registry, returns cfg. `resolve_project` accepts optional `reg` param (default `load_registry()`); match projects whose realpath root is a prefix of realpath cwd, longest root wins; 0 or >1 equally-long → `SystemExit` with available ids.

`list_files` mirrors existing `list_files`/`walk`: if git repo at root use `git -C root ls-files -co --exclude-standard`, else walk skipping dot dirs and exclude; normalize separators to `/`; per file test each kind section in `KINDS` order: `ext` matches, `exclude` not matched, size `<= max_file`, `paths` is `["."]` or relpath starts with `p.rstrip("/") + "/"`; first match wins.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_registry.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml project_search.py tests/test_registry.py uv.lock
git commit -m "feat: реестр проектов и маршрутизация файлов по видам"
```

---

### Task 2: Нарезчики и лексические запросы

**Files:**

- Modify: `project_search.py`
- Create: `tests/test_chunks.py`

**Interfaces:**

- Produces:
  - `chunks_code(text: str) -> list[tuple[int,int,str,str]]`
  - `chunks_text(text: str) -> list[tuple[int,int,str,str]]`
  - `chunks_for(kind: str, text: str) -> list[tuple[int,int,str,str]]` (wiki → `chunks_text`)
  - `fts_query_code(query: str) -> str`, `fts_query_text(query: str) -> str`
  - tuples are `(l1, l2, head, body)`; 1-based line numbers

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_chunks.py
import project_search as ps

def test_text_sections_and_chapters():
    text = "# Канон\n## Бейн\nшрам на ладони\n\nГлава первая. Лес\n" + "\n".join("абзац " * 40 for _ in range(20))
    parts = ps.chunks_text(text)
    heads = [p[2] for p in parts]
    assert heads[0] == "Канон" and heads[1] == "Канон › Бейн"
    assert all(h == "Глава первая. Лес" for h in heads[2:])
    assert ps.chunks_for("wiki", text) == parts

def test_code_chunks_have_decl_index():
    text = "<?php\nnamespace X;\nclass Foo {\n  public function bar() {}\n}\n" + "\n".join(f"line {i}" for i in range(80))
    parts = ps.chunks_code(text)
    assert parts[0][0] == 0 and "class Foo" in parts[0][3]
    assert len(parts) > 1  # окна после шапки

def test_fts_queries():
    assert ps.fts_query_text("Где шрам у Бейна?") == '"бейн"* OR "шрам"*'
    assert ps.fts_query_code("Смысловой запрос") == ""  # кириллица не для code-FTS
    assert '"profile"' in ps.fts_query_code("Profile")
    assert ps.fts_query_text("и в на") == ""
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_chunks.py -q`
Expected: FAIL (`AttributeError: module ... has no attribute chunks_text`)

- [ ] **Step 3: Implement chunkers**

Copy from sources verbatim: `HEAD`, `DECL`, `header_end`, `is_comment`, `sections`, `split_camel`, `stem`, `STOP_TEXT`/`STOP_CODE`. `chunks_text` = textsearch `chunks` yielding `(start+1, end, head, body[:MAX_CHARS])`. `chunks_code` = codesearch `chunks` yielding `(0,0,"",decls)` then `(start+1, min(start+WINDOW, len(lines)), "", body)`. `chunks_for` dispatches, `wiki` → `chunks_text`. `fts_query_code`: skip if Cyrillic; words >1 char not in `STOP_CODE`, wrapped `"word"`. `fts_query_text`: words >2 not in `STOP_TEXT`, prefix `"{stem(w)}"*`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_chunks.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add project_search.py tests/test_chunks.py
git commit -m "feat: нарезчики кода/текста/wiki и лексические запросы"
```

---

### Task 3: Индекс и инкрементальное обновление

**Files:**

- Modify: `project_search.py`
- Create: `tests/conftest.py`
- Create: `tests/test_index.py`

**Interfaces:**

- Produces:
  - `embed(texts: list[str]) -> numpy.ndarray` (L2-normalized)
  - `embed_prefix(kind: str) -> str`
  - `model_id() -> str`
  - `db_path(cfg: dict) -> pathlib.Path`
  - `db_for(cfg: dict) -> sqlite3.Connection`
  - `update(cfg: dict, progress: dict | None = None, log=...) -> tuple[int,int,int]`
  - schema: `meta`, `files(path,kind,mtime)`, `chunks(path,kind,l1,l2,head,body,vec)`, `fts_code`, `fts_text`

- [ ] **Step 1: Write the shared fixtures and failing tests**

```python
# tests/conftest.py
import numpy as np
import pytest
import project_search as ps

def _fake_embed(texts):
    v = np.array([[len(t) % 13 + 1, sum(map(ord, t)) % 17 + 1] for t in texts], dtype=np.float32)
    return v / np.linalg.norm(v, axis=1, keepdims=True)

@pytest.fixture
def fake_model(monkeypatch):
    monkeypatch.setattr(ps, "embed", _fake_embed)
    monkeypatch.setattr(ps, "model_id", lambda: "fake")

@pytest.fixture
def project(tmp_path, monkeypatch, fake_model):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"; root.mkdir()
    (root / "a.md").write_text("# Раздел\n" + "текст " * 200, encoding="utf-8")
    return ps.default_config("p", str(root), ["text"])
```

```python
# tests/test_index.py
from pathlib import Path
import project_search as ps

def test_update_counts_and_schema(project):
    changed, gone, chunks = ps.update(project)
    assert (changed, gone) == (1, 0) and chunks >= 1
    db = ps.db_for(project)
    assert db.execute("select count(*) from chunks").fetchone()[0] == chunks
    assert db.execute("select count(*) from files").fetchone()[0] == 1

def test_update_is_incremental(project):
    ps.update(project)
    assert ps.update(project)[:2] == (0, 0)

def test_update_drops_deleted(project):
    ps.update(project)
    Path(project["root"], "a.md").unlink()
    changed, gone, _ = ps.update(project)
    assert (changed, gone) == (0, 1)
    assert ps.db_for(project).execute("select count(*) from chunks").fetchone()[0] == 0
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_index.py -q`
Expected: FAIL (`AttributeError: update`)

- [ ] **Step 3: Implement index**

`embed`/`model_id` copied from sources with `PROJECT_SEARCH_EMBED_URL` and `EMBED_DOWN` message naming `PROJECT_SEARCH_EMBED_URL`. `db_path` = `cache_dir()/f"{sha1(realpath(root) + "\0" + model)[:12]}.db"`; `db_for` creates schema with `SCHEMA = 1`; on mismatch wipe tables. `fts_code` tokenize `porter unicode61`; `fts_text` tokenize `unicode61 remove_diacritics 2`. Chunk text stored as: code `path\nbody\nsplit_camel(...)`; text/wiki `path\nhead\nbody`. `update`: `list_files` → changed/gone by mtime; per gone drop; per changed read file, `chunks_for(kind)`, batch `BATCH=16` through `embed(embed_prefix(kind)+f"title: {head or path} | text: {body}")`, insert chunks + matching FTS row; store mtime; commit per file. `embed_prefix`: code `"task: code retrieval | "`, text/wiki `"task: search result | "`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_index.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add project_search.py tests/test_index.py
git commit -m "feat: SQLite-индекс, две FTS-таблицы, инкрементальное обновление"
```

---

### Task 4: Поиск, слияние видов, вывод

**Files:**

- Modify: `project_search.py`
- Create: `tests/test_search.py`

**Interfaces:**

- Consumes: `db_for`, `embed`, `fts_query_code`, `fts_query_text`, `embed_prefix`
- Produces:
  - `class Index: __init__(cfg: dict); search(query, k=8, kind="auto", path="") -> (list[str], list[tuple])`
  - hit tuple: `(score: float, kind: str, path: str, l1: int, l2: int, head: str, body: str)`
  - `fmt(notes: list[str], hits: list[tuple]) -> str`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_search.py
import project_search as ps

def test_text_search(project):
    ps.update(project)
    notes, hits = ps.Index(project).search("текст", k=3, kind="text")
    assert hits and hits[0][1] == "text" and hits[0][2] == "a.md"

def test_kind_limits(project):
    ps.update(project)
    _, hits = ps.Index(project).search("текст", k=3, kind="code")
    assert hits == []

def test_per_section_cap(project):
    ps.update(project)
    _, hits = ps.Index(project).search("текст", k=50)
    assert sum(1 for h in hits if h[2] == "a.md" and h[5] == "Раздел") <= ps.PER_SECTION

def test_fmt_has_kind_and_lines():
    out = ps.fmt(["note"], [(0.5, "text", "a.md", 1, 3, "Раздел", "body")])
    assert "a.md:1-3" in out and "[text]" in out and "Раздел" in out and "note" in out
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_search.py -q`
Expected: FAIL (`AttributeError: Index`)

- [ ] **Step 3: Implement `Index.search`**

Load rows `(rowid,path,kind,l1,l2,head,body,vec)` into matrix cache keyed by `(count,max(rowid))`. Query vector: prefix `embed_prefix(kind)` if `kind != "auto"` else `"task: search result | "`. Compute cosine order globally. For each present kind (or just `kind`): RRF dict from top `POOL` vector positions; if query FTS non-empty add `FTS_WEIGHT/(RRF_K+r)` from that kind's FTS table. For `auto`, merge dicts summed by rowid; for explicit kind, use that kind's dict. Apply `path` substring filter, then top `RERANK_N` through `rerank()` (same as source, silent on failure). Cap `PER_SECTION` per `(path,head)` and `k`. `score` = raw cosine. Notes: in-progress/error like source. `fmt` prints `f"{path}:{a}-{b}  [{kind}]" + (f"  [{head}]" if head else "") + f"  score {s:.3f}\n{body[:SNIPPET]}"`; `SNIPPET` from `PROJECT_SEARCH_SNIPPET` default 1500.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_search.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add project_search.py tests/test_search.py
git commit -m "feat: гибридный поиск, автоподбор видов, вывод с видом"
```

---

### Task 5: CLI и обёртки запуска

**Files:**

- Modify: `project_search.py`
- Create: `project-search` (bash wrapper, executable)
- Create: `project-search.cmd` (Windows wrapper)
- Create: `tests/test_cli.py`

**Interfaces:**

- Produces: `main(argv: list[str] | None = None) -> int`; `selftest() -> None`
- Commands: `add`, `status`, `index`, `search`, `selftest`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_cli.py
import project_search as ps

def test_add_and_search_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "a.md").write_text("текст " * 300, encoding="utf-8")
    rc = ps.main(["add", "--id", "p", "--root", str(tmp_path / "p"), "--kind", "text"])
    assert rc == 0
    assert "p" in ps.load_registry()

def test_selftest_runs(capsys):
    ps.selftest()
    assert "ok" in capsys.readouterr().out
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_cli.py -q`
Expected: FAIL (`AttributeError: main`)

- [ ] **Step 3: Implement CLI and wrappers**

`argparse` with `add --id --root --kind` (repeatable; `code` when no `--kind` is given, supplied kinds replace the default), `status [id]`, `index [id]`, `search query --project --kind auto --path`, `selftest`. `status` prints realpath, db path/size, files from total, chunks, updated time, model, embed/rerank reachability (reuse source `status`). `selftest` asserts: `chunks_text` heads, code decl chunk, `fts_query_text("Где шрам у Бейна?") == '"бейн"* OR "шрам"*'`, `stem("ножницами")=="ножниц"`, then `print("ok")`. `main` returns 0/1, catching `EmbedDown`. Bash wrapper (copy of textsearch pattern) runs `uv run -q --project "$(dirname "$(readlink -f "$0")")" python "$(dirname "$(readlink -f "$0")")/project_search.py" "$@"`. `project-search.cmd`: `@echo off` + `uv run -q --project "%~dp0." python "%~dp0project_search.py" %*`. `chmod +x project-search`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_cli.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add project_search.py project-search project-search.cmd tests/test_cli.py
git commit -m "feat: CLI add/status/index/search и обёртки Linux/Windows"
```

---

### Task 6: Статистика и JSON API

**Files:**

- Modify: `project_search.py`
- Create: `tests/test_api.py`

**Interfaces:**

- Consumes: `db_for`, `list_files`, `update`, `Index.search`, `fmt`
- Produces:
  - `stats(cfg: dict) -> dict` — `{id, root, db, size_mb, files: {total, indexed}, chunks: {kind: n}, updated, stale: {changed, gone}, indexing: {done,total}, error}`
  - `all_stats() -> list[dict]`
  - `hits_json(notes: list[str], hits: list[tuple]) -> dict` — `{notes, hits: [{score,kind,path,l1,l2,head,snippet}]}`
  - `graph(cfg: dict) -> dict` — `{"nodes": [], "edges": []}` (форма под Этап 4)
  - `make_server(port: int = 8765) -> ThreadingHTTPServer`
  - adds `serve [--port]` to `main`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_api.py
import json, threading, urllib.request
import project_search as ps

def test_stats(project):
    ps.save_registry({"p": project})
    ps.update(project)
    s = ps.stats(project)
    assert s["id"] == "p" and s["chunks"]["text"] >= 1 and s["files"]["indexed"] == 1
    assert ps.all_stats()[0]["id"] == "p"

def test_hits_json_shape():
    out = ps.hits_json(["n"], [(0.5, "text", "a.md", 1, 3, "Раздел", "body" * 100)])
    assert out["notes"] == ["n"]
    assert out["hits"][0]["kind"] == "text" and out["hits"][0]["path"] == "a.md"
    assert len(out["hits"][0]["snippet"]) <= ps.SNIPPET

def test_http_endpoints(project):
    ps.save_registry({"p": project})
    ps.update(project)
    srv = ps.make_server(0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        data = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/projects"))
        assert any(p["id"] == "p" for p in data["projects"])
        res = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/search?q=текст&project=p"))
        assert res["hits"] and res["hits"][0]["path"] == "a.md"
        g = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/graph?project=p"))
        assert set(g) == {"nodes", "edges"}
    finally:
        srv.shutdown()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_api.py -q`
Expected: FAIL (`AttributeError: stats`)

- [ ] **Step 3: Implement stats/API**

`stats` uses `db_for(cfg)` counts grouped by `kind`, `list_files(cfg)` for total, `os.path.getsize(db_path)`, `meta.updated`, stale via changed files (recount, no embed), progress/error read best-effort. `all_stats` iterates `load_registry()`. `hits_json` slices `body[:SNIPPET]`. `graph` returns empty shape. `make_server` builds `ThreadingHTTPServer(("127.0.0.1", port), Handler)`; `Handler.do_GET` routes `/api/projects`, `/api/search` (parse `urllib.parse.urlparse`/`parse_qs`), `/api/graph`, `/`; JSON via `json.dumps(ensure_ascii=False)` with `content-type: application/json; charset=utf-8`. Search uses `Index(cfg).search(q, kind=kind, path=path)`. `main` dispatches `serve` to `make_server(args.port).serve_forever()`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_api.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add project_search.py tests/test_api.py
git commit -m "feat: статистика и локальный JSON API"
```

---

### Task 7: Панель

**Files:**

- Create: `panel.html`
- Modify: `project_search.py` (route `/` serves the file next to the module)
- Modify: `tests/test_api.py`

**Interfaces:**

- Consumes: `/api/projects`, `/api/search`, `/api/graph`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_api.py (добавить)
def test_panel_served(project):
    srv = ps.make_server(0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        html = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
        assert "Проекты" in html and "Поиск" in html and "Графы" in html
    finally:
        srv.shutdown()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_api.py::test_panel_served -q`
Expected: FAIL (нет `panel.html` / 404)

- [ ] **Step 3: Create `panel.html` and serve it**

Ванильный HTML+JS: вкладки «Проекты», «Поиск», «Графы». «Проекты» — таблица из `/api/projects` (id, root, файлы, куски по видам, размер, updated, ошибка). «Поиск» — поле, селекторы project/kind, список результатов (path:lines, вид, отрывок, score). «Графы» — контейнер с текстом-заглушкой «Этап 4» и вызовом `/api/graph`. `do_GET` для `/` читает `Path(__file__).with_name("panel.html")`, отдаёт `text/html; charset=utf-8`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_api.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add panel.html project_search.py tests/test_api.py
git commit -m "feat: минимальная панель статистики и поиска"
```

---

### Task 8: Приёмка на реальных корпусах

**Files:**

- Modify: `README.md` (раздел «Проверка» — фактические команды и результаты)

- [ ] **Step 1: Поднять серверы**

Run: `~/dev/ai/llama/run-embed.sh &` (и `run-rerank.sh`, если используем реранкер); проверить `curl -sf 127.0.0.1:8086/health`.
Expected: сервер отвечает.

- [ ] **Step 2: Книга (text)**

Run:

```bash
./project-search add --id kniga --root ~/dev/claude_talk/my/kniga --kind text
./project-search index kniga
./project-search search "откуда у Бейна шрам" --project kniga
```

Expected: отрывки с `file:lines`, главой, релевантные вопросу.

- [ ] **Step 3: Код (code)**

Run:

```bash
./project-search add --id plitka --root ~/dev/rubix/plitkamoscow --kind code
./project-search index plitka
./project-search search "где обновляется статус заказа" --project plitka
```

Expected: файлы кода со строками, без vendor.

- [ ] **Step 4: Wiki (wiki)**

Создать `~/dev/rubix/plitkamoscow/docs/wiki/` с 2–3 связанными `.md` (заголовки, ссылки `[[...]]`), затем:

```bash
./project-search add --id plitka-wiki --root ~/dev/rubix/plitkamoscow --kind wiki
./project-search index plitka-wiki
./project-search search "что описано про заказы" --project plitka-wiki
```

Expected: отрывки с путём заголовков.

- [ ] **Step 5: Смешанный проект**

```bash
./project-search add --id mixed --root ~/dev/rubix/plitkamoscow --kind code --kind wiki
./project-search index mixed
./project-search search "статус заказа" --project mixed --kind auto
```

Expected: в выдаче присутствуют оба вида (`[code]` и `[wiki]`), один общий ранк.

- [ ] **Step 6: Панель**

Run: `./project-search serve --port 8765` и открыть `http://127.0.0.1:8765/`.
Expected: «Проекты» показывает `kniga`, `plitka`, `plitka-wiki`, `mixed` с файлами/кусками по видам; «Поиск» находит; «Графы» — заглушка Этапа 4.

- [ ] **Step 7: Commit README**

```bash
git add README.md
git commit -m "docs: проверка на книге, коде и wiki"
```
