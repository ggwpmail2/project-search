import json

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


# --- providers / model / reindex ---


class _R:
    def __init__(self, payload):
        self._b = json.dumps(payload).encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_providers_list_add_remove_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MY_KEY", "topsecret")
    assert ps.main(["providers", "list"]) == 0
    out = capsys.readouterr().out
    assert "local-embed" in out and "local-rerank" in out
    assert (
        ps.main(
            [
                "providers",
                "add",
                "cloud",
                "--type",
                "embed",
                "--url",
                "https://api.example/v1/embeddings",
                "--model",
                "m1",
                "--key-env",
                "MY_KEY",
            ]
        )
        == 0
    )
    assert "cloud" in capsys.readouterr().out
    assert ps.main(["providers", "list"]) == 0
    out = capsys.readouterr().out
    assert "cloud" in out and "m1" in out and "MY_KEY" in out  # имя переменной — можно
    assert "topsecret" not in out  # значение ключа — никогда
    assert ps.main(["providers", "remove", "cloud"]) == 0
    assert "cloud" not in ps.load_providers()
    with pytest.raises(SystemExit):  # повторное удаление — явная ошибка
        ps.main(["providers", "remove", "cloud"])


def test_providers_test_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    # embed с явной model: model_id без сети
    ps.add_provider("e2", "embed", ps.EMBED_URL, model="fake")
    assert ps.main(["providers", "test", "e2"]) == 0
    assert "fake" in capsys.readouterr().out
    # embed без model и с мёртвым url: EmbedDown → main, rc 1, сообщение в stderr
    ps.add_provider("dead", "embed", "http://127.0.0.1:1/v1/embeddings")
    assert ps.main(["providers", "test", "dead"]) == 1
    assert "не отвечает" in capsys.readouterr().err
    # реранкер с url «0» — отключён, это не ошибка
    ps.add_provider("off", "rerank", "0")
    assert ps.main(["providers", "test", "off"]) == 0
    assert "отключён" in capsys.readouterr().out
    # реранкер мёртвый → пинг не прошёл → rc 1
    ps.add_provider("rd", "rerank", "http://127.0.0.1:1/v1/rerank")
    assert ps.main(["providers", "test", "rd"]) == 1
    assert "НЕ ОТВЕЧАЕТ" in capsys.readouterr().err
    # реранкер живой (фейковый ответ) → работает, rc 0
    ps.add_provider("rok", "rerank", "https://api.example/v1/rerank")
    monkeypatch.setattr(
        ps.urllib.request,
        "urlopen",
        lambda req, timeout=None: _R(
            {"results": [{"index": 0, "relevance_score": 0.5}]}
        ),
    )
    assert ps.main(["providers", "test", "rok"]) == 0
    assert "работает" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="nope"):
        ps.main(["providers", "test", "nope"])


def test_model_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "p"
    root.mkdir()
    assert ps.main(["add", "--id", "p", "--root", str(root), "--kind", "text"]) == 0
    ps.add_provider("e2", "embed", "http://127.0.0.1:9/v1/embeddings", model="m")
    assert ps.main(["model", "p", "--embed", "e2", "--rerank", "0"]) == 0
    out = capsys.readouterr().out
    assert "e2" in out and "отключён" in out
    assert ps.load_registry()["p"]["models"] == {"embed": "e2", "rerank": "0"}
    # без флагов — только показ назначения
    assert ps.main(["model", "p"]) == 0
    out = capsys.readouterr().out
    assert "e2" in out and "отключён" in out
    # неизвестный профиль: ошибка и реестр не изменён
    with pytest.raises(SystemExit, match="nope"):
        ps.main(["model", "p", "--embed", "nope"])
    assert ps.load_registry()["p"]["models"]["embed"] == "e2"


def test_reindex_cli_switches_and_keeps_old_db(
    tmp_path, monkeypatch, capsys, fake_model
):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.md").write_text("# Глава\n" + "текст " * 300, encoding="utf-8")
    assert ps.main(["add", "--id", "p", "--root", str(root), "--kind", "text"]) == 0
    assert ps.main(["index", "p"]) == 0
    capsys.readouterr()
    old_db = ps.db_path(ps.load_registry()["p"])  # local-embed
    assert (
        ps.main(
            [
                "providers",
                "add",
                "e2",
                "--type",
                "embed",
                "--url",
                ps.EMBED_URL,
                "--model",
                "fake",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert ps.main(["reindex", "p", "--embed", "e2"]) == 0
    out = capsys.readouterr().out
    assert "файлов изменено 1" in out and "кусков" in out and "e2" in out
    assert ps.load_registry()["p"]["models"]["embed"] == "e2"
    new_db = ps.db_path(ps.load_registry()["p"])
    assert new_db != old_db and old_db.exists()  # старый файл остался


def test_reindex_cli_failure_keeps_old_profile(
    tmp_path, monkeypatch, capsys, fake_model
):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.md").write_text("# Глава\n" + "текст " * 300, encoding="utf-8")
    assert ps.main(["add", "--id", "p", "--root", str(root), "--kind", "text"]) == 0
    assert ps.main(["index", "p"]) == 0
    capsys.readouterr()
    old_db = ps.db_path(ps.load_registry()["p"])
    ps.add_provider("bad", "embed", "http://127.0.0.1:1/v1/embeddings")
    monkeypatch.setattr(ps, "embed", _down)  # сборка нового индекса падает
    assert ps.main(["reindex", "p", "--embed", "bad"]) == 1
    assert "не отвечает" in capsys.readouterr().err
    reg = ps.load_registry()["p"]
    assert "models" not in reg  # профиль не переключился
    assert ps.provider_for(reg, "embed")["id"] == "local-embed"
    assert old_db.exists()
