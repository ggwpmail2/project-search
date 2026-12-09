import json
from pathlib import Path

import pytest

import project_search as ps


class _Resp:
    """Ответ urlopen с готовым JSON для тестов embed()."""

    def __init__(self, payload):
        self._b = json.dumps(payload).encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_update_counts_and_schema(project):
    changed, gone, chunks = ps.update(project)
    assert (changed, gone) == (1, 0) and chunks >= 1
    db = ps.db_for(project)
    assert db.execute("select count(*) from chunks").fetchone()[0] == chunks
    assert db.execute("select count(*) from files").fetchone()[0] == 1


def test_update_is_incremental(project):
    ps.update(project)
    assert ps.update(project)[:2] == (0, 0)


def test_update_drops_deleted(project):
    ps.update(project)
    Path(project["root"], "a.md").unlink()
    changed, gone, _ = ps.update(project)
    assert (changed, gone) == (0, 1)
    assert ps.db_for(project).execute("select count(*) from chunks").fetchone()[0] == 0


def test_embed_input_carries_prefix_and_head(project, monkeypatch):
    real = ps.embed
    inputs = []

    def spy(texts):
        inputs.extend(texts)
        return real(texts)

    monkeypatch.setattr(ps, "embed", spy)
    ps.update(project)
    assert inputs and all(t.startswith("task: search result | ") for t in inputs)
    # заголовок секции попадает в title (head), а не путь файла
    assert any("title: Раздел |" in t for t in inputs)
    assert not any("title: a.md" in t for t in inputs)


def test_fts_rows_follow_chunks_and_kind(project):
    ps.update(project)
    db = ps.db_for(project)
    # text-куски идут в fts_text, wiki/text не трогают fts_code
    assert (
        db.execute("select count(*) from fts_text").fetchone()[0]
        == db.execute("select count(*) from chunks").fetchone()[0]
    )
    assert db.execute("select count(*) from fts_code").fetchone()[0] == 0
    Path(project["root"], "a.md").unlink()
    ps.update(project)
    assert db.execute("select count(*) from fts_text").fetchone()[0] == 0


def test_embed_rejects_short_or_bad_index_response(monkeypatch):
    def urlopen(req, timeout=None):
        n = len(json.loads(req.data)["input"])
        return _Resp(
            {"data": [{"index": 0, "embedding": [1.0, 0.0]} for _ in range(n - 1)]}
        )

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    with pytest.raises(RuntimeError):
        ps.embed(["a", "b", "c"])  # меньше векторов, чем входов, и индексы не 0..n-1


def test_embed_rejects_zero_vector(monkeypatch):
    monkeypatch.setattr(
        ps.urllib.request,
        "urlopen",
        lambda req, timeout=None: _Resp(
            {"data": [{"index": 0, "embedding": [0.0, 0.0]}]}
        ),
    )
    with pytest.raises(RuntimeError):  # деление на нулевую норму дало бы NaN
        ps.embed(["a"])


def test_embed_down_names_env_var():
    assert "PROJECT_SEARCH_EMBED_URL" in ps.EMBED_DOWN


def test_update_aborts_on_short_embed_without_touching_rows(project, monkeypatch):
    ps.update(project)
    db = ps.db_for(project)
    before = db.execute("select count(*) from chunks").fetchone()[0]
    mtime0 = db.execute("select mtime from files").fetchone()[0]
    db.close()
    Path(project["root"], "a.md").write_text(
        "# Другое\n" + "данные " * 300, encoding="utf-8"
    )
    import numpy as np

    monkeypatch.setattr(
        ps, "embed", lambda ts: np.ones((len(ts) - 1, 2), dtype=np.float32)
    )
    with pytest.raises(RuntimeError):
        ps.update(project)
    db = ps.db_for(project)
    assert db.execute("select count(*) from chunks").fetchone()[0] == before
    assert (
        db.execute("select mtime from files").fetchone()[0] == mtime0
    )  # не перезаписан


def test_update_skips_file_vanished_before_stat(project, monkeypatch):
    real = ps.list_files
    monkeypatch.setattr(
        ps, "list_files", lambda cfg: real(cfg) + [("ghost.md", "text")]
    )
    changed, gone, n = ps.update(project)
    assert (changed, gone) == (1, 0) and n >= 1


def test_update_skips_file_vanished_before_read(project, monkeypatch):
    real = ps.changes

    def flaky(cfg, db):
        changed, gone, current = real(cfg, db)
        changed.append("ghost.md")  # жив на момент stat, мёртв на момент open
        current["ghost.md"] = ("text", 0.0)
        return changed, gone, current

    monkeypatch.setattr(ps, "changes", flaky)
    changed, gone, n = ps.update(project)
    assert (changed, gone) == (2, 0) and n >= 1


def test_schema_mismatch_wipes_index_tables(project):
    ps.update(project)
    db = ps.db_for(project)
    db.execute("insert or replace into meta values('schema', '0')")
    db.execute("insert or replace into meta values('junk', '1')")
    db.commit()
    db.close()
    db = ps.db_for(project)
    assert db.execute("select count(*) from chunks").fetchone()[0] == 0
    assert db.execute("select count(*) from files").fetchone()[0] == 0
    assert db.execute("select v from meta where k='schema'").fetchone() == ("1",)
    assert db.execute("select count(*) from meta where k='junk'").fetchone()[0] == 1


def test_embed_rejects_infinite_norm(monkeypatch):
    # [1e30, 0] конечен в float32, но норма переполняется в inf;
    # деление даёт нулевой вектор — он должен быть отвергнут
    monkeypatch.setattr(
        ps.urllib.request,
        "urlopen",
        lambda req, timeout=None: _Resp(
            {"data": [{"index": 0, "embedding": [1e30, 0.0]}]}
        ),
    )
    with pytest.raises(RuntimeError):
        ps.embed(["a"])


def test_same_root_different_projects_get_own_db(tmp_path, monkeypatch, fake_model):
    # два проекта с одним root и разными kinds не должны вытеснять друг друга
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "shared"
    root.mkdir()
    (root / "a.md").write_text("# Раздел\n" + "текст " * 200, encoding="utf-8")
    (root / "b.py").write_text(
        "def getUserProfile(user):\n    return 1\n" * 30, encoding="utf-8"
    )
    cfg_a = ps.default_config("a", str(root), ["text"])
    cfg_b = ps.default_config("b", str(root), ["code"])
    assert ps.db_path(cfg_a) != ps.db_path(cfg_b)
    ps.update(cfg_a)
    ps.update(cfg_b)
    db = ps.db_for(cfg_a)
    assert db.execute("select count(*) from files").fetchone()[0] == 1
    assert db.execute("select count(*) from chunks").fetchone()[0] >= 1
    db.close()
