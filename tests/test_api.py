import json
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

import project_search as ps


@pytest.fixture(autouse=True)
def no_rerank(monkeypatch):
    # поиск через API не должен трогать живой реранкер
    monkeypatch.setattr(ps, "RERANK_URL", "0")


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
        assert json.load(gr) == {"nodes": [], "edges": []}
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
        " className: '', title: '', appendChild(c) { this.children.push(c); } });"
        "globalThis.document = { createElement: mk };"
        "const p = {id:'p',root:'/srv/proj',files:{total:5,indexed:3},"
        "chunks:{text:12,code:2},size_mb:1.5,updated:null,error:null};"
        "const row = m.buildProjectRow(p);"
        "console.log(JSON.stringify({cells: m.projectRowCells(p),"
        " tag: row.tag, rendered: row.children.map((td) => td.textContent)}));"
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
    assert got["rendered"] == expected  # children — заполненные ячейки
    assert "p" in got["rendered"] and "/srv/proj" in got["rendered"]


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


def test_graph_without_project_returns_empty(project):
    # панель шлёт /api/graph без project — обязана получить пустую форму 200, а не 400
    ps.save_registry({"p": project})
    srv = ps.make_server(0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/graph")
        assert r.status == 200 and json.load(r) == {"nodes": [], "edges": []}
    finally:
        srv.shutdown()
        srv.server_close()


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
