# Project Search — Этап 4 (графы и записи) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Интерактивный граф проекта (wiki/code/entities) и просмотр chunk'ов индекса в панели, только чтение.

**Architecture:** Серверные функции `records_page()` и `graph(cfg, type)` читают существующий SQLite-индекс через `Index(cfg, readonly=True)`; два новых GET-роута отдают JSON. Панель добавляет вкладки «Записи» и переработанную «Графы»; граф рисуется на canvas с собственной физикой (чистые функции экспортируются для node-тестов).

**Tech Stack:** Python 3.12, stdlib (sqlite3, re, http.server), numpy (существующий), pytest; панель — vanilla JS, canvas, node для тестов чистых функций.

**Spec:** `docs/superpowers/specs/2026-12-10-project-search-stage4-design.md`

## Global Constraints

- Новые роуты только GET, только loopback + существующая Host-проверка, без CORS; индекс и файлы не меняются.
- Нет новых зависимостей; панель работает офлайн, без CDN и сборки.
- `graph()` отдаёт не более 300 узлов и 2000 рёбер; узел: `{id,label,file,kind}`; ребро: `{source,target,weight}`.
- wiki-граф строится по всем проиндексированным `.md` (kind `wiki` или `text`).
- `/api/graph` при отсутствии/неизвестном проекте — 200 с пустой формой; `/api/records` — 400/404.
- `records_page()` отдаёт `snippet` = первые 400 символов `body`; `limit` 1–200 (по умолчанию 50), `offset` ≥ 0.
- Существующие 226 тестов и поведение панели (проекты, поиск, модели) не ломаются.

## Review Focus

- `LIKE`-фильтры и пагинация на пустом результате: `total=0`, пустой `records`, корректные offset/limit.
- Проект без индекса: `/api/records` → 404, `/api/graph` → 200 пустой, панель показывает сообщение, не падает.
- Неизвестный/отсутствующий проект: records → 400, graph → 200 пустой; панель различает ошибку и пустую сцену.
- Сущности: служебные слова не попадают в узлы (фильтр `mid/low`), пустой text-корпус не роняет граф.
- Плотный граф: лимиты 300/2000 и физика O(n²) не вешают вкладку; клик по пустому месту снимает выбор.

---

## Файлы

- Modify: `project_search.py` — `records_page`, `graph` + парсеры, роуты `/api/records`, `/api/graph?type=`.
- Modify: `panel.html` — nav, вкладка «Записи», canvas и панель узла на «Графах».
- Modify: `panel.js` — чистые функции (`recordRowCells`, `buildRecordRow`, `graphLinks`, `graphStep`, `graphPick`, `graphNeighbors`) + DOM-обвязка.
- Create: `tests/test_records.py` — unit-тесты `records_page`.
- Create: `tests/test_graph.py` — unit-тесты парсеров wiki/code/entities.
- Modify: `tests/test_api.py` — API records/graph и node-тесты новых функций панели.
- Modify: `README.md`, `docs/NEXT.md` — только в Task 7.

---

### Task 1: Записи — сервер и API

**Files:**

- Modify: `project_search.py` (после `hits_json`, до `graph`; и в `do_GET` рядом с `/api/search`)
- Test: `tests/test_records.py` (create), `tests/test_api.py` (add)

**Interfaces:**

- Consumes: `Index(cfg, readonly=True)`, `KINDS`, `_json`, `_project`.
- Produces:
  - `records_page(cfg: dict, *, kind: str = "", path: str = "", q: str = "", offset: int = 0, limit: int = 50) -> dict | None` — `None`, если индекса нет; `ValueError`, если `kind` не из `("", *KINDS)`; иначе `{total, offset, limit, records: [{path, kind, l1, l2, head, snippet}]}`.
  - `GET /api/records?project=&kind=&path=&q=&offset=&limit=` — 200 / 400 (проект, kind, offset/limit) / 404 (нет индекса).

- [ ] **Step 1: Write the failing tests**

`tests/test_records.py`:

