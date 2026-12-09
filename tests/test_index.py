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
