import json
import os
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

    def spy(texts, *a, **k):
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
        ps, "embed", lambda ts, *a, **k: np.ones((len(ts) - 1, 2), dtype=np.float32)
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


def test_scan_failure_preserves_index(project, monkeypatch):
    ps.update(project)
    db = ps.db_for(project)
    before = db.execute("select count(*) from chunks").fetchone()[0]
    db.close()

    def boom(cfg):
        raise OSError("корень недоступен")

    monkeypatch.setattr(ps, "list_files", boom)
    with pytest.raises(OSError):
        ps.update(project)  # сбой обхода бросает ДО удалений — индекс цел
    db = ps.db_for(project)
    assert db.execute("select count(*) from chunks").fetchone()[0] == before
    assert db.execute("select count(*) from files").fetchone()[0] == 1
    db.close()


def test_readonly_sees_open_writer_commit(project):
    ps.update(project)
    dbpath = ps.db_path(project)
    size_before = dbpath.stat().st_size
    w = ps.db_for(project)  # writer-соединение остаётся открытым (WAL не чекапоинтится)
    w.execute("insert into files values('extra.md','text',0)")
    w.commit()
    ro = ps.db_for(project, readonly=True)
    paths = {r[0] for r in ro.execute("select path from files")}
    assert "extra.md" in paths  # mode=ro видит committed-данные открытого писателя
    ro.close()
    w.close()
    assert dbpath.stat().st_size == size_before  # чтение/чтение-WAL не писало main-DB


def test_fts_rowids_match_chunks_both_tables(tmp_path, monkeypatch, fake_model):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.md").write_text("# Раздел\n" + "текст " * 200, encoding="utf-8")
    (root / "b.py").write_text("def handler():\n    return 1\n" * 30, encoding="utf-8")
    cfg = ps.default_config("p", str(root), ["code", "text"])
    ps.update(cfg)
    db = ps.db_for(cfg)
    chunk_kind = dict(db.execute("select rowid, kind from chunks"))
    for kind, table in (("code", "fts_code"), ("text", "fts_text")):
        fts_rows = {r[0] for r in db.execute(f"select rowid from {table}")}
        assert fts_rows == {rid for rid, k in chunk_kind.items() if k == kind}
    db.close()


def test_concurrent_updates_serialized(project):
    # best-effort: flock на per-index lock не даёт писателям переплетаться
    import threading

    ps.update(project)
    (Path(project["root"]) / "a.md").write_text(
        "# Параллель\n" + "данные " * 300, encoding="utf-8"
    )
    errs = []

    def worker():
        try:
            ps.update(project)
        except Exception as e:  # noqa: BLE001 — тест должен поймать любой сбой
            errs.append(e)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errs
    db = ps.db_for(project)
    assert db.execute("select count(*) from files").fetchone()[0] == 1
    assert db.execute("select count(*) from chunks").fetchone()[0] >= 1
    assert (
        db.execute("select count(*) from chunks").fetchone()[0]
        == db.execute("select count(*) from fts_text").fetchone()[0]
    )
    db.close()


def test_embed_rejects_tiny_norm(monkeypatch):
    # [1e-38, 0] — денормальная норма: отвергается ДО деления, без предупреждений
    monkeypatch.setattr(
        ps.urllib.request,
        "urlopen",
        lambda req, timeout=None: _Resp(
            {"data": [{"index": 0, "embedding": [1e-38, 0.0]}]}
        ),
    )
    with pytest.raises(RuntimeError):
        ps.embed(["a"])


def test_embed_infinite_norm_emits_no_warning(monkeypatch):
    # [1e30, 0] переполняет норму в inf: отвергается, но БЕЗ numpy-предупреждения
    monkeypatch.setattr(
        ps.urllib.request,
        "urlopen",
        lambda req, timeout=None: _Resp(
            {"data": [{"index": 0, "embedding": [1e30, 0.0]}]}
        ),
    )
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)  # переполнение -> исключение
        with pytest.raises(RuntimeError):
            ps.embed(["a"])


@pytest.mark.skipif(os.name == "nt", reason="жёстко задан POSIX-корень «/»")
def test_escapes_bare_root_and_trailing_sep(tmp_path):
    # root «/» или с хвостовым разделителем: раньше root+os.sep давал «//» и отсекал всё
    assert ps._escapes("/", "/etc/hosts") is False
    root = str(tmp_path) + os.sep
    assert ps._escapes(root, os.path.join(root, "a.md")) is False
    outside = str(tmp_path.parent / (tmp_path.name + "sib") / "a.md")
    assert ps._escapes(root, outside) is True


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="на Windows chmod(0) не запрещает обход; root игнорирует права доступа",
)
def test_unreadable_tracked_file_aborts_preserves_index(
    tmp_path, monkeypatch, fake_model
):
    # PermissionError на stat (не FileNotFoundError) обязан обрывать scan ДО удалений,
    # а не стирать файл из индекса: git-листинг отдаёт путь, но каталог недоступен.
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    sub = root / "sub"
    sub.mkdir(parents=True)
    (sub / "a.md").write_text("# Тема\n" + "текст " * 200, encoding="utf-8")
    cfg = ps.default_config("p", str(root), ["text"])
    ps.update(cfg)
    db = ps.db_for(cfg)
    assert db.execute("select count(*) from files").fetchone()[0] == 1
    db.close()
    sub.chmod(0)  # stat под недоступным каталогом -> PermissionError
    monkeypatch.setattr(ps, "_git_candidates", lambda r: ["sub/a.md"])
    try:
        with pytest.raises(OSError):
            ps.update(cfg)
    finally:
        sub.chmod(0o755)
    db = ps.db_for(cfg)
    assert db.execute("select count(*) from files").fetchone()[0] == 1  # не удалён
    db.close()


def test_partial_update_invalidates_matrix_cache(tmp_path, monkeypatch, fake_model):
    # файл 1 коммитится, файл 2 падает: generation растёт на каждый commit,
    # поэтому кэш матрицы существующего Index видит изменение файла 1 на следующем поиске
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.md").write_text("# Alpha\n" + "текст " * 100, encoding="utf-8")
    (root / "b.md").write_text("# Beta\n" + "текст " * 100, encoding="utf-8")
    cfg = ps.default_config("p", str(root), ["text"])
    ps.update(cfg)
    idx = ps.Index(cfg)
    _, h = idx.search("текст", k=10, kind="text", refresh=False)
    assert h and {x[5] for x in h} <= {"Alpha", "Beta"}

    (root / "a.md").write_text("# NewAlpha\n" + "текст " * 100, encoding="utf-8")
    (root / "b.md").write_text(
        "# NewBeta\n" + "бетауникальный " * 100, encoding="utf-8"
    )

    real_changes = ps.changes

    def ordered(cfg_, db):
        changed, gone, current = real_changes(cfg_, db)
        changed.sort(key=lambda f: f != "a.md")  # a.md раньше b.md
        return changed, gone, current

    monkeypatch.setattr(ps, "changes", ordered)
    real_embed = ps.embed

    def failing(texts, *a, **k):
        if any("бетауникальный" in t for t in texts):
            raise RuntimeError("boom")
        return real_embed(texts)

    monkeypatch.setattr(ps, "embed", failing)
    with pytest.raises(RuntimeError):
        ps.update(cfg)

    _, h2 = idx.search("NewAlpha", k=10, kind="text", refresh=False)
    assert any(x[5] == "NewAlpha" for x in h2)  # файл 1 виден, кэш пересчитан