```python
import pytest
import project_search as ps


def test_records_page_filters_and_pagination(project):
    ps.update(project)
    page = ps.records_page(project, limit=2, offset=0)
    assert page["limit"] == 2 and page["offset"] == 0
    assert page["total"] >= 3 and len(page["records"]) == 2
    assert page["records"][0]["path"] == "a.md"
    assert set(page["records"][0]) == {"path", "kind", "l1", "l2", "head", "snippet"}
    second = ps.records_page(project, limit=2, offset=2)
    assert second["records"] != page["records"]

    only_text = ps.records_page(project, kind="text")
    assert only_text["total"] >= 3
    assert {r["kind"] for r in only_text["records"]} == {"text"}
    assert ps.records_page(project, kind="code")["total"] == 0

    assert ps.records_page(project, path="a.md")["total"] == ps.records_page(project)["total"]
    assert ps.records_page(project, path="нет-такого")["total"] == 0
    assert ps.records_page(project, q="нет-такого")["total"] == 0
    assert len(ps.records_page(project, q="текст")["records"][0]["snippet"]) <= 400


def test_records_page_limits_and_errors(project):
    ps.update(project)
    assert ps.records_page(project, limit=999)["limit"] == 200
    assert ps.records_page(project, limit=0)["limit"] == 1
    assert ps.records_page(project, offset=-5)["offset"] == 0
    with pytest.raises(ValueError):
        ps.records_page(project, kind="bad")


def test_records_page_without_index(project):
    assert ps.records_page(project) is None
```

`tests/test_api.py` add:

```python
def test_api_records(api, project):
    ps.update(project)
    status, body = api("/api/records?project=p&limit=1")
    assert status == 200 and body["limit"] == 1 and body["total"] >= 3
    assert len(body["records"]) == 1
    status, body = api("/api/records?project=p&kind=bad")
    assert status == 400
    status, body = api("/api/records?project=nope")
    assert status == 400
    status, body = api("/api/records?project=p&offset=x")
    assert status == 400


def test_api_records_without_index(api, project):
    status, body = api("/api/records?project=p")
    assert status == 404 and "индекс" in body["error"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_records.py tests/test_api.py -k "records" -v`
Expected: FAIL — `AttributeError: module 'project_search' has no attribute 'records_page'` и 404 на `/api/records`.

- [ ] **Step 3: Implement `records_page` and the route**

```python
def records_page(cfg, *, kind="", path="", q="", offset=0, limit=50):
    if kind and kind not in KINDS:
        raise ValueError(f"неизвестный вид: {kind}")
    offset, limit = max(0, int(offset)), min(200, max(1, int(limit)))
    idx = Index(cfg, readonly=True)
    if idx.db is None:
        return None
    try:
        where, args = [], []
        if kind:
            where.append("kind = ?"); args.append(kind)
        if path:
            where.append("path like ?"); args.append(f"%{path}%")
        if q:
            where.append("(head like ? or body like ?)"); args += [f"%{q}%", f"%{q}%"]
        clause = (" where " + " and ".join(where)) if where else ""
        total = idx.db.execute(f"select count(*) from chunks{clause}", args).fetchone()[0]
        rows = idx.db.execute(
            f"select path, kind, l1, l2, head, body from chunks{clause}"
            " order by path, l1 limit ? offset ?",
            [*args, limit, offset],
        ).fetchall()
    finally:
        idx.db.close()
    return {"total": total, "offset": offset, "limit": limit,
            "records": [{"path": p, "kind": k, "l1": a, "l2": b, "head": h,
                         "snippet": body[:400]} for p, k, a, b, h, body in rows]}
```

В `do_GET` после `/api/search`:

```python
elif u.path == "/api/records":
    cfg = self._project(qs.get("project", [""])[0])
    try:
        offset = int(qs.get("offset", ["0"])[0]); limit = int(qs.get("limit", ["50"])[0])
    except ValueError:
        self._json({"error": "offset и limit — целые числа"}, 400)
        return
    try:
        page = records_page(cfg, kind=qs.get("kind", [""])[0],
                            path=qs.get("path", [""])[0], q=qs.get("q", [""])[0],
                            offset=offset, limit=limit)
    except ValueError as e:
        self._json({"error": str(e)}, 400)
        return
    if page is None:
        self._json({"error": "индекс не создан"}, 404)
    else:
        self._json(page, no_store=True)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_records.py tests/test_api.py -k "records" -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add project_search.py tests/test_records.py tests/test_api.py
git commit -m "feat: API записей индекса с фильтрами и пагинацией"
```

---

### Task 2: Записи — вкладка панели

**Files:**

- Modify: `panel.html` (nav, новая секция после `tab-search`)
- Modify: `panel.js` (чистые функции до браузерного блока; обвязка в браузерном)
- Test: `tests/test_api.py` (node-тесты рядом с `test_panel_project_row`)

**Interfaces:**

- Consumes: `GET /api/projects`, `GET /api/records` (Task 1).
- Produces:
  - `recordRowCells(r) -> string[]` — `[`${path}:${l1}-${l2}`, kind, head || "", snippet]`.
  - `buildRecordRow(r) -> HTMLTableRowElement`.
  - Элементы: `#tab-records`, `#rp` (проект), `#rk` (вид), `#rpath`, `#rq`, `#rtotal`, `#rrows`, `#rprev`, `#rnext`.

