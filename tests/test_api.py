import json
import threading
import urllib.error
import urllib.parse
import urllib.request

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
    # best-effort: пустой индекс не падает, известные поля на месте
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
    finally:
        srv.shutdown()
        srv.server_close()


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
