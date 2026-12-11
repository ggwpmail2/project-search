import contextlib
import json
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

import project_search as ps


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    srv = ps.make_server(0)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()

    def request(path, method="GET", body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{srv.server_address[1]}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        try:
            response = urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            assert response.headers.get("Access-Control-Allow-Origin") is None
            return response.status, json.loads(response.read() or b"null")

    request.server = srv
    try:
        yield request
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join()


def test_create_project_api(api, tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    status, body = api(
        "/api/projects", "POST", {"id": " repo ", "root": str(root), "kinds": ["code"]}
    )
    assert status == 201 and body["project"]["id"] == "repo"
    assert set(body["project"]) >= {"id", "root", "code"}
    status, body = api(
        "/api/projects", "POST", {"id": "repo", "root": str(root), "kinds": ["wiki"]}
    )
    assert (status, body) == (409, {"error": "проект уже существует"})
    assert set(ps.load_registry()["repo"]) == {"id", "root", "code"}


@pytest.mark.parametrize("id_field", [{}, {"id": ""}, {"id": " \t "}])
def test_create_project_defaults_to_real_root_basename(api, tmp_path, id_field):
    root = tmp_path / "Мой проект"
    root.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    status, body = api(
        "/api/projects",
        "POST",
        {"root": str(alias), "kinds": ["code", "code", "wiki"], **id_field},
    )
    assert status == 201
    assert set(body["project"]) == {"id", "root", "code", "wiki"}
    assert body["project"]["id"] == "Мой проект"
    assert body["project"]["root"] == str(root.resolve())


@pytest.mark.parametrize("pid", [".", "..", "a/b", r"a\b", None])
def test_create_project_rejects_invalid_id_without_changing_registry(
    api, tmp_path, pid
):
    ps.add_project("existing", str(tmp_path), ["code"])
    before = ps.load_registry()

    status, body = api(
        "/api/projects", "POST", {"id": pid, "root": str(tmp_path), "kinds": ["code"]}
    )

    assert status == 400
    assert "id проекта" in body["error"]
    assert ps.load_registry() == before


def test_create_and_delete_project_with_unicode_and_spaces(api, tmp_path):
    pid = "Мой проект.v2"
    status, body = api(
        "/api/projects",
        "POST",
        {"id": f" {pid} ", "root": str(tmp_path), "kinds": ["code"]},
    )
    assert status == 201 and body["project"]["id"] == pid
    assert api(f"/api/projects/{urllib.parse.quote(pid)}", "DELETE")[0] == 200
    assert ps.load_registry() == {}


def test_create_project_validation(api, tmp_path):
    assert (
        api(
            "/api/projects",
            "POST",
            {"root": str(tmp_path / "missing"), "kinds": ["code"]},
        )[0]
        == 400
    )
    source = tmp_path / "source.py"
    source.touch()
    assert (
        api("/api/projects", "POST", {"root": str(source), "kinds": ["code"]})[0] == 400
    )
    for fields in (
        {"kinds": []},
        {"kinds": ["bad"]},
        {"kinds": "code"},
        {"kinds": [{}]},
        {"root": 3},
        {"id": []},
    ):
        body = {"id": "x", "root": str(tmp_path), "kinds": ["code"], **fields}
        assert api("/api/projects", "POST", body)[0] == 400
    assert ps.load_registry() == {}


def test_project_mutations_require_json_and_loopback_host(api, tmp_path):
    body = {"root": str(tmp_path), "kinds": ["code"]}
    assert api("/api/projects", "POST", body, {"Content-Type": "text/plain"})[0] == 415
    assert api("/api/projects", "POST", body, {"Host": "invalid.example"})[0] == 403
    assert api("/api/projects", "POST", body)[0] == 201
    path = f"/api/projects/{tmp_path.name}"
    assert api(path, "DELETE", headers={"Content-Type": "text/plain"})[0] == 415
    assert api(path, "DELETE", headers={"Host": "invalid.example"})[0] == 403
    assert tmp_path.name in ps.load_registry()


def test_delete_project_api_removes_registry_and_index(api, tmp_path, fake_model):
    root = tmp_path / "repo"
    root.mkdir()
    source = root / "a.py"
    source.write_text("print(1)\n", encoding="utf-8")
    cfg = ps.add_project("re po", str(root), ["code"])
    ps.update(cfg)
    db = ps.db_path(cfg)
    assert db.exists()
    # Имитируем оставшиеся после прерванной записи спутники.
    for suffix in ("-wal", "-shm"):
        db.with_name(db.name + suffix).touch()
    path = "/api/projects/re%20po"
    assert api(path, "DELETE") == (
        200,
        {"deleted": {"project": "re po", "index_files": 5}},
    )
    assert "re po" not in ps.load_registry()
    assert not list(db.parent.glob(db.name + "*"))
    assert source.read_text(encoding="utf-8") == "print(1)\n"
    assert api(path, "DELETE")[0] == 404


def test_delete_project_succeeds_when_index_file_cannot_be_unlinked(
    api, tmp_path, fake_model, monkeypatch
):
    root = tmp_path / "repo"
    root.mkdir()
    cfg = ps.add_project("repo", str(root), ["code"])
    ps.update(cfg)
    db = ps.db_path(cfg)
    progress = ps.progress_path(cfg)
    assert db.exists() and progress.exists()
    unlink = Path.unlink

    def unlink_except_db(path, *args, **kwargs):
        if path == db:
            raise PermissionError("index file is in use")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink_except_db)
    assert api("/api/projects/repo", "DELETE") == (
        200,
        {"deleted": {"project": "repo", "index_files": 2}},
    )
    assert "repo" not in ps.load_registry()
    assert db.exists() and not progress.exists()


def test_delete_project_refuses_while_locked(api, tmp_path, fake_model):
    root = tmp_path / "repo"
    root.mkdir()
    cfg = ps.add_project("repo", str(root), ["code"])
    previous = ps.cache_dir() / f"{ps._project_index_prefix(cfg)}-0.db"
    previous.write_bytes(b"older index")
    with ps._index_lock(cfg):
        assert api("/api/projects/repo", "DELETE") == (
            409,
            {"error": "идёт индексация"},
        )
    assert "repo" in ps.load_registry()
    assert previous.read_bytes() == b"older index"
    assert not previous.with_name(previous.name + ".lock").exists()
    assert api("/api/projects/repo", "DELETE")[0] == 200
    assert not previous.exists()


def test_delete_project_refuses_while_api_reindex_is_running(api, tmp_path):
    ps.add_project("repo", str(tmp_path), ["code"])
    with api.server.reindex_lock:
        api.server.reindex_jobs["repo"] = {"running": True}
    assert api("/api/projects/repo", "DELETE") == (409, {"error": "идёт индексация"})
    assert "repo" in ps.load_registry()


def test_delete_project_cleans_owned_legacy_and_pointed_indexes(api, tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    cfg = ps.add_project("repo", str(root), ["code"])
    cache = ps.cache_dir()
    pointed = cache / "old-pointer.db"
    ps.save_registry({"repo": {**cfg, "db": str(pointed)}})
    owned = cache / "0123456789ab.db"
    other = cache / "abcdef012345.db"
    for path, db_root in ((pointed, root), (owned, root), (other, tmp_path)):
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute("create table meta (k text primary key, v text)")
            db.execute("insert into meta values ('root', ?)", (str(db_root),))
    assert api("/api/projects/repo", "DELETE") == (
        200,
        {"deleted": {"project": "repo", "index_files": 2}},
    )
    assert not pointed.exists() and not owned.exists()
    assert other.exists()


def test_delete_project_does_not_follow_db_pointer_outside_cache(api, tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    source = root / "data.db"
    source.write_bytes(b"project data")
    cfg = ps.add_project("repo", str(root), ["code"])
    ps.save_registry({"repo": {**cfg, "db": str(source)}})
    assert api("/api/projects/repo", "DELETE") == (
        200,
        {"deleted": {"project": "repo", "index_files": 0}},
    )
    assert source.read_bytes() == b"project data"