- [ ] **Step 1: Write the failing node test**

В `tests/test_api.py`:

```python
def test_panel_record_row():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node не установлен")
    panel = str(Path(__file__).resolve().parents[1] / "panel.js")
    code = (
        f"const m = require({json.dumps(panel)});"
        "const mk = (tag) => ({ tag, children: [], textContent: '',"
        " appendChild(c) { this.children.push(c); } });"
        "globalThis.document = { createElement: mk };"
        "const r = {path:'a.md', kind:'text', l1:1, l2:40, head:'Глава', snippet:'текст'};"
        "const row = m.buildRecordRow(r);"
        "console.log(JSON.stringify({cells: m.recordRowCells(r),"
        " rendered: row.children.map((td) => td.textContent)}));"
    )
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["cells"] == ["a.md:1-40", "text", "Глава", "текст"]
    assert got["rendered"] == got["cells"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_api.py::test_panel_record_row -v`
Expected: FAIL — `TypeError: m.buildRecordRow is not a function`.

- [ ] **Step 3: Implement HTML, pure functions and wiring**

`panel.html` — в `<nav>` после «Поиск»: `<button data-tab="records">Записи</button>`. Секция:

```html
<section id="tab-records" hidden>
  <form id="rf">
    <select id="rp" title="проект"></select>
    <select id="rk" title="вид">
      <option value="">все</option>
      <option value="code">code</option>
      <option value="text">text</option>
      <option value="wiki">wiki</option>
    </select>
    <input id="rpath" placeholder="путь содержит" autocomplete="off" />
    <input id="rq" placeholder="текст содержит" autocomplete="off" />
    <button>Показать</button>
  </form>
  <p id="rtotal" class="meta"></p>
  <table>
    <thead>
      <tr>
        <th>фрагмент</th>
        <th>вид</th>
        <th>заголовок</th>
        <th>текст</th>
      </tr>
    </thead>
    <tbody id="rrows"></tbody>
  </table>
  <p>
    <button id="rprev" type="button">←</button>
    <button id="rnext" type="button">→</button>
  </p>
</section>
```

`panel.js` до `if (typeof document !== "undefined")`:

```js
function recordRowCells(r) {
  return [`${r.path}:${r.l1}-${r.l2}`, r.kind, r.head || "", r.snippet];
}

function buildRecordRow(r) {
  return buildTextRow(recordRowCells(r));
}
```

Добавить обе функции в `module.exports` и `"records"` в список вкладок обработчика nav. В браузерном блоке:

```js
const records = { offset: 0, limit: 50 };
async function loadRecords(reset) {
  if (reset) records.offset = 0;
  const project = $("rp").value;
  if (!project) {
    $("rtotal").textContent = "Выберите проект.";
    $("rrows").replaceChildren();
    return;
  }
  const data = await getJSON("/api/records", {
    project,
    kind: $("rk").value,
    path: $("rpath").value,
    q: $("rq").value,
    offset: records.offset,
    limit: records.limit,
  });
  $("rrows").replaceChildren(...data.records.map(buildRecordRow));
  $("rtotal").textContent = `всего: ${data.total}`;
  $("rprev").disabled = records.offset === 0;
  $("rnext").disabled = records.offset + records.limit >= data.total;
}
```

`fillProjectSelect` дополнить вторым селектом `rp` (первый option «выберите проект», value `""`). Обработчики: `rf.onsubmit` → `loadRecords(true)`; `rprev/rnext` → `records.offset ±= records.limit; loadRecords(false)`. При переключении вкладки `records` — `loadRecords(true)`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_api.py::test_panel_record_row -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add panel.html panel.js tests/test_api.py
git commit -m "feat: вкладка записей индекса в панели"
```

---

### Task 3: Wiki-граф и тип в API

**Files:**

- Modify: `project_search.py` — `graph(cfg, type="wiki")`, `_wiki_graph(db, files)`, `do_GET /api/graph`
- Test: `tests/test_graph.py` (create), `tests/test_api.py` (add)

**Interfaces:**

- Consumes: `Index(cfg, readonly=True)`, `files` таблица `(path, kind)`, `chunks.body`.
- Produces:
  - `graph(cfg: dict | None, type: str = "wiki") -> dict` — `{type, nodes, edges}`; `None`/нет индекса/пустой тип → пустая форма.
  - `_wiki_graph(db, files: dict[str, str]) -> tuple[list[dict], list[dict]]` — `files` = `{path: kind}`; узлы `{id,label,file,kind}`, рёбра `{source,target,weight}`.
  - `GET /api/graph?project=&type=wiki|code|text`; неизвестный type → 400.

- [ ] **Step 1: Write the failing tests**

`tests/test_graph.py`:

```python
import project_search as ps


