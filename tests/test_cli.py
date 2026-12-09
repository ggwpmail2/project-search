import pytest

import project_search as ps


@pytest.fixture(autouse=True)
def no_rerank(monkeypatch):
    # статус и поиск не должны трогать живой реранкер
    monkeypatch.setattr(ps, "RERANK_URL", "0")


def test_add_and_search_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "a.md").write_text("текст " * 300, encoding="utf-8")
    rc = ps.main(["add", "--id", "p", "--root", str(tmp_path / "p"), "--kind", "text"])
    assert rc == 0
    assert "p" in ps.load_registry()


def test_mcp_command_dispatch(monkeypatch):
    import mcp_server

    called = []
    monkeypatch.setattr(mcp_server, "serve", lambda: called.append(True))
    assert ps.main(["mcp"]) == 0
    assert called == [True]


def test_selftest_runs(capsys):
    ps.selftest()
    assert "ok" in capsys.readouterr().out


def test_index_status_search_cli(tmp_path, monkeypatch, capsys, fake_model):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.md").write_text("# Глава\n" + "текст " * 300, encoding="utf-8")
    assert ps.main(["add", "--id", "p", "--root", str(root), "--kind", "text"]) == 0
    assert ps.main(["index", "p"]) == 0
    assert "файлов изменено 1" in capsys.readouterr().out
    assert ps.main(["status", "p"]) == 0
    out = capsys.readouterr().out
    assert "text: 1 файлов, 1 кусков" in out and "реранкер" in out
    assert ps.main(["search", "текст", "--project", "p", "--kind", "text"]) == 0
    out = capsys.readouterr().out
    assert "a.md" in out and "[text]" in out


def test_add_kind_default_and_repeat(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "r"
    root.mkdir()
    assert ps.main(["add", "--id", "a", "--root", str(root)]) == 0
    assert set(ps.KINDS) & set(ps.load_registry()["a"]) == {"code"}
    assert (
        ps.main(
            [
                "add",
                "--id",
                "b",
                "--root",
                str(root),
                "--kind",
                "text",
                "--kind",
                "wiki",
            ]
        )
        == 0
    )
    # явные --kind заменяют дефолт: code не подмешивается к text/wiki проектам
    assert set(ps.KINDS) & set(ps.load_registry()["b"]) == {"text", "wiki"}
    # append+shared-default не должен протекать между вызовами main()
    assert ps.main(["add", "--id", "c", "--root", str(root)]) == 0
    assert set(ps.KINDS) & set(ps.load_registry()["c"]) == {"code"}


def _down(texts, *a, **k):
    raise ps.EmbedDown(ps.EMBED_DOWN)


def _down_model(*a, **k):
    raise ps.EmbedDown(ps.EMBED_DOWN)


def test_status_embed_down_reports_rerank_and_rc1(
    tmp_path, monkeypatch, capsys, fake_model
):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.md").write_text("# Глава\n" + "текст " * 300, encoding="utf-8")
    assert ps.main(["add", "--id", "p", "--root", str(root), "--kind", "text"]) == 0
    assert ps.main(["index", "p"]) == 0  # индекс наполняется на fake-эмбеддингах
    monkeypatch.setattr(ps, "embed", _down)
    monkeypatch.setattr(ps, "model_id", _down_model)
    rc = ps.main(["status", "p"])
    assert rc == 1
    out, err = capsys.readouterr()
    assert "реранкер:    0 — отключён" in out and "эмбеддинги" in out
    assert "не отвечает" in err
    # индекс (путь = хэш модели) недоступен — строки индекса печатаются как "—"
    assert "индекс:      —" in out
    # модель известна, индекс открыт — падает только ping: пишем аутейдж с моделью, rc 0
    monkeypatch.setattr(ps, "model_id", lambda *a, **k: "fake")
    rc = ps.main(["status", "p"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "реранкер:    0 — отключён" in out and "файлов:      1 из" in out
    assert "(fake)" in out and "НЕ ОТВЕЧАЕТ" in out


def test_embed_down_returns_1(tmp_path, monkeypatch, capsys, fake_model):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.md").write_text("текст " * 300, encoding="utf-8")
    assert ps.main(["add", "--id", "p", "--root", str(root), "--kind", "text"]) == 0
    monkeypatch.setattr(ps, "embed", _down)
    rc = ps.main(["search", "текст", "--project", "p"])
    assert rc == 1
    assert "не отвечает" in capsys.readouterr().err


def test_search_unknown_project_exits(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    with pytest.raises(SystemExit):
        ps.main(["search", "вопрос", "--project", "nope"])


def test_status_missing_index_creates_no_files(
    tmp_path, monkeypatch, capsys, fake_model
):
    # status открывает индекс только для чтения: без индекса не создаёт ни БД, ни lock
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.md").write_text("текст " * 300, encoding="utf-8")
    assert ps.main(["add", "--id", "p", "--root", str(root), "--kind", "text"]) == 0
    home = tmp_path / "home"
    before = sorted(p.name for p in home.iterdir())
    assert ps.main(["status", "p"]) == 0
    assert "индекс:" in capsys.readouterr().out
    after = sorted(p.name for p in home.iterdir())
    assert after == before  # status ничего не создал


def test_index_failure_terminates_progress_line(tmp_path, monkeypatch, capsys):
    # сбой после вывода прогресса: строка \r обязана завершиться переносом перед ошибкой
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.md").write_text("текст " * 300, encoding="utf-8")
    assert ps.main(["add", "--id", "p", "--root", str(root), "--kind", "text"]) == 0

    def fake_update(cfg, progress=None, log=lambda *a: None):
        log("1/1 файлов")  # прогресс напечатан, затем сбой
        raise ps.EmbedDown(ps.EMBED_DOWN)

    monkeypatch.setattr(ps, "update", fake_update)
    assert ps.main(["index", "p"]) == 1
    err = capsys.readouterr().err
    assert "файлов\r\n" in err  # строка прогресса завершена переносом перед ошибкой
