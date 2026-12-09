from pathlib import Path

import project_search as ps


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