def _mk(tmp_path, monkeypatch, files, kinds=("wiki",)):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"; root.mkdir()
    for name, text in files.items():
        p = root / name; p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    cfg = ps.default_config("p", str(root), list(kinds))
    ps.update(cfg)
    return cfg


def test_wiki_graph_links_and_resolution(tmp_path, monkeypatch):
    cfg = _mk(tmp_path, monkeypatch, {
        "a.md": "# A\n[[b]] [[sub/c|C]] [[nope]] [d](d.md) [[b]]",
        "b.md": "# B\n[[a]]",
        "sub/c.md": "# C\n",
        "d.md": "# D\n",
    })
    g = ps.graph(cfg, "wiki")
    assert {n["id"] for n in g["nodes"]} == {"a.md", "b.md", "sub/c.md", "d.md"}
    pairs = {(e["source"], e["target"]): e["weight"] for e in g["edges"]}
    assert pairs[("a.md", "b.md")] == 2
    assert pairs[("a.md", "sub/c.md")] == 1 and pairs[("a.md", "d.md")] == 1
    assert ("a.md", "nope") not in pairs
    assert all(n["file"] == n["id"] and n["label"] for n in g["nodes"])


def test_wiki_graph_includes_text_kind_md(tmp_path, monkeypatch):
    cfg = _mk(tmp_path, monkeypatch, {"a.md": "[[b]]", "b.md": "x"}, kinds=("text",))
    assert ps.graph(cfg, "wiki")["edges"][0]["weight"] == 1


def test_graph_empty_without_project():
    assert ps.graph(None, "wiki") == {"type": "wiki", "nodes": [], "edges": []}
```

`tests/test_api.py` add:

```python
def test_api_graph_type(api, project):
    ps.update(project)
    status, body = api("/api/graph?project=p&type=text")
    assert status == 200 and body["type"] == "text"
    assert set(body) == {"type", "nodes", "edges"}
    status, body = api("/api/graph?project=p&type=bad")
    assert status == 400
    status, body = api("/api/graph?project=nope")
    assert status == 200 and body["nodes"] == [] and body["edges"] == []
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_graph.py tests/test_api.py::test_api_graph_type -v`
Expected: FAIL — `graph()` не принимает type и всегда пустой; `/api/graph?type=bad` не 400.

- [ ] **Step 3: Implement wiki graph and dispatch**

Хелперы (после `records_page`):

```python
WIKI_LINK = re.compile(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]")
MD_LINK = re.compile(r"\]\(([^)\s]+\.md)(?:#[^)]*)?\)")


def _graph_files(db):
    return dict(db.execute("select path, kind from files"))


def _md_targets(db, files):
    out = {}
    for path in files:
        if not path.endswith(".md"):
            continue
        for _, body, *_ in db.execute("select path, body from chunks where path=?", (path,)):
            for m in (*WIKI_LINK.finditer(body), *MD_LINK.finditer(body)):
                out.setdefault(path, []).append(m.group(1).strip())
    return out


def _resolve_md(target, src, files):
    target = target.split("#", 1)[0].strip().replace("\\", "/").lstrip("/")
    if target.endswith(".md"):
        target = target[:-3]
    cand = target if "/" in target else posixpath.join(posixpath.dirname(src), target)
    cand = posixpath.normpath(cand) + ".md"
    if cand in files:
        return cand
    matches = [p for p in files if p.endswith("/" + target + ".md") or p == target + ".md"]
    return matches[0] if len(matches) == 1 else None


def _wiki_graph(db, files):
    links = _md_targets(db, files)
    pair = {}
    for src, targets in links.items():
        for t in targets:
            dst = _resolve_md(t, src, files)
            if dst and dst != src:
                pair[(src, dst)] = pair.get((src, dst), 0) + 1
    nodes, edges = _limit_graph(pair, {p: files[p] for p in files})
    return nodes, edges
```

`_limit_graph(pair, files)` — общий для wiki/code: собрать degree, взять топ-300 узлов по `(степень, файл)`, оставить рёбра между ними, топ-2000 по weight:

```python
def _limit_graph(pair, files):
    degree = {}
    for (a, b), w in pair.items():
        degree[a] = degree.get(a, 0) + w; degree[b] = degree.get(b, 0) + w
    keep = set(sorted(degree, key=lambda p: (-degree[p], p))[:300])
    edges = [{"source": a, "target": b, "weight": w}
             for (a, b), w in sorted(pair.items(), key=lambda kv: -kv[1])
             if a in keep and b in keep][:2000]
    nodes = [{"id": p, "label": posixpath.splitext(posixpath.basename(p))[0],
              "file": p, "kind": files[p]} for p in sorted({*keep})]
    return nodes, edges
