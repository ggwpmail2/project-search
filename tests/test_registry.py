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
