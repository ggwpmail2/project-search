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


def test_spec_example_config_verbatim(tmp_path, monkeypatch):
    # конфиг из spec (design.md): опущены max_file/exclude/paths — дефолты не должны давать KeyError
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    (tmp_path / "vendor").mkdir(parents=True)
    (tmp_path / "glavy").mkdir(parents=True)
    (tmp_path / "docs" / "wiki").mkdir(parents=True)
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "vendor" / "v.py").write_text("y = 2\n", encoding="utf-8")
    (tmp_path / "glavy" / "g.md").write_text("# G\n", encoding="utf-8")
    (tmp_path / "docs" / "wiki" / "w.md").write_text("# W\n", encoding="utf-8")
    cfg = {
        "id": "plitkamoscow",
        "root": str(tmp_path),
        "code": {"exts": [".py"], "exclude": "(^|/)(vendor|node_modules)/"},
        "text": {"paths": ["glavy"], "exts": [".md", ".txt"]},
        "wiki": {"paths": ["docs/wiki"], "exts": [".md"]},
    }
    files = dict(ps.list_files(cfg))
    assert files["a.py"] == "code"
    assert "vendor/v.py" not in files
    assert files["glavy/g.md"] == "text"
    assert files["docs/wiki/w.md"] == "wiki"


def test_empty_paths_disables_kind(tmp_path):
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    cfg = {"id": "p", "root": str(tmp_path), "text": {"paths": [], "exts": [".md"]}}
    assert ps.list_files(cfg) == []


def test_out_of_root_symlink_skipped(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.md").write_text("текст " * 100, encoding="utf-8")
    outside = tmp_path / "outside.md"
    outside.write_text("секрет " * 100, encoding="utf-8")
    try:
        os.symlink(outside, root / "escape.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlink недоступен")
    cfg = ps.default_config("p", str(root), ["text"])
    files = dict(ps.list_files(cfg))
    assert "a.md" in files and "escape.md" not in files


def test_posix_backslash_name_preserved(tmp_path, monkeypatch):
    # на POSIX «\» — обычный символ имени; нормализация разделителей только на Windows
    if os.name == "nt":
        pytest.skip("обратный слэш в имени файла — только POSIX")
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a\\b.md").write_text("текст " * 100, encoding="utf-8")
    cfg = ps.default_config("p", str(root), ["text"])
    assert "a\\b.md" in dict(ps.list_files(cfg))


def test_git_root_name_ending_with_newline(tmp_path):
    # каталог "project\n": git печатает toplevel + перевод строки, срезать можно ровно один
    if os.name == "nt":
        pytest.skip("перевод строки в имени каталога недоступен на Windows")
    if not shutil.which("git"):
        pytest.skip("git недоступен")
    d = tmp_path / "project\n"
    (d / ".hidden").mkdir(parents=True)
    (d / ".hidden" / "a.txt").write_text("x", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "."], cwd=d, check=True)
    subprocess.run(["git", "add", "-f", ".hidden/a.txt"], cwd=d, check=True)
    cfg = ps.default_config("p", str(d), ["text"])
    assert dict(ps.list_files(cfg))[".hidden/a.txt"] == "text"