```

`graph`:

```python
def graph(cfg, type="wiki"):
    empty = {"type": type, "nodes": [], "edges": []}
    if cfg is None:
        return empty
    idx = Index(cfg, readonly=True)
    if idx.db is None:
        return empty
    try:
        files = _graph_files(idx.db)
        if type == "wiki":
            nodes, edges = _wiki_graph(idx.db, files)
        else:
            return empty
    finally:
        idx.db.close()
    return {"type": type, "nodes": nodes, "edges": edges}
```

Route: заменить вызов `graph(self._cfg(qs))` на разбор `type` (`wiki` по умолчанию; `code|text` тоже разрешены, но до Task 4/5 вернут пусто), неизвестный → `self._json({"error": ...}, 400)`; `SystemExit` → `graph(None, type)`. Импортировать `posixpath`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_graph.py tests/test_api.py::test_api_graph_type -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add project_search.py tests/test_graph.py tests/test_api.py
git commit -m "feat: wiki-граф проекта в API"
```

---

### Task 4: Граф кода

**Files:**

- Modify: `project_search.py` — `_code_graph`, ветка `type == "code"` в `graph`
- Test: `tests/test_graph.py` (add)

**Interfaces:**

- Consumes: `Index(cfg, readonly=True)`, `_graph_files`, `_limit_graph`.
- Produces: `_code_graph(db, files) -> tuple[list[dict], list[dict]]`; `graph(cfg, "code")`.

- [ ] **Step 1: Write the failing test**

```python
def test_code_graph_imports(tmp_path, monkeypatch):
    cfg = _mk(tmp_path, monkeypatch, {
        "a.py": "import b\nfrom pkg.c import x\nimport nope\n",
        "b.py": "x = 1\n",
        "pkg/c.py": "y = 2\n",
        "app.js": "const d = require('./d');\nimport e from './e.js';\n",
        "d.js": "module.exports = 1;\n",
        "e.js": "export default 2;\n",
        "f.php": "<?php require 'inc.php'; use Pkg\\G;",
        "inc.php": "<?php\n",
        "Pkg/G.php": "<?php\n",
    }, kinds=("code",))
    g = ps.graph(cfg, "code")
    pairs = {(e["source"], e["target"]) for e in g["edges"]}
    assert ("a.py", "b.py") in pairs
    assert ("a.py", "pkg/c.py") in pairs
    assert ("app.js", "d.js") in pairs and ("app.js", "e.js") in pairs
    assert ("f.php", "inc.php") in pairs and ("f.php", "Pkg/G.php") in pairs
    assert not any(t == "nope.py" for _, t in pairs)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_graph.py::test_code_graph_imports -v`
Expected: FAIL — пустой граф для `type="code"`.

- [ ] **Step 3: Implement `_code_graph`**

Паттерны по расширению (модульные константы):

```python
CODE_IMPORTS = {
    ".py": [re.compile(r"^\s*import\s+([\w.]+)"), re.compile(r"^\s*from\s+([\w.]+)\s+import")],
    ".js": [re.compile(r"""require\(\s*['"]([^'"]+)['"]\s*\)""")],
    ".ts": [re.compile(r"""require\(\s*['"]([^'"]+)['"]\s*\)""")],
    ".vue": [re.compile(r"""require\(\s*['"]([^'"]+)['"]\s*\)""")],
    ".php": [re.compile(r"""(?:require|include)(?:_once)?\s*\(?\s*['"]([^'"]+)['"]"""),
             re.compile(r"^\s*use\s+([\w\\]+)")],
    ".go": [re.compile(r'^\s*"([^"]+)"')],
}
CODE_FROM = re.compile(r"""from\s+['"]([^'"]+)['"]""")
```

Все шаблоны компилируются с `re.MULTILINE` (импорты ищутся по строкам), `^` в
`CODE_FROM` не нужен.

Алгоритм: для каждого code-файла (расширение есть в `CODE_IMPORTS`) склеить
`body` его chunk'ов; собрать спецификаторы из `CODE_IMPORTS[ext]`, а для
`.js`/`.ts`/`.vue` ещё и из `CODE_FROM`; `_resolve_code(spec, src, files)`:

