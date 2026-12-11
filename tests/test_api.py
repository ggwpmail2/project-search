import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import project_search as ps


@pytest.fixture(autouse=True)
def no_rerank(monkeypatch):
    # поиск через API не должен трогать живой реранкер
    monkeypatch.setattr(ps, "RERANK_URL", "0")


@pytest.fixture
def api(project, monkeypatch):
    ps.save_registry({"p": project})
    monkeypatch.setenv("PROJECT_SEARCH_EMBED_URL", "http://127.0.0.1:1/v1/embeddings")
    monkeypatch.setenv("PROJECT_SEARCH_RERANK_URL", "")
    srv = ps.make_server(0)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()

    def request(
        path, method="GET", body=None, content_type="application/json", headers=None
    ):
        headers = dict(headers or {})
        if method != "GET" and content_type:
            headers["Content-Type"] = content_type
        data = (
            body
            if isinstance(body, bytes)
            else json.dumps(body).encode()
            if body is not None
            else None
        )
        req = urllib.request.Request(
            f"http://127.0.0.1:{srv.server_address[1]}{path}",
            data=data,
            method=method,
            headers=headers,
        )
        try:
            response = urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            assert response.headers.get("Access-Control-Allow-Origin") is None
            return response.status, json.loads(response.read() or b"null")

    try:
        request.server = srv
        yield request
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join()


def test_provider_assignment_and_delete(api):
    profile = {
        "id": "e2",
        "type": "embed",
        "url": "http://127.0.0.1:1/v1/embeddings",
        "model": "fake",
    }
    assert api("/api/model?project=p") == (
        200,
        {"embed": "local-embed", "rerank": None},
    )
    assert api("/api/providers/local-embed", "DELETE")[0] == 409
    assert api("/api/providers", "POST", profile)[0] == 201
    assert api("/api/model", "PUT", {"project": "p", "embed": "e2"}) == (
        200,
        {"embed": "e2", "rerank": None},
    )
    assert api("/api/model?project=p") == (200, {"embed": "e2", "rerank": None})
    status, conflict = api("/api/providers/e2", "DELETE")
    assert status == 409 and conflict["projects"] == ["p"]
    assert api("/api/model", "PUT", {"project": "p", "embed": ""})[0] == 200
    assert api("/api/providers/e2", "DELETE") == (204, None)


@pytest.mark.parametrize("has_named_entry", [False, True])
def test_renamed_default_counts_project_assignments(api, project, has_named_entry):
    profiles = ps.load_providers()
    profiles["local-rerank"]["id"] = "renamed-rerank"
    if has_named_entry:
        profiles["renamed-rerank"] = dict(profiles["local-rerank"])
    ps.save_providers(profiles)
    ps.save_registry(
        {
            "p": project,
            "explicit": {
                **project,
                "id": "explicit",
                "models": {"rerank": "local-rerank"},
            },
            "off": {**project, "id": "off", "models": {"rerank": "0"}},
        }
    )
    status, data = api("/api/providers")
    assert status == 200
    rows = [p for p in data["providers"] if p["id"] == "renamed-rerank"]
    assert rows and all(row["projects"] == ["explicit", "p"] for row in rows)
    status, data = api("/api/providers/renamed-rerank", "DELETE")
    assert status == 409 and data["projects"] == ["explicit", "p"]


def test_duplicate_provider_does_not_replace_existing_profile(api):
    profile = {
        "id": "e",
        "type": "embed",
        "url": "http://localhost:1/v1/embeddings",
        "model": "original",
    }
    assert api("/api/providers", "POST", profile)[0] == 201
    assert api("/api/providers", "POST", {**profile, "model": "replacement"}) == (
        409,
        {"error": "профиль существует"},
    )
    assert ps.load_providers()["e"]["model"] == "original"


@pytest.mark.parametrize("key_env", ["SERVER_KEY", "", None])
def test_api_cannot_assign_credentials_to_a_provider(api, key_env):
    status, data = api(
        "/api/providers",
        "POST",
        {
            "id": "e",
            "type": "embed",
            "url": "https://example.com/v1/embeddings",
            "api_key_env": key_env,
        },
    )
    assert (status, data) == (400, {"error": "ключи задаются только через CLI/конфиг"})
    assert "e" not in ps.load_providers()


