# Project Search — Этап 2 (провайдеры моделей) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Профили эмбеддингов и реранкера, назначение проектам, безопасная смена эмбеддингов с сохранением старого индекса, проверка доступности и управление из панели.

**Architecture:** Новый стор `providers.json` в кеше; движок читает профиль из `cfg["models"]`, ключ индекса включает профиль эмбеддингов и его модель. `reindex --embed` собирает новый индекс и переключает проект после успеха; реранкер выбирается на лету. API/панель получают ограниченные мутирующие роуты (только профили/назначение/reindex) поверх loopback.

**Tech Stack:** Python 3.12, stdlib, numpy, sqlite3, pytest; существующий `project_search.py`.

**Spec:** `docs/superpowers/specs/2026-12-10-project-search-providers.md`

## Global Constraints

- Секреты: в файлах только имя переменной `api_key_env`; значение читается из окружения на момент запроса. Значение никогда не пишется в providers.json/логи/ответы API.
- Дефолтные профили: `local-embed` из `PROJECT_SEARCH_EMBED_URL` (иначе `http://127.0.0.1:8086/v1/embeddings`), `local-rerank` из `PROJECT_SEARCH_RERANK_URL` (иначе `http://127.0.0.1:8087/v1/rerank`). Env-переменные остаются запасным путём.
- Ключ индекса: `sha1(realpath(root) + "\0" + embed_profile_id + "\0" + model_id + "\0" + project_id)`.
- Смена реранкера не переиндексирует. Смена эмбеддингов — новый индекс, переключение только после успешной сборки; старый файл не удаляется.
- API: loopback + существующая Host-проверка; мутации только `Content-Type: application/json`, без CORS-заголовков. Секреты в ответах запрещены.
- Не ломать Этап 1: все прежние тесты и CLI-поведение (кроме ключа индекса) остаются.

## Review Focus

- Пустой/неизвестный профиль не должен молча подменяться другим (кроме явного дефолта своего типа).
- Секрет из env не попадает ни в файл, ни в repr/ошибки, ни в API.
- Неудачная сборка нового индекса оставляет проект на старом профиле и старом индексе.
- Смена реранкера применяется к следующему поиску без переиндексации.
- Мутирующие API-роуты недоступны с чужим Host и без JSON Content-Type.

---

### Task 1: Стор профилей и транспорт через профиль

**Files:**

- Modify: `project_search.py`
- Create: `tests/test_providers.py`

**Interfaces:**

- Produces:
  - `providers_path() -> pathlib.Path`
  - `load_providers() -> dict[str, dict]` (сеет дефолты, не перезаписывает существующие)
  - `save_providers(prov: dict[str, dict]) -> None` (атомарно, как registry)
  - `add_provider(pid, type, url, model="", api_key_env="", timeout=None) -> dict`
  - `remove_provider(pid) -> None`
  - `provider_for(cfg: dict, kind: str) -> dict | None`
  - `provider_secret(p: dict) -> str`
  - `embed(texts, profile=None) -> numpy.ndarray`, `model_id(profile=None) -> str`
  - `rerank(query, docs, profile=None) -> list[int] | None`
  - `db_path(cfg) -> pathlib.Path` (ключ с профилем эмбеддингов)
- Schema профиля: `{id,type,url,model,api_key_env,timeout}`; `type` ∈ {`embed`,`rerank`}.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_providers.py
import json, os
import project_search as ps