- `""`/`"./x"`/`"../x"`: `posixpath.normpath(posixpath.join(dirname(src), spec))`; перебрать `[cand, cand+".py", cand+".js", cand+".ts", cand+".vue", cand+"index.js", cand+"/index.js"]`.
- Python/PHP: заменить `.`/`\` на `/`, добавить `.py`/`.php`.
- Go: суффикс `spec` + `.go` (совпадение по концу пути, ровно одно).
- Прочее: кандидаты `spec` как есть, `spec + ext`, `*/spec` по суффиксу.
- Вернуть единственное совпадение или `None`.
  Пары `(src, dst)` → счётчик → `_limit_graph(pair, {p: "code"…})`; kind узла брать из `files`.

В `graph()` заменить `else: return empty` на `elif type == "code": nodes, edges = _code_graph(idx.db, files)`; неизвестный тип → `empty`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_graph.py::test_code_graph_imports -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add project_search.py tests/test_graph.py
git commit -m "feat: граф импортов кода"
```

---

### Task 5: Граф сущностей

**Files:**

- Modify: `project_search.py` — `_entity_graph`, константы, ветка `type == "text"`
- Test: `tests/test_graph.py` (add)

**Interfaces:**

- Consumes: chunks видов `text`/`wiki` (`body`), `_limit_graph`.
- Produces: `_entity_graph(db, files) -> tuple[list[dict], list[dict]]`; `graph(cfg, "text")`; узел `kind="text"`, `file` = файл с максимумом упоминаний; `id` = ключ (нижний регистр без падежного окончания), `label` = самая частая форма.

- [ ] **Step 1: Write the failing test**

```python
def test_entity_graph_filters_noise(tmp_path, monkeypatch):
    line = ("Иван Петров пришёл. Анна Иванова ждала. "
            "Иван Петров и Анна Иванова говорили. Это текст был скучным.\n")
    cfg = _mk(tmp_path, monkeypatch, {"kniga.txt": "# Глава 1\n" + line * 40}, kinds=("text",))
    g = ps.graph(cfg, "text")
    ids = {n["id"] for n in g["nodes"]}
    assert {"иван", "петров", "анн"} <= ids
    assert "текст" not in ids  # встречается со строчной — не имя
    pairs = {(e["source"], e["target"]) for e in g["edges"]}
    assert any({"иван", "анн"} == {a, b} for a, b in pairs)
    node = next(n for n in g["nodes"] if n["id"] == "иван")
    assert node["label"] == "Иван"
    assert node["file"] == "kniga.txt" and node["kind"] == "text"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_graph.py::test_entity_graph_filters_noise -v`
Expected: FAIL — `graph(cfg, "text")` пуст.

- [ ] **Step 3: Implement entity scan (порт `graph.py`)**

Константы: `ENTITY_WORD = re.compile(r"[А-ЯЁA-Z][а-яёa-z]+")`, `ENTITY_LOWER = re.compile(r"(?<![А-ЯЁа-яёA-Za-z])[а-яё]+")`, `ENTITY_ENDINGS`, `MIN_MENTIONS=4`, `MIN_EDGE=2`, `MAX_NODES=90`, `SENT_END=".!?…—–-«\"(:"`.

Функции: `_entity_key(w)` (lower/ё→е, обрезка окончания), `_entity_scan(body)` → `(forms Counter по ключу, mid Counter, low Counter)`.
Алгоритм `_entity_graph(db, files)`:

1. `blocks = [(path, body) for path, kind, body in select path,kind,body from chunks if kind in ("text","wiki")]`; пусто → `([], [])`.
2. Собрать `forms/mid/low` по всем блокам.
3. `total[k] = sum(forms[k].values())`; имена: `total >= 4 and (mid[k] > max(low[k], 1) or low[k] == 0)`; топ-90 по `-total`.
4. Для каждого блока — ключи имён в нём; co-occurrence каждого блока: `pairs[a,b] += 1`; `mention_file[k][path] += len(forms)`.
5. `pair` оставить с `weight >= 2`; `_limit_graph(pair, {k: "text"…})` нельзя (файлы — имена). Собрать узлы вручную: `{"id": k, "label": _entity_label(forms[k], k), "file": max(mention_file[k], key=mention_file[k].get), "kind": "text"}`; рёбра — топ-2000.
6. `label` — самая частая форма с начальной формой (`key(form)==form.lower()`), иначе `forms.most_common(1)[0][0]`.

В `graph()`: `elif type == "text": nodes, edges = _entity_graph(idx.db, files)`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_graph.py -q`
Expected: PASS (включая прежние wiki/code-тесты).

- [ ] **Step 5: Commit**

```bash
git add project_search.py tests/test_graph.py
git commit -m "feat: граф сущностей текста"
```

---

### Task 6: Интерактивный граф в панели

**Files:**

- Modify: `panel.html` — canvas, тип, проект, легенда, панель узла
- Modify: `panel.js` — чистые функции + canvas-обвязка
- Test: `tests/test_api.py` (node-тесты)

**Interfaces:**

- Consumes: `GET /api/graph?project=&type=` (Task 3–5), `GET /api/projects`.
- Produces: `graphLinks(nodes, edges) -> [{a,b,weight}]`; `graphStep(nodes, links, opts?) -> nodes` (мутирует, `opts = {repel=8000, spring=0.02, rest=60, center=0.0005, damping=0.9, maxSpeed=20}`); `graphPick(nodes, x, y, r=8) -> number` (−1 — мимо); `graphNeighbors(links, i) -> number[]`. Элементы: `#gpp`, `#gtype`, `#gcanvas`, `#ginfo`, `#gopen`, `#gstatus`.

