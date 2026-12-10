from pathlib import Path

import pytest

import project_search as ps


def test_records_page_filters_and_pagination(project):
    (Path(project["root"]) / "a.md").write_text(
        "# Первый\n" + "текст " * 200 + "\n# Второй\nтекст\n# Третий\nтекст\n",
        encoding="utf-8",
    )
    ps.update(project)
    page = ps.records_page(project, limit=2, offset=0)
    assert page["limit"] == 2 and page["offset"] == 0
    assert page["total"] >= 3 and len(page["records"]) == 2
    assert page["records"][0]["path"] == "a.md"
    assert set(page["records"][0]) == {"path", "kind", "l1", "l2", "head", "snippet"}
    second = ps.records_page(project, limit=2, offset=2)
    assert second["records"] != page["records"]

    only_text = ps.records_page(project, kind="text")
    assert only_text["total"] >= 3
    assert {r["kind"] for r in only_text["records"]} == {"text"}
    assert ps.records_page(project, kind="code")["total"] == 0

    assert (
        ps.records_page(project, path="a.md")["total"]
        == ps.records_page(project)["total"]
    )
    assert ps.records_page(project, path="нет-такого")["total"] == 0
    assert ps.records_page(project, q="нет-такого")["total"] == 0
    assert len(ps.records_page(project, q="текст")["records"][0]["snippet"]) <= 400


def test_records_page_limits_and_errors(project):
    ps.update(project)
    assert ps.records_page(project, limit=999)["limit"] == 200
    assert ps.records_page(project, limit=0)["limit"] == 1
    assert ps.records_page(project, offset=-5)["offset"] == 0
    far_page = ps.records_page(project, offset=10**30)
    assert far_page["offset"] == 10**30 and far_page["records"] == []
    with pytest.raises(ValueError):
        ps.records_page(project, kind="bad")


def test_records_page_without_index(project):
    assert ps.records_page(project) is None
    assert not ps.cache_dir().exists()