def test_broken_provider_keeps_other_rows_available_for_listing(api):
    profiles = ps.load_providers()
    profiles["bad"] = {"id": "bad", "url": "http://user:secret@localhost/"}
    ps.save_providers(profiles)
    status, data = api("/api/providers")
    assert status == 200
    rows = {p["id"]: p for p in data["providers"]}
    assert "local-embed" in rows
    assert rows["bad"]["available"] is False and rows["bad"]["error"]
    assert "secret" not in json.dumps(rows["bad"])


def test_model_get_rejects_broken_assignment_without_exposing_details(api, project):
    ps.save_registry(
        {"p": {**project, "models": {"embed": "https://user:secret@localhost/"}}}
    )
    status, data = api("/api/model?project=p")
    assert status == 400 and data["error"]
    assert "secret" not in data["error"]
    assert not ps.providers_path().exists()


def test_mutation_with_stalled_body_returns_bad_request(api):
    status, data = api("/api/providers", "POST", b"{}", headers={"Content-Length": "3"})
    assert status == 400 and data["error"]


def test_reindex_status_takes_snapshot_under_job_lock(api):
    class Job(dict):
        def copy(self):
            assert api.server.reindex_lock.locked()
            return super().copy()

    job = {"running": True, "done": 1, "total": 2, "error": None}
    api.server.reindex_jobs["p"] = Job(job)
    assert api("/api/reindex?project=p") == (200, job)


@pytest.mark.parametrize(
    ("path", "method"),
    [
        ("/api/providers", "POST"),
        ("/api/providers/local-embed", "DELETE"),
        ("/api/model", "PUT"),
        ("/api/reindex", "POST"),
    ],
)
def test_model_mutations_require_json_and_loopback_host(api, path, method):
    assert api(path, method, content_type="text/plain")[0] == 415
    assert api(path, method, headers={"Host": "invalid.example"})[0] == 403


@pytest.mark.parametrize(
    ("path", "method", "body"),
    [
        ("/api/providers", "POST", b"{"),
        ("/api/providers", "POST", []),
        ("/api/providers", "POST", {"id": "bad", "type": "embed", "url": 5}),
        (
            "/api/providers",
            "POST",
            {
                "id": "bad",
                "type": "embed",
                "url": "http://name:password@localhost/embeddings",
            },
        ),
        ("/api/model", "GET", None),
        ("/api/model", "PUT", {"project": "p", "rerank": "no-such-profile"}),
        ("/api/model", "PUT", {"project": "p", "embed": []}),
        ("/api/reindex", "POST", {"project": "no-such-project"}),
        ("/api/reindex", "POST", {"project": "p", "embed": "no-such-profile"}),
    ],
)
def test_model_api_invalid_input_returns_json(api, path, method, body):
    status, data = api(
        path, method, body, content_type="application/json; charset=utf-8"
    )
    assert status == 400 and data["error"]
    assert "password" not in data["error"]
    assert api("/api/projects")[0] == 200


