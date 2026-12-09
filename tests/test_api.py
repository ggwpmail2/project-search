import json
import shutil
import subprocess
import threading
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
        "error",
    }
    assert s["files"] == {"total": 1, "indexed": 0}
    assert s["indexing"] == {"done": 0, "total": 0}
    assert s["updated"] is None and s["error"] is None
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
        g = json.load(
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/graph?project=p")
        )
        assert set(g) == {"nodes", "edges"}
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
        for path in ("/api/search?project=p", "/api/search?q=a&project=nope"):
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(f"http://127.0.0.1:{port}{path}")
            assert e.value.code == 400 and "error" in json.load(e.value)
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/nothing")
        assert e.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_is_readonly(project):
    # GET-ы не создают и не изменяют индекс: ни БД, ни wal/shm, ни реестр
    ps.save_registry({"p": project})
    ps.update(project)
    (Path(project["root"]) / "a.md").write_text(
        "# Раздел\n" + "новое " * 300, encoding="utf-8"
    )  # непросроченный источник: write-путь его бы переиндексировал

    def snap():
        return {
            f.name: (f.stat().st_mtime_ns, f.stat().st_size)
            for f in ps.cache_dir().iterdir()
        }

    before = snap()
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
    assert snap() == before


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
