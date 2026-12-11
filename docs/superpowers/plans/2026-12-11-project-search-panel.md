# Панель: CRUD проектов, записи, спокойный граф — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** В панели можно добавлять/удалять проекты, смотреть все записи выбранного проекта без поиска; граф успокаивается; интерфейс — тёмный, аккуратный, без библиотек.

**Architecture:** В `project_search.py` добавляются `create_project()`/`remove_project()` и роуты `POST /api/projects`, `DELETE /api/projects/<id>` с loopback- и JSON-ограничениями. Панель переделывается в тёмный layout с боковой навигацией; проекты получают форму и действия, «Записи» грузятся автоматически, физика графа получает alpha-затухание и остановку rAF.

**Tech Stack:** Python 3.12, stdlib, sqlite3, http.server; vanilla HTML/CSS/JS, canvas; pytest + node.

**Spec:** `docs/superpowers/specs/2026-12-11-project-search-panel-design.md`

## Global Constraints

- Новые мутации только loopback + существующая Host-проверка, `Content-Type: application/json`, без CORS.
- Удаление проекта: реестр + файлы индекса (включая legacy по `meta.root`), исходные файлы не трогать; подтверждение в UI.
- 409, если индекс проекта пишется (in-memory job или внешний lock).
- Никаких новых зависимостей/CDN; панель офлайн.
- Существующие 262 теста не ломать; поведение поиска/CLI/MCP не менять.
- Тёмная тема; node-тесты чистых функций остаются зелёными.

## Review Focus

- Удаление при активной индексации не сносит БД под писателем (409, реестр цел).
- Legacy-БД другого проекта с тем же именем папки не удаляется.
- Добавление: пустой/несуществующий root, пустые kinds, дубликат id → понятные 4xx.
- «Записи» без поиска показывают все фрагменты выбранного проекта и не ломают пагинацию.
- Граф на `kniga` перестаёт дрожать; alpha=0 действительно не двигает узлы.

---

### Task 1: Backend CRUD проектов

**Files:**

- Modify: `project_search.py` (`add_project` рядом; `_ApiHandler.do_POST`; helper удаления)
- Test: `tests/test_projects_api.py` (create)

**Interfaces:**

- Produces:
  - `create_project(pid: str, root: str, kinds: list[str]) -> dict` — валидирует root/каталог/kinds, id по умолчанию = basename(realpath), дубликат → `RuntimeError("проект уже существует")` / `ValueError`.
  - `remove_project(pid: str) -> dict` — `{"project": pid, "index_files": N}`; `KeyError` если нет; `RuntimeError("идёт индексация")` если lock занят; удаляет запись и файлы.
  - `POST /api/projects` → 201 `{"project": cfg}`; 400/409.
  - `DELETE /api/projects/<id>` → 200/404/409.
- Consumes: `default_config`, `load_registry`, `save_registry`, `_registry_lock`, `_project_index_prefix`, `cache_dir`, `db_path`.

- [ ] **Step 1: Write failing tests**

`tests/test_projects_api.py`:

```python
import json
import threading
import urllib.error
import urllib.request

import pytest

import project_search as ps


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    srv = ps.make_server(0)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def request(path, method="GET", body=None):
        headers = {}
        data = None
        if method != "GET":
            headers["Content-Type"] = "application/json"
            data = body if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{srv.server_address[1]}{path}", data=data, method=method, headers=headers
        )
        try:
            r = urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as e:
            r = e
        with r:
            return r.status, json.loads(r.read() or b"null")

    yield request
    srv.shutdown()
    srv.server_close()


def test_create_project_api(api, tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    status, body = api("/api/projects", "POST", {"id": "repo", "root": str(root), "kinds": ["code"]})
    assert status == 201 and body["project"]["id"] == "repo"
    assert set(body["project"]) >= {"id", "root", "code"}
    status, body = api("/api/projects", "POST", {"id": "repo", "root": str(root), "kinds": ["code"]})
    assert status == 409


def test_create_project_validation(api, tmp_path):
    assert api("/api/projects", "POST", {"root": str(tmp_path / "missing"), "kinds": ["code"]})[0] == 400
    root = tmp_path / "repo"
    root.mkdir()
    assert api("/api/projects", "POST", {"id": "x", "root": str(root), "kinds": []})[0] == 400
    assert api("/api/projects", "POST", {"id": "x", "root": str(root), "kinds": ["bad"]})[0] == 400


def test_delete_project_api_removes_registry_and_index(api, tmp_path, fake_model):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "a.py").write_text("print(1)\n", encoding="utf-8")
    api("/api/projects", "POST", {"id": "repo", "root": str(root), "kinds": ["code"]})
    cfg = ps.resolve_project("repo")
    ps.update(cfg)
    db = ps.db_path(cfg)
    assert db.exists()
    status, body = api("/api/projects/repo", "DELETE")
    assert status == 200 and body["deleted"]["project"] == "repo"
    assert "repo" not in ps.load_registry()
    assert not db.exists() and (root / "a.py").exists()
    assert api("/api/projects/repo", "DELETE")[0] == 404


def test_delete_project_refuses_while_locked(api, tmp_path, fake_model):
    root = tmp_path / "repo"
    root.mkdir()
    api("/api/projects", "POST", {"id": "repo", "root": str(root), "kinds": ["code"]})
    cfg = ps.resolve_project("repo")
    with ps._index_lock(cfg):
        assert api("/api/projects/repo", "DELETE")[0] == 409
    assert "repo" in ps.load_registry()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_projects_api.py -v`