def test_defaults_and_secret_not_stored(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PROJECT_SEARCH_EMBED_API_KEY", "s3cret")
    prov = ps.load_providers()
    assert {"local-embed", "local-rerank"} <= set(prov)
    assert prov["local-embed"]["type"] == "embed"
    text = ps.providers_path().read_text(encoding="utf-8")
    assert "s3cret" not in text

def test_provider_secret_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MY_KEY", "abc")
    p = ps.add_provider("cloud", "embed", "https://api.example/v1/embeddings",
                        model="m", api_key_env="MY_KEY")
    assert ps.provider_secret(p) == "abc"
    assert "abc" not in ps.providers_path().read_text(encoding="utf-8")

def test_config_requires_missing_key_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    p = ps.add_provider("cloud", "embed", "https://api.example/v1/embeddings", api_key_env="NOPE_KEY")
    try:
        ps.provider_secret(p)
    except RuntimeError as e:
        assert "NOPE_KEY" in str(e)
    else:
        raise AssertionError("должна быть ошибка про пустой ключ")

def test_provider_for_and_index_key(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.add_provider("e2", "embed", "http://127.0.0.1:9999/v1/embeddings", model="mm")
    project["models"] = {"embed": "e2"}
    assert ps.provider_for(project, "embed")["id"] == "e2"
    assert ps.db_path(project) != ps.db_path({**project, "id": "other"})
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_providers.py -q`
Expected: FAIL (`AttributeError: providers_path`)

- [ ] **Step 3: Implement provider store and profile-aware transport**

- `providers_path()` = `cache_dir()/providers.json`; `load_providers()` reads or seeds `local-embed`/`local-rerank`; `save_providers` uses the existing atomic registry writer pattern.
- Update `tests/conftest.py`: `_fake_embed(texts, *a, **k)` and `model_id` lambda `*a, **k` so the new optional `profile` parameter does not break existing fixtures.
- `add_provider` validates `type` and required `url`, sets default timeout (120 embed / 10 rerank), saves.
- `provider_secret` returns `os.environ.get(api_key_env, "")`; raises `RuntimeError` naming the env var when `api_key_env` is set but empty.
- `provider_for(cfg, kind)`: honor `cfg.get("models", {})[kind]`; `""`/`"0"` for rerank → None; else default provider by type; if the id is unknown raise `RuntimeError` (no silent fallback).
- `embed(texts, profile=None)` / `model_id(profile=None)` / `rerank(query, docs, profile=None)` use profile URL/model/secret when given, otherwise the default provider (env fallback preserved for tests). Add `Authorization: Bearer <secret>` only when non-empty. Keep `EmbedDown`, shrink-on-too-large, silent rerank failure. Do not include secrets in exception text.
- `db_path(cfg)` key becomes `realpath(root) + "\0" + embed_id + "\0" + model_id(profile) + "\0" + cfg["id"]`.
- `update(cfg, ...)` embeds with `provider_for(cfg,"embed")`; `Index.search` reranks with `provider_for(cfg,"rerank")`; `stats`/`status` show profile ids and availability without secrets.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_providers.py -q` and `uv run pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add project_search.py tests/test_providers.py
git commit -m "feat: профили провайдеров и транспорт через профиль"
```

---

### Task 2: Назначение профилей и переиндексация со сменой

**Files:**

- Modify: `project_search.py`
- Modify: `tests/test_providers.py`
- Modify: `tests/test_cli.py`

**Interfaces:**

- Produces:
  - `set_project_models(pid: str, embed: str | None = None, rerank: str | None = None) -> dict`
  - `reindex_project(pid: str, embed: str, progress=None, log=...) -> dict` — строит индекс для профиля, при успехе переключает и сохраняет; при ошибке профиль не меняется.
  - CLI `providers list|add|remove|test`, `model`, `reindex`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_providers.py (добавить)
def test_switch_after_success(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)
    ps.add_provider("e2", "embed", ps.EMBED_URL, model="fake")
    out = ps.reindex_project("p", "e2")
    assert out["models"]["embed"] == "e2"
    assert ps.db_path(out) != ps.db_path(project)

def test_failed_reindex_keeps_profile(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.add_provider("bad", "embed", "http://127.0.0.1:1/v1/embeddings")
    try:
        ps.reindex_project("p", "bad")
    except ps.EmbedDown:
        pass
    assert ps.load_registry()["p"]["models"]["embed"] != "bad"

def test_rerank_switch_no_reindex(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)
    before = ps.stats(project)
    ps.set_project_models("p", rerank="")
    after = ps.stats(ps.load_registry()["p"])
    assert after["files"] == before["files"] and after["chunks"] == before["chunks"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_providers.py -q`
Expected: FAIL (`AttributeError: reindex_project`)

- [ ] **Step 3: Implement assignment, reindex and CLI**

- `set_project_models` validates provider types/ids, updates `models`, saves registry; rerank `""`/`"0"` allowed.
- `reindex_project`: load cfg, resolve embed profile, run `update` with `{**cfg, "models": {**cfg.get("models", {}), "embed": embed}}`; only on success write `models.embed` back to the registry. Old DB file remains.
- CLI: add subparsers and dispatch; `providers add` maps flags to `add_provider`; `providers test` does `model_id(profile)` for embed and a rerank ping; `model` calls `set_project_models`; `reindex` runs and prints `файлов изменено … кусков …` and the new profile.
- `status` prints active embed/rerank profile ids and reachability.

- [ ] **Step 4: Run tests**

Run: `uv run pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add project_search.py tests/test_providers.py tests/test_cli.py
git commit -m "feat: назначение профилей и переиндексация со сменой"
```

---

### Task 3: API и панель «Модели»

**Files:**

- Modify: `project_search.py`
- Modify: `panel.html`, `panel.js`
- Modify: `tests/test_api.py`

**Interfaces:**

- Produces routes:
  - `GET /api/providers` → `{"providers":[{id,type,url,model,timeout,available,projects:[...],error?}]}`
  - `POST /api/providers` body `{id,type,url,model,api_key_env,timeout}` → 201
  - `DELETE /api/providers/<id>` → 204 (409 если используется проектом)
  - `GET /api/model?project=<id>` → `{embed,rerank}`
  - `PUT /api/model` body `{project,embed?,rerank?}` → 200
  - `POST /api/reindex` body `{project,embed}` → 202, прогресс в `<db>.progress.json`
  - `GET /api/reindex?project=<id>` → `{running,done,total,error}`
- Фоновые задачи reindex хранятся в памяти сервера (dict по project id); секреты не раскрываются.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_api.py (добавить)
import json, urllib.request

def _req(url, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method,
                               headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(r) as resp:
        return resp.status, json.loads(resp.read() or b"{}")

def test_providers_api(project):
    ps.save_registry({"p": project})
    srv = ps.make_server(0); port = srv.server_address[1]
    import threading; threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{port}"
        st, body = _req(base + "/api/providers")
        assert st == 200 and any(p["id"] == "local-embed" for p in body["providers"])
        st, _ = _req(base + "/api/providers", "POST", {
            "id": "e2", "type": "embed", "url": ps.EMBED_URL, "model": "fake"})
        assert st == 201
        st, _ = _req(base + "/api/model", "PUT", {"project": "p", "embed": "e2"})
        assert st == 200
        st, body = _req(base + "/api/model?project=p")
        assert body["embed"] == "e2"
    finally:
        srv.shutdown(); srv.server_close()

def test_mutation_requires_json(project):
    ps.save_registry({"p": project})
    srv = ps.make_server(0); port = srv.server_address[1]
    import threading; threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = urllib.request.Request(f"http://127.0.0.1:{port}/api/providers",
                                   data=b"{}", method="POST",
                                   headers={"Content-Type": "text/plain"})
        try:
            urllib.request.urlopen(r)
        except urllib.error.HTTPError as e:
            assert e.code == 415
        else:
            raise AssertionError("text/plain не должен проходить")
    finally:
        srv.shutdown(); srv.server_close()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_api.py -q`
Expected: FAIL (404/405)

- [ ] **Step 3: Implement routes and panel tab**

- Extend `Handler` with `do_POST`/`do_DELETE`; require `Content-Type: application/json` else 415; keep Host check.
- Providers list computes `available` by a short `model_id(profile)` / rerank ping with timeout, catches errors into `error`; never returns `api_key_env` value (name is fine).
- DELETE in-use profile → 409 with project ids.
- Panel: new tab «Модели»: profiles table (type, url, model, available), assignment selects per project, «Переиндексировать» button (POST /api/reindex, poll `/api/reindex?project=`), and a «Что передаётся» block showing url+model+current query/snippets (from the last search input, not stored).

- [ ] **Step 4: Run tests**

Run: `uv run pytest -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add project_search.py panel.html panel.js tests/test_api.py
git commit -m "feat: API профилей и вкладка Модели"
```

---

### Task 4: Приёмка и документация

**Files:**

- Modify: `README.md`
- Modify: `docs/superpowers/specs/2026-12-10-project-search-providers.md` (если факт отличается)

- [ ] **Step 1: Local acceptance**

```bash
./project-search providers list
./project-search providers test local-embed
./project-search model kniga --embed local-embed --rerank local-rerank
./project-search search "откуда у Бейна шрам" --project kniga
PROJECT_SEARCH_RERANK_URL=0 ./project-search providers test local-rerank   # или rerank off
```

Expected: профили видны, тест доступности отвечает, поиск работает с прежним качеством, reranker можно выключить без переиндексации.

- [ ] **Step 2: Reindex switch acceptance**

Создать второй embed-профиль, указывающий на тот же локальный сервер с другим `model` (или на облачный при наличии ключа), затем:

```bash
./project-search providers add e2 --type embed --url "$PROJECT_SEARCH_EMBED_URL"
./project-search reindex kniga --embed e2
./project-search status kniga
```

Expected: новый индекс построен, `embed=e2` активен, старый файл остался; при недоступном провайдере профиль не переключился.

- [ ] **Step 3: Panel acceptance**

`./project-search serve --port 8765`; вкладка «Модели»: список, доступность, назначение, переиндексация с прогрессом, блок «Что передаётся». Секретов в ответах/HTML нет.

- [ ] **Step 4: README**

Добавить раздел «Профили моделей»: providers.json, `api_key_env`, команды `providers/model/reindex`, смена без потери индекса, reranker off, что и куда отправляется.

- [ ] **Step 5: Commit**

```bash
git add README.md docs/superpowers/specs/2026-12-10-project-search-providers.md
git commit -m "docs: профили моделей и приёмка Этапа 2"
```