- [ ] **Step 1: Write the failing node tests**

```python
def test_panel_graph_physics_and_pick():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node не установлен")
    panel = str(Path(__file__).resolve().parents[1] / "panel.js")
    code = (
        f"const m = require({json.dumps(panel)});"
        "const nodes=[{id:'a',x:0,y:0,vx:0,vy:0},{id:'b',x:10,y:0,vx:0,vy:0}];"
        "const links=m.graphLinks(nodes,[{source:'a',target:'b',weight:2}]);"
        "m.graphStep(nodes,links,{repel:100,spring:0,center:0,damping:1,maxSpeed:99});"
        "const fixed=[{id:'f',x:5,y:5,vx:1,vy:1,fixed:true}];"
        "m.graphStep(fixed,[],{});"
        "const p=[{x:5,y:5},{x:50,y:50}];"
        "console.log(JSON.stringify({links, gap: nodes[1].x-nodes[0].x,"
        " fixed:[fixed[0].x,fixed[0].y,fixed[0].vx],"
        " hit:m.graphPick(p,6,6,8), miss:m.graphPick(p,30,30,8),"
        " nb:m.graphNeighbors(links,0)}));"
    )
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["links"] == [{"a": 0, "b": 1, "weight": 2}]
    assert got["gap"] > 10          # отталкивание раздвинуло узлы
    assert got["fixed"] == [5, 5, 1]  # fixed не двигается
    assert got["hit"] == 0 and got["miss"] == -1
    assert got["nb"] == [1]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_api.py::test_panel_graph_physics_and_pick -v`
Expected: FAIL — функции не экспортированы.

- [ ] **Step 3: Implement pure functions**

```js
function graphLinks(nodes, edges) {
  const pos = new Map(nodes.map((n, i) => [n.id, i]));
  return edges
    .filter((e) => pos.has(e.source) && pos.has(e.target))
    .map((e) => ({
      a: pos.get(e.source),
      b: pos.get(e.target),
      weight: e.weight || 1,
    }));
}

function graphStep(nodes, links, opts = {}) {
  const {
    repel = 8000,
    spring = 0.02,
    rest = 60,
    center = 0.0005,
    damping = 0.9,
    maxSpeed = 20,
  } = opts;
  const n = nodes.length;
  for (let i = 0; i < n; i++) {
    const a = nodes[i];
    if (a.fixed) continue;
    for (let j = i + 1; j < n; j++) {
      const b = nodes[j];
      let dx = b.x - a.x,
        dy = b.y - a.y;
      const d2 = dx * dx + dy * dy + 1;
      const f = repel / d2,
        d = Math.sqrt(d2);
      dx /= d;
      dy /= d;
      a.vx -= dx * f;
      a.vy -= dy * f;
      if (!b.fixed) {
        b.vx += dx * f;
        b.vy += dy * f;
      }
    }
  }
  for (const l of links) {
    const a = nodes[l.a],
      b = nodes[l.b];
    if (!a || !b) continue;
    const dx = b.x - a.x,
      dy = b.y - a.y,
      d = Math.hypot(dx, dy) || 1;
    const f = (d - rest) * spring;
    if (!a.fixed) {
      a.vx += (dx / d) * f;
      a.vy += (dy / d) * f;
    }
    if (!b.fixed) {
      b.vx -= (dx / d) * f;
      b.vy -= (dy / d) * f;
    }
  }
  for (const a of nodes) {
    if (a.fixed) continue;
    a.vx -= a.x * center;
    a.vy -= a.y * center;
    a.vx *= damping;
    a.vy *= damping;
    const sp = Math.hypot(a.vx, a.vy);
    if (sp > maxSpeed) {
      a.vx *= maxSpeed / sp;
      a.vy *= maxSpeed / sp;
    }
    a.x += a.vx;
    a.y += a.vy;
  }
  return nodes;
}

function graphPick(nodes, x, y, r = 8) {
  return nodes.findIndex((n) => Math.hypot(n.x - x, n.y - y) <= r);
}

function graphNeighbors(links, i) {
  const out = new Set();
  for (const l of links) {
    if (l.a === i) out.add(l.b);
    if (l.b === i) out.add(l.a);
  }
  return [...out];
}
```