Expected: FAIL — 404/501 на новых роутах, нет `create_project`/`remove_project`.

- [ ] **Step 3: Implement**

`create_project(pid, root, kinds)`:

- root: `os.path.isdir` иначе `ValueError("корень не найден или не каталог")`;
- kinds: нормализовать (`dict.fromkeys`), пусто/неизвестные → `ValueError`;
- pid: strip; если пусто — `os.path.basename(os.path.realpath(root))`;
- под `_registry_lock`: если pid уже есть → `RuntimeError("проект уже существует")`; иначе `default_config` + `save_registry`.

`remove_project(pid)`:

- под `_registry_lock` получить cfg или `KeyError`;
- собрать кандидатов: `cfg["db"]` (если есть) + `cache_dir().glob(f"{prefix}-*.db")`; legacy `????????????.db` — открыть `mode=ro`, сверить `meta.root` с `os.path.realpath(cfg["root"])`;
- до удаления реестра взять non-blocking lock на каждый `<db>.lock` (fcntl `LOCK_EX|LOCK_NB`, msvcrt `LK_NBLCK`); занят → `RuntimeError("идёт индексация")` (закрыть уже взятые);
- удалить запись из реестра и сохранить; затем удалить файлы БД и спутники `.db-wal`, `.db-shm`, `.db.lock`, `.db.progress.json`; посчитать реально удалённые; закрыть/освободить locks (unlink lock-файла допустим);
- вернуть `{"project": pid, "index_files": n}`.

Роуты в `do_POST`: `POST /api/projects` (JSON), `DELETE /api/projects/<url-decoded id>`; маппинг `ValueError` → 400, `RuntimeError("проект уже существует")` → 409, `KeyError` → 404, lock → 409.

- [ ] **Step 4: Run tests + full suite**

Run: `uv run pytest tests/test_projects_api.py -q && uv run pytest -q`
Expected: новые зелёные, полный набор без регрессий.

- [ ] **Step 5: Commit**

```bash
git add project_search.py tests/test_projects_api.py
git commit -m "feat: API добавления и удаления проектов"
```

---

### Task 2: Тёмный UI, добавление/удаление, записи

**Files:**

- Modify: `panel.html`, `panel.js`, `tests/test_api.py`
- Test: node-тесты строк/формы + ручная проверка

**Interfaces:**

- Consumes: `POST/DELETE /api/projects` (Task 1), `POST /api/reindex`, `GET /api/records`.
- Produces: элементы `#add-project`, `#np-id`, `#np-root`, `#np-kinds`, `#np-error`, `#confirm`; `buildProjectRow` с колонкой действий; `projectFormValues()`; авто-загрузка записей.

- [ ] **Step 1: Add failing node test**

В `tests/test_api.py`:

```python
def test_panel_project_form_and_record_autoload():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node не установлен")
    panel = str(Path(__file__).resolve().parents[1] / "panel.js")
    code = (
        f"const m = require({json.dumps(panel)});"
        "globalThis.document = { createElement: (tag) => ({ tag, children: [],"
        " textContent: '', appendChild(c){this.children.push(c);} }) };"
        "const v = m.projectFormValues({id:'', root:'/tmp/x', kinds:['code','wiki']});"
        "console.log(JSON.stringify(v));"
    )
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {"root": "/tmp/x", "kinds": ["code", "wiki"]}
```

- [ ] **Step 2: Verify red**

Run: `uv run pytest tests/test_api.py::test_panel_project_form_and_record_autoload -v`
Expected: FAIL — нет `projectFormValues`.

- [ ] **Step 3: Implement UI**

