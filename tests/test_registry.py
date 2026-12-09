import os, json
import shutil
import subprocess

import pytest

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
    cfg = ps.default_config("p", str(tmp_path), ["code", "text", "wiki"])
    cfg["text"]["paths"] = ["book"]
    files = dict(ps.list_files(cfg))
    assert files["src/a.py"] == "code"
    # .md подходит и text, и wiki — text раньше в KINDS, значит побеждает он
    assert files["book/a.md"] == "text"


def test_walk_keeps_file_allowed_by_other_kind(tmp_path):
    (tmp_path / "vendor").mkdir()
    (tmp_path / "vendor" / "README.md").write_text("x", encoding="utf-8")
    cfg = ps.default_config("p", str(tmp_path), ["code", "text"])
    assert dict(ps.list_files(cfg))["vendor/README.md"] == "text"


def test_resolve_project_by_cwd(tmp_path):
    reg = {"p": {**ps.default_config("p", str(tmp_path), ["code"])}}
    assert ps.resolve_project(None, str(tmp_path / "sub"), reg=reg)["id"] == "p"


def test_resolve_project_sibling_prefix_not_matched(tmp_path):
    reg = {"p": ps.default_config("p", str(tmp_path), ["code"])}
    with pytest.raises(SystemExit):
        ps.resolve_project(
            None, str(tmp_path.parent / (tmp_path.name + "-other")), reg=reg
        )


def test_add_project_sections_in_kinds_order(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    cfg = ps.add_project("p", str(tmp_path), ["wiki", "code"])
    assert list(cfg) == ["id", "root", "code", "wiki"]


def test_add_project_reorders_supplied_config(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    cfg = ps.add_project(
        "p", str(tmp_path), ["code"], config={"wiki": {}, "text": {}, "code": {}}
    )
    assert list(cfg) == ["id", "root", "code", "text", "wiki"]


def test_add_project_unknown_kind_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    with pytest.raises(SystemExit) as ei:
        ps.add_project("p", str(tmp_path), ["wki"])
    assert "wiki" in str(ei.value)  # сообщение перечисляет допустимые виды
    assert ps.load_registry() == {}  # бросок до записи реестра


def test_git_listing_handles_nonascii_names(tmp_path):
    if not shutil.which("git"):
        pytest.skip("git недоступен")
    subprocess.run(["git", "init", "-q", "."], cwd=tmp_path, check=True)
    (tmp_path / "résumé.md").write_text("x", encoding="utf-8")
    cfg = ps.default_config("p", str(tmp_path), ["text"])
    assert dict(ps.list_files(cfg))["résumé.md"] == "text"


def test_git_root_name_ending_with_newline(tmp_path):
    # каталог "project\n": git печатает toplevel + перевод строки, срезать можно ровно один
    if not shutil.which("git"):
        pytest.skip("git недоступен")
    d = tmp_path / "project\n"
    (d / ".hidden").mkdir(parents=True)
    (d / ".hidden" / "a.txt").write_text("x", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "."], cwd=d, check=True)
    subprocess.run(["git", "add", "-f", ".hidden/a.txt"], cwd=d, check=True)
    cfg = ps.default_config("p", str(d), ["text"])
    assert dict(ps.list_files(cfg))[".hidden/a.txt"] == "text"