Экспорт всех четырёх.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_api.py::test_panel_graph_physics_and_pick -q`
Expected: PASS.

- [ ] **Step 5: Implement canvas UI**

`panel.html`: заменить содержимое `#tab-graph`:

```html
<section id="tab-graph" hidden>
  <p>
    <select id="gpp" title="проект"></select>
    <select id="gtype">
      <option value="wiki">wiki</option>
      <option value="code">code</option>
      <option value="text">сущности</option>
    </select>
    <span id="gstatus" class="meta"></span>
  </p>
  <div id="gwrap" style="position:relative;height:60vh;border:1px solid #ccc">
    <canvas id="gcanvas" style="width:100%;height:100%;display:block"></canvas>
  </div>
  <div id="ginfo" class="meta"></div>
  <p><button id="gopen" type="button" hidden>Показать записи</button></p>
</section>
```

`panel.js` (браузерный блок) — состояние и цикл:

- `loadGraphScene()`: `getJSON("/api/graph", {project: $("gpp").value, type: $("gtype").value})`; узлы получают `x,y` по кругу, `vx=vy=0`; `links = graphLinks(...)`; `graphNodes = data.nodes`; `gstatus = узлов/связей`; пусто → «Связей не найдено».
- `requestAnimationFrame` цикл: 1–2 шага `graphStep`, отрисовка (`ctx.clearRect`, рёбра линиями с alpha по weight, узлы кругами радиусом `5 + Math.min(6, degree)`, подписи для выбранного/соседей и топ-20 по degree).
- Наведение: узел под курсором и его соседи подсвечиваются, остальные бледнеют; легенда под canvas — «узел = файл/имя, размер = степень».
- Трансформация: `screen = (world + pan) * zoom + center`; wheel меняет `zoom` вокруг курсора; drag фона — панорама; drag узла — фиксирует `node.fixed=true`, движение меняет `x,y`, отпускание снимает fixed.
- Клик (смещение < 4 px): `graphPick` по мировым координатам; выбор → `#ginfo` (label, file, степень, соседи), `#gopen` виден; клик мимо снимает выбор.
- `#gopen` для `kind === "text"` переключает вкладку «Записи» с `rp=project`, `rq=label`, остальные фильтры пустые; иначе `rpath=file`, `rq=""`.
- `#gpp` заполняется в `fillProjectSelect`; смена `gpp`/`gtype` перезагружает сцену. При переключении на вкладку — `loadGraphScene()`.

- [ ] **Step 6: Run all tests**

Run: `uv run pytest -q`
Expected: PASS, 0 failures.

- [ ] **Step 7: Commit**

```bash
git add panel.html panel.js tests/test_api.py
git commit -m "feat: интерактивный граф в панели"
```

---

### Task 7: Живая приёмка и документация

**Files:**

- Modify: `README.md` (таблица разделов панели), `docs/NEXT.md`
- Test: ручной прогон на `kniga` и `mixed`

**Interfaces:**

- Consumes: всё предыдущее.

- [ ] **Step 1: Live check API**

```bash
./project-search serve --port 8766 &  # если сервер уже не запущен
curl -s 'http://127.0.0.1:8766/api/records?project=kniga&limit=3' | python3 -m json.tool | head -30
curl -s 'http://127.0.0.1:8766/api/graph?project=mixed&type=wiki' | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["type"], len(d["nodes"]), len(d["edges"]))'
curl -s 'http://127.0.0.1:8766/api/graph?project=kniga&type=text' | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len(d["nodes"]), len(d["edges"]))'
```

Expected: records отдаёт записи; wiki-граф `mixed` непустой; text-граф `kniga` непустой; сервер не падает.

- [ ] **Step 2: Live check panel**

Открыть `http://127.0.0.1:8766/`, вкладка «Записи»: выбрать `kniga`, увидеть строки и пагинацию; вкладка «Графы»: `mixed` + wiki, узлы перетаскиваются, зум работает, клик по узлу показывает соседей, «Показать записи» переключает вкладку с фильтром.

- [ ] **Step 3: Update docs**

README, раздел «Веб-панель»: добавить строку «Записи» (фрагменты индекса, фильтры, пагинация) и заменить «Графы» на описание интерактивного графа wiki/code/сущностей с переходом к записям. `docs/NEXT.md`: Этап 4 — сделано (API, панель, приёмка), хвосты (ghost-узлы, настройки порогов) — в известные хвосты.

- [ ] **Step 4: Run full verification and commit**

```bash
uv run pytest -q
git add README.md docs/NEXT.md
git commit -m "docs: этап 4 — графы и записи"
```

Expected: 0 failures.