- `panel.html`: тёмная тема через `:root` CSS-переменные (`--bg`, `--panel`, `--text`, `--muted`, `--accent`, `--danger`), layout: `<aside>` с навигацией + `<main>`; карточки, таблицы, кнопки, поля, модальное окно подтверждения.
- Форма добавления: id (опционально), root, чекбоксы `code/text/wiki`; submit → `POST /api/projects`; при 409 — «проект уже существует, удалите его».
- Строка проекта: действия «Индексировать» (`POST /api/reindex {project}`) и «Удалить» (модалка с id и предупреждением, затем `DELETE /api/projects/<id>`); после — `loadProjects`.
- `projectFormValues(fields)`: `{root, kinds}` (id только если непустой); экспорт для node-теста.
- «Записи»: при открытии вкладки, если проект не выбран — первый из `/api/projects`; сразу `loadRecords(true)`, без обязательного submit.
- Сохранить существующие node-тесты (обновить ожидаемые ячейки строки, если добавлена колонка действий).

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_api.py -k panel -q && uv run pytest -q`
Expected: зелёные.

- [ ] **Step 5: Commit**

```bash
git add panel.html panel.js tests/test_api.py
git commit -m "feat: тёмная панель с управлением проектами и автозагрузкой записей"
```

---

### Task 3: Успокоить граф

**Files:**

- Modify: `panel.js`, `tests/test_api.py`
- Test: node-тесты `graphStep`

**Interfaces:**

- Consumes: `graphStep(nodes, links, opts)` (Task 6 этапа 4).
- Produces: опция `alpha` (по умолчанию 1); при `alpha=0` позиции/скорости не меняются; панель: alpha 1 → ×0.985/кадр, stop при `<0.02`, reheat при загрузке/drag/смене проекта или типа, остановка rAF.

- [ ] **Step 1: Add failing tests**

```python
def test_graph_step_alpha_stops_motion():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node не установлен")
    panel = str(Path(__file__).resolve().parents[1] / "panel.js")
    code = (
        f"const m = require({json.dumps(panel)});"
        "const n=[{x:0,y:0,vx:5,vy:0},{x:10,y:0,vx:0,vy:0}];"
        "const l=m.graphLinks(n,[{source:'a',target:'b',weight:1}]);"
        "m.graphStep(n,l,{alpha:0});"
        "const a=n.map(p=>[p.x,p.y,p.vx,p.vy]);"
        "m.graphStep(n,l,{alpha:1,repel:100,spring:0,center:0,damping:1});"
        "console.log(JSON.stringify({stopped:a,moved:n[0].x!==0}));"
    )
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["stopped"] == [[0, 0, 0, 0], [10, 0, 0, 0]]
    assert got["moved"] is True
```

- [ ] **Step 2: Verify red**

Run: `uv run pytest tests/test_api.py::test_graph_step_alpha_stops_motion -v`
Expected: FAIL — alpha игнорируется.

- [ ] **Step 3: Implement**

- `graphStep`: `const { alpha = 1 } = opts`; силы умножить на `alpha`; `a.x += a.vx * alpha`, `a.y += a.vy * alpha`; если `alpha === 0` — обнулить `vx/vy` и не менять позиции.
- Панель: `let graphAlpha = 1`; `graphStep(nodes, links, {alpha: graphAlpha})`; после шага `graphAlpha *= 0.985`; если `<0.02` — `graphAlpha = 0`, отменить rAF (не планировать следующий кадр); `reheatGraph()` ставит `graphAlpha = 1` и запускает цикл. Вызывать reheat при загрузке сцены, drag узла, смене проекта/типа. Zoom/pan не будят.
- При остановке оставить последний отрисованный кадр.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_api.py -k graph -q && uv run pytest -q`
Expected: зелёные.

- [ ] **Step 5: Commit**

```bash
git add panel.js tests/test_api.py
git commit -m "fix: граф затухает и перестаёт дрожать"
```

---

### Task 4: Живая приёмка и docs

**Files:** `docs/NEXT.md`, `README.md` (описание панели, если изменилось)

- [ ] **Step 1: Live**

```bash
project-search serve --port 8769 &
curl -s -X POST http://127.0.0.1:8769/api/projects \
  -H 'Content-Type: application/json' \
  -d "{\"id\":\"tmp-panel\",\"root\":\"/tmp/opencode/panel-demo\",\"kinds\":[\"text\"]}"
curl -s -X DELETE http://127.0.0.1:8769/api/projects/tmp-panel
```

Проверить в браузере: добавить/удалить проект, «Записи» показывают все фрагменты без поиска, граф `kniga` (text) успокаивается и не дрожит.

- [ ] **Step 2: Docs + commit**

Обновить README/панель и NEXT; полный `uv run pytest -q`; коммит.