def test_provider_probe_is_fresh_authenticated_and_redacted(api, monkeypatch):
    requests = []

    class Provider(BaseHTTPRequestHandler):
        def respond(self, obj, body=None):
            requests.append(
                (self.command, self.path, self.headers.get("Authorization"), body)
            )
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(obj).encode())

        def do_GET(self):
            self.respond({"data": [{"id": "remote-model"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.respond({"results": [{"index": 0, "relevance_score": 1}]}, body)

    monkeypatch.setenv("PROVIDER_TOKEN", "test-bearer-secret")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        host = f"http://127.0.0.1:{server.server_address[1]}"
        ps.add_provider(
            "remote", "embed", host + "/v1/embeddings", "configured", "PROVIDER_TOKEN"
        )
        ps.add_provider(
            "rank", "rerank", host + "/v1/rerank", api_key_env="PROVIDER_TOKEN"
        )
        profiles = ps.load_providers()
        profiles["legacy"] = {
            **profiles["rank"],
            "id": "legacy",
            "url": "http://user:hidden-pass@localhost:1/v1/rerank?token=url-secret",
        }
        ps.save_providers(profiles)
        assert api("/api/model", "PUT", {"project": "p", "embed": "remote"})[0] == 200
        for _ in range(2):
            status, body = api("/api/providers")
            assert status == 200
            providers = {p["id"]: p for p in body["providers"]}
            assert providers["remote"] == {
                "id": "remote",
                "type": "embed",
                "model": "configured",
                "url": host + "/v1/embeddings",
                "timeout": 120,
                "available": True,
                "projects": ["p"],
            }
            assert providers["rank"]["available"]
            assert not providers["legacy"]["available"]
            assert providers["legacy"]["url"] == "http://localhost:1/v1/rerank"
            for pid in ("local-embed", "local-rerank"):
                assert not providers[pid]["available"] and providers[pid]["error"]
            assert "test-bearer-secret" not in json.dumps(body)
            assert "hidden-pass" not in json.dumps(body)
            assert "url-secret" not in json.dumps(body)
        assert (
            requests
            == [
                (
                    "POST",
                    "/v1/rerank",
                    "Bearer test-bearer-secret",
                    {"query": "ping", "documents": ["ping"]},
                ),
                ("GET", "/v1/models", "Bearer test-bearer-secret", None),
            ]
            * 2
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_background_reindex_keeps_old_index_until_ready(api, project, monkeypatch):
    ps.add_provider("e2", "embed", "http://localhost:1/v1/embeddings", model="fake")
    ps.update(project)
    old_db = ps.db_path(project)
    old_embed = ps.embed
    started, release = threading.Event(), threading.Event()

    def slow_embed(texts, *args, **kwargs):
        if args and args[0]["id"] == "e2":
            started.set()
            assert release.wait(5)
        return old_embed(texts, *args, **kwargs)

    monkeypatch.setattr(ps, "embed", slow_embed)
    assert api("/api/reindex?project=p") == (
        200,
        {"running": False, "done": 0, "total": 0, "error": None},
    )
    try:
        assert api("/api/reindex", "POST", {"project": "p", "embed": "e2"})[0] == 202
        assert started.wait(5)
        assert api("/api/reindex?project=p") == (
            200,
            {"running": True, "done": 0, "total": 1, "error": None},
        )
        assert api("/api/reindex", "POST", {"project": "p", "embed": "e2"})[0] == 409
        assert api("/api/model", "PUT", {"project": "p", "embed": "e2"})[0] == 409
        assert api("/api/model?project=p")[1]["embed"] == "local-embed"
    finally:
        release.set()
    assert wait_for_reindex(api) == {
        "running": False,
        "done": 1,
        "total": 1,
        "error": None,
    }
    assert api("/api/model?project=p")[1]["embed"] == "e2"
    assert old_db.exists()


def wait_for_reindex(api):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status, job = api("/api/reindex?project=p")
        assert status == 200
        if not job["running"]:
            return job
        time.sleep(0.01)
    pytest.fail("переиндексация не завершилась")


def test_put_embed_builds_before_publishing(api, project, monkeypatch):
    ps.update(project)
    old_db = ps.db_path(project)
    old_embed = ps.embed
    ps.add_provider("next", "embed", ps.EMBED_URL, model="next-model")

    def fail(texts, profile):
        if profile["id"] == "next":
            raise ps.EmbedDown("provider down")
        return old_embed(texts, profile)

    monkeypatch.setattr(ps, "embed", fail)
    body = {"project": "p", "embed": "next"}
    assert api("/api/model", "PUT", body)[0] >= 400
    assert ps.load_registry()["p"] == project and old_db.exists()
    monkeypatch.setattr(ps, "embed", old_embed)
    assert api("/api/model", "PUT", body)[0] == 200
    current = ps.load_registry()["p"]
    assert current["db_model"] == "next-model"
    assert Path(current["db"]).exists()


@pytest.mark.parametrize("error_type", [SystemExit, RuntimeError])
def test_background_reindex_does_not_expose_unknown_error(
    api, project, monkeypatch, error_type
):
    ps.update(project)

    def fail(*args, **kwargs):
        raise error_type("https://user:secret@localhost/")

    monkeypatch.setattr(ps, "embed", fail)
    assert api("/api/reindex", "POST", {"project": "p"})[0] == 202
    job = wait_for_reindex(api)
    assert job["error"] and "secret" not in job["error"]
    status, data = api("/api/projects")
    assert status == 200 and data["projects"][0]["error"] is None


def test_background_reindex_reports_changed_profile(api, monkeypatch):
    url = "http://localhost:1/v1/embeddings"
    ps.add_provider("e", "embed", url, model="original")
    original_embed = ps.embed

    def embed_after_profile_change(*args, **kwargs):
        profiles = ps.load_providers()
        profiles["e"]["model"] = "replacement"
        ps.save_providers(profiles)
        return original_embed(*args, **kwargs)

    monkeypatch.setattr(ps, "embed", embed_after_profile_change)
    assert api("/api/reindex", "POST", {"project": "p", "embed": "e"})[0] == 202
    assert (
        wait_for_reindex(api)["error"] == "профиль изменился во время сборки; повторите"
    )
    assert api("/api/model?project=p")[1]["embed"] == "local-embed"


def test_search_follows_legacy_db_pointer(api, project):
    index = ps.cache_dir() / "existing.db"
    ps.update({**project, "_db_override": str(index)})
    ps.save_registry({"p": {**project, "db": str(index)}})
    assert ps.db_path(ps.load_registry()["p"]) == index
    status, result = api("/api/search?project=p&q=%D1%82%D0%B5%D0%BA%D1%81%D1%82")
    assert status == 200 and result["hits"][0]["path"] == "a.md"


def test_api_records(api, project):
    (Path(project["root"]) / "a.md").write_text(
        "# Первый\nтекст\n# Второй\nтекст\n# Третий\nтекст\n", encoding="utf-8"
    )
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
    status, body = api("/api/records?project=p&limit=x")
    assert status == 400


@pytest.mark.parametrize(
    ("query", "total"), [("Текст", 1), ("текст", 1), ("Иван", 1), ("%", 1), ("_", 0)]
)
def test_api_records_query_matches_literal_unicode_substring(
    api, project, query, total
):
    root = Path(project["root"])
    (root / "a.md").write_text("# текст\nиван заплатил 10%\n", encoding="utf-8")
    (root / "b.md").write_text("обычная строка", encoding="utf-8")
    ps.update(project)

    status, page = api(f"/api/records?project=p&q={urllib.parse.quote(query)}")

    assert status == 200 and page["total"] == total
    assert [row["path"] for row in page["records"]] == ["a.md"] * total


def test_api_records_without_index(api, project):
    status, body = api("/api/records?project=p")
    assert status == 404 and "индекс" in body["error"]


@pytest.mark.parametrize(
    ("endpoint", "result_key"), [("records", "records"), ("graph", "edges")]
)
def test_read_api_uses_index_without_embed_provider(
    api, project, monkeypatch, endpoint, result_key
):
    root = Path(project["root"])
    (root / "a.md").write_text("[[b]]", encoding="utf-8")
    (root / "b.md").write_text("текст", encoding="utf-8")
    ps.update(project)

    def offline(*args, **kwargs):
        raise AssertionError("чтение индекса не должно запрашивать профиль")

    monkeypatch.setattr(ps, "provider_for", offline)
    status, body = api(f"/api/{endpoint}?project=p")

    assert status == 200 and body[result_key]


@pytest.mark.parametrize("endpoint", ["records", "graph"])
def test_read_api_ignores_unknown_embed_profile(api, project, endpoint):
    ps.update(project)
    ps.save_registry({"p": {**project, "models": {"embed": "missing-embed"}}})

    assert api(f"/api/{endpoint}?project=p")[0] == 200


def test_api_records_prefers_db_pointer_then_latest_cached_index(api, project):
    prefix = ps._project_index_prefix(project)
    older = ps.cache_dir() / f"{prefix}-ffffffffffff.db"
    newer = ps.cache_dir() / f"{prefix}-000000000000.db"
    ps.update({**project, "_db_override": str(older)})
    (Path(project["root"]) / "b.md").write_text("новая запись", encoding="utf-8")
    ps.update({**project, "_db_override": str(newer)})
    os.utime(older, (1, 1))
    os.utime(newer, (2, 2))
    (ps.cache_dir() / f"{prefix}-000000000000.aaaaaaaaaaaa.db").write_bytes(b"partial")

    url = "/api/records?project=p"
    ps.save_registry({"p": {**project, "db": str(older), "db_model": "different"}})
    status, page = api(url)
    assert status == 200 and {row["path"] for row in page["records"]} == {"a.md"}

    ps.save_registry({"p": {**project, "db": str(older.with_name("missing.db"))}})
    status, page = api(url)
    assert status == 200 and {row["path"] for row in page["records"]} == {
        "a.md",
        "b.md",
    }


@pytest.mark.parametrize("endpoint", ["records", "graph"])
def test_read_api_hides_database_error_details(api, project, endpoint):
    broken = ps.cache_dir() / "broken.db"
    broken.write_bytes(b"not a database")
    ps.save_registry({"p": {**project, "db": str(broken)}})

    assert api(f"/api/{endpoint}?project=p") == (500, {"error": "Ошибка API"})


def test_project_status_redacts_provider_query_on_failed_model_lookup(api, monkeypatch):
    profile = ps.add_provider("bad", "embed", "http://127.0.0.1:1/v1/embeddings")
    profile["url"] += "?token=private-url-token"
    ps.save_providers({**ps.load_providers(), "bad": profile})
    ps.set_project_models("p", embed="bad")
    monkeypatch.setattr(ps, "model_id", ps._probe_model)
    status, data = api("/api/projects")
    assert status == 200
    error = data["projects"][0]["error"]
    assert error
    assert "private-url-token" not in error


def test_search_preview_shows_only_data_for_the_current_search(
    api, project, monkeypatch
):
    ps.add_provider(
        "rank", "rerank", "http://localhost:1/v1/rerank", model="rank-model"
    )
    ps.set_project_models("p", rerank="rank")
    ps.update(project)
    url = "/api/search?project=p&q=%D1%82%D0%B5%D0%BA%D1%81%D1%82"
    assert "transfers" not in api(url)[1]
    status, result = api(url + "&preview=1")
    assert status == 200
    assert result["transfers"]["embed"]["query"].endswith("query: текст")
    assert result["transfers"]["embed"]["model"] == "fake"
    assert result["transfers"]["rerank"] == {
        "url": "http://localhost:1/v1/rerank",
        "model": "rank-model",
        "query": "текст",
        "snippets": ["Раздел\n# Раздел\n" + "текст " * 199 + "текст"],
    }
    profiles = ps.load_providers()
    profiles["rank"]["api_key_env"] = "MISSING_RERANK_KEY"
    monkeypatch.delenv("MISSING_RERANK_KEY", raising=False)
    ps.save_providers(profiles)
    assert "rerank" not in api(url + "&preview=1")[1]["transfers"]


def test_stats(project):
    ps.save_registry({"p": project})
    ps.update(project)
    s = ps.stats(project)
    assert s["id"] == "p" and s["chunks"]["text"] >= 1 and s["files"]["indexed"] == 1
    assert ps.all_stats()[0]["id"] == "p"


def test_stats_shape_without_index(project):
    # best-effort: несозданный индекс не создаётся и не падает, известные поля на месте
    s = ps.stats(project)
    assert set(s) == {
        "id",
        "root",
        "db",
        "size_mb",
        "files",
        "chunks",
        "updated",
        "stale",
        "indexing",
        "models",
        "error",
    }
    assert s["files"] == {"total": 1, "indexed": 0, "by_kind": {}}
    assert s["indexing"] == {"done": 0, "total": 0}
    assert s["updated"] is None and s["error"] is None
    assert s["models"] == {"embed": "local-embed", "rerank": None}
    assert s["db"] is None and not ps.db_path(project).exists()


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
        data = json.load(
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/projects")
        )
        assert any(p["id"] == "p" for p in data["projects"])
        # не-ASCII в URL обязан доходить до поиска как utf-8
        url = f"http://127.0.0.1:{port}/api/search?q={urllib.parse.quote('текст')}&project=p"
        res = json.load(urllib.request.urlopen(url))
        assert res["hits"] and res["hits"][0]["path"] == "a.md"
        gr = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/graph?project=p")
        assert "application/json" in gr.headers["content-type"]
        assert "charset=utf-8" in gr.headers["content-type"]
        assert json.load(gr) == {"type": "wiki", "nodes": [], "edges": []}
        r = urllib.request.urlopen(f"http://127.0.0.1:{port}/")
        assert r.status == 200 and "text/html" in r.headers["content-type"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_panel_served(project):
    srv = ps.make_server(0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        html = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
        assert "Проекты" in html and "Поиск" in html and "Графы" in html
        assert "Модели" in html and "Что передаётся" in html
        assert 'src="panel.js"' in html
        js = urllib.request.urlopen(f"http://127.0.0.1:{port}/panel.js")
        assert "text/javascript" in js.headers["content-type"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_panel_project_row():
    # рендер строки таблицы проектов проверяется без браузера: node требует panel.js,
    # buildProjectRow вызывается на минимальном стабе document
    node = shutil.which("node")
    if node is None:
        pytest.skip("node не установлен")
    panel = str(Path(__file__).resolve().parents[1] / "panel.js")
    code = (
        f"const m = require({json.dumps(panel)});"
        "const mk = (tag) => ({ tag, children: [], textContent: '',"
        " className: '', setAttribute() {}, appendChild(c) { this.children.push(c); } });"
        "globalThis.document = { createElement: mk };"
        "const p = {id:'p',root:'/srv/proj',files:{total:5,indexed:3},"
        "chunks:{text:12,code:2},size_mb:1.5,updated:null,error:null};"
        "const calls = [];"
        "const row = m.buildProjectRow(p,"
        " (id) => calls.push(['index', id]), (id) => calls.push(['delete', id]));"
        "const actions = row.children[7];"
        "for (const button of actions.children.filter((el) => el.tag === 'button'))"
        " button.onclick();"
        "console.log(JSON.stringify({cells: m.projectRowCells(p),"
        " tag: row.tag, rendered: row.children.map((td) => [td.tag, td.textContent]),"
        " actions: actions.children.filter((el) => el.tag === 'button')"
        " .map((el) => [el.type, el.textContent]), calls}));"
    )
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    expected = [
        "p",
        "/srv/proj",
        "5 / 3",
        "text: 12; code: 2",
        "1.5",
        "—",
        "",
    ]
    assert got["cells"] == expected
    assert got["tag"] == "tr"  # вернул именно <tr>, а не undefined
    assert got["rendered"] == [["td", text] for text in [*expected, ""]]
    assert got["actions"] == [["button", "Индексировать"], ["button", "Удалить"]]
    assert got["calls"] == [["index", "p"], ["delete", "p"]]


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
    assert got["gap"] > 10  # отталкивание раздвинуло узлы
    assert got["fixed"] == [5, 5, 1]  # fixed не двигается
    assert got["hit"] == 0 and got["miss"] == -1
    assert got["nb"] == [1]


def test_graph_step_alpha_stops_motion():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node не установлен")
    panel = str(Path(__file__).resolve().parents[1] / "panel.js")
    code = (
        f"const m = require({json.dumps(panel)});"
        "const n=[{id:'a',x:0,y:0,vx:5,vy:0},{id:'b',x:10,y:0,vx:0,vy:0}];"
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


def test_panel_provider_row_and_transfer_text():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node не установлен")
    panel = str(Path(__file__).resolve().parents[1] / "panel.js")
    code = f"""
        const m = require({json.dumps(panel)});
        const mk = (tag) => ({{ tag, children: [], textContent: '',
            appendChild(c) {{ this.children.push(c); }} }});
        globalThis.document = {{ createElement: mk }};
        const row = m.buildProviderRow({{id:'p', type:'embed', model:'<model>',
            url:'http://localhost/v1/embeddings', available:false, error:'ошибка'}});
        const texts = m.transferText({{rerank:{{url:'http://localhost/v1/rerank',
            model:'<model>', query:'a<b', snippets:['<script>']}}}});
        console.log(JSON.stringify({{cells:row.children.map((td) => td.textContent), texts}}));
    """
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["cells"] == [
        "p",
        "embed",
        "http://localhost/v1/embeddings",
        "<model>",
        "ошибка",
    ]
    for text in ("http://localhost/v1/rerank", "<model>", "a<b", "<script>"):
        assert text in got["texts"]


def test_panel_failed_embed_selection_keeps_old_profile_and_index(
    api, project, monkeypatch
):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node не установлен")
    ps.update(project)
    old_db = ps.db_path(project)
    before = old_db.read_bytes()
    ps.add_provider("next", "embed", ps.EMBED_URL, model="next-model")
    ps.add_project("broken", project["root"], ["text"])
    ps.save_registry(
        {
            **ps.load_registry(),
            "broken": {**project, "id": "broken", "models": {"embed": "missing"}},
        }
    )
    old_embed = ps.embed

    def fail(texts, profile):
        if profile["id"] == "next":
            raise ps.EmbedDown("provider down")
        return old_embed(texts, profile)

    monkeypatch.setattr(ps, "embed", fail)
    panel = Path(__file__).resolve().parents[1] / "panel.js"
    code = f"""
        const assert = require("node:assert/strict");
        const base = "http://127.0.0.1:{api.server.server_address[1]}";
        const http = fetch;
        const writes = [];
        global.fetch = (url, options) => {{
            if (options) writes.push([url, options.method, JSON.parse(options.body)]);
            return http(base + url, options);
        }};
        const mk = () => ({{
            children: [], textContent: "", value: "", isConnected: true,
            get cells() {{ return this.children; }},
            setAttribute() {{}},
            append(...items) {{ this.children.push(...items); }},
            appendChild(item) {{ this.append(item); }},
            replaceChildren(...items) {{ this.children = items; }},
        }});
        const elements = new Map();
        const get = id => {{
            if (!elements.has(id)) elements.set(id, mk());
            return elements.get(id);
        }};
        global.document = {{ createElement: mk, getElementById: get, querySelectorAll: () => [] }};
        global.Option = class {{}};
        require({json.dumps(str(panel))});
        async function waitFor(test) {{
            for (let i = 0; i < 200; i++) {{
                if (test()) return;
                await new Promise(resolve => setTimeout(resolve, 10));
            }}
            assert.fail("panel did not settle");
        }}
        (async () => {{
            await get("check-providers").onclick();
            const rows = get("model-rows").children;
            const row = rows.find(row => row.cells[0].textContent === "p");
            const broken = rows.find(row => row.cells[0].textContent === "broken");
            assert.ok(broken?.cells[3].textContent);
            assert.ok(row);
            const embed = row.cells[1].children[0];
            await waitFor(() => !embed.disabled);
            embed.value = "next";
            await embed.onchange();
            await waitFor(() => !embed.disabled);
            assert.deepEqual(writes, [["/api/reindex", "POST", {{project: "p", embed: "next"}}]]);
            assert.equal(embed.value, "local-embed");
            assert.match(row.cells[3].children[2].textContent, /не отвечает/);
        }})().catch(err => {{ console.error(err); process.exitCode = 1; }});
    """
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=15)
    assert out.returncode == 0, out.stderr
    assert api("/api/model?project=p")[1]["embed"] == "local-embed"
    assert ps.load_registry()["p"] == project and old_db.read_bytes() == before


def test_http_bad_requests(project):
    ps.save_registry({"p": project})
    srv = ps.make_server(0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for path in (
            "/api/search?project=p",
            "/api/search?q=a&project=nope",
            "/api/search?q=a&project=p&kind=bogus",
        ):
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(f"http://127.0.0.1:{port}{path}")
            assert e.value.code == 400 and "error" in json.load(e.value)
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/nothing")
        assert e.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_http_rejects_foreign_host(project):
    # DNS-rebinding: Host не loopback/<порт> обязан получить 403 до диспатча
    import http.client

    ps.save_registry({"p": project})
    srv = ps.make_server(0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.putrequest("GET", "/api/projects", skip_host=True)
        conn.putheader("Host", "evil.example")
        conn.endheaders()
        resp = conn.getresponse()
        assert resp.status == 403
        conn.close()
        # loopback с верным портом проходит
        assert (
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/projects").status
            == 200
        )
    finally:
        srv.shutdown()
        srv.server_close()


def test_graph_without_project_returns_empty(api, project, monkeypatch):
    root = Path(project["root"])
    (root / "a.md").write_text("[[b]]", encoding="utf-8")
    (root / "b.md").write_text("текст", encoding="utf-8")
    ps.update(project)
    monkeypatch.chdir(root)

    status, graph = api("/api/graph?project=p")
    assert status == 200 and graph["type"] == "wiki"
    assert graph["edges"] == [{"source": "a.md", "target": "b.md", "weight": 1}]
    assert api("/api/graph") == (200, {"type": "wiki", "nodes": [], "edges": []})


def test_api_graph_type(api, project):
    ps.update(project)
    for graph_type in ("code", "text"):
        status, graph = api(f"/api/graph?project=p&type={graph_type}")
        assert status == 200 and graph["type"] == graph_type
        assert set(graph) == {"type", "nodes", "edges"}
    for graph_type in ("bad", ""):
        assert api(f"/api/graph?project=p&type={graph_type}")[0] == 400
    assert api("/api/graph?project=nope") == (
        200,
        {"type": "wiki", "nodes": [], "edges": []},
    )


def test_api_is_readonly(project):
    # GET-ы не пишут main-DB (size/mtime .db неизменны) и не трогают реестр;
    # -shm/-wal сайдкары могут появиться — это не запись main-DB.
    ps.save_registry({"p": project})
    ps.update(project)
    (Path(project["root"]) / "a.md").write_text(
        "# Раздел\n" + "новое " * 300, encoding="utf-8"
    )  # непросроченный источник: write-путь его бы переиндексировал
    dbpath = ps.db_path(project)
    regpath = ps.cache_dir() / "registry.json"
    db_before = (dbpath.stat().st_mtime_ns, dbpath.stat().st_size)
    reg_before = (regpath.stat().st_mtime_ns, regpath.stat().st_size)
    srv = ps.make_server(0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for path in (
            "/api/projects",
            f"/api/search?q={urllib.parse.quote('новое')}&project=p",
            "/api/records?project=p",
            "/api/graph?project=p",
        ):
            json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}{path}"))
        ps.stats(project)
        ps.all_stats()
    finally:
        srv.shutdown()
        srv.server_close()
    assert (dbpath.stat().st_mtime_ns, dbpath.stat().st_size) == db_before
    assert (regpath.stat().st_mtime_ns, regpath.stat().st_size) == reg_before


def test_relative_home_allows_readonly_get(tmp_path, monkeypatch, fake_model):
    # относительный PROJECT_SEARCH_HOME резолвится в абсолютный: write-путь его создаёт,
    # а read-only GET находит индекс и ничего не создаёт
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PROJECT_SEARCH_HOME", "relhome")
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.md").write_text("текст " * 200, encoding="utf-8")
    cfg = ps.default_config("p", str(root), ["text"])
    ps.save_registry({"p": cfg})
    ps.update(cfg)
    assert (
        tmp_path / "relhome"
    ).is_dir()  # mkdir только на write-пути, по абсолютному пути
    srv = ps.make_server(0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        data = json.load(
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/projects")
        )
        assert any(
            p["id"] == "p" and p["files"]["indexed"] == 1 for p in data["projects"]
        )
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_reports_idle_indexing(project):
    # Этап 1: indexing/error — только про refresh этого процесса; API не refresh'ит,
    # Index не удерживается: после серии поиска stats всегда показывает покой
    ps.save_registry({"p": project})
    ps.update(project)
    srv = ps.make_server(0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{port}/api/search?q={urllib.parse.quote('текст')}&project=p"
        for _ in range(3):
            assert json.load(urllib.request.urlopen(url))["hits"]
    finally:
        srv.shutdown()
        srv.server_close()
    s = ps.stats(project)
    assert s["indexing"] == {"done": 0, "total": 0} and s["error"] is None


def test_stale_progress_reported_idle(project):
    # прерванный писатель оставил progress-файл с total>0: старше порога — не «активен»
    ps.update(project)
    p = ps.progress_path(project)
    p.write_text(
        json.dumps(
            {"done": 3, "total": 10, "error": None, "updated": time.time() - 3600}
        ),
        encoding="utf-8",
    )
    s = ps.stats(project)
    assert s["indexing"] == {"done": 0, "total": 0}
