import pytest

import project_search as ps


@pytest.fixture(autouse=True)
def no_rerank(monkeypatch):
    # rerank() must not touch a real server in tests
    monkeypatch.setattr(ps, "RERANK_URL", "0")


@pytest.fixture
def multi(tmp_path, monkeypatch, fake_model):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.md").write_text("# Alpha\n" + "текст слово " * 120, encoding="utf-8")
    (root / "b.md").write_text("# Beta\n" + "текст другое " * 120, encoding="utf-8")
    (root / "c.py").write_text("def handler():\n    return 42\n", encoding="utf-8")
    return ps.default_config("p", str(root), ["code", "text"])


def test_text_search(project):
    ps.update(project)
    notes, hits = ps.Index(project).search("текст", k=3, kind="text")
    assert hits and hits[0][1] == "text" and hits[0][2] == "a.md"


def test_kind_limits(project):
    ps.update(project)
    _, hits = ps.Index(project).search("текст", k=3, kind="code")
    assert hits == []


def test_per_section_cap(project):
    ps.update(project)
    _, hits = ps.Index(project).search("текст", k=50)
    assert sum(1 for h in hits if h[2] == "a.md" and h[5] == "Раздел") <= ps.PER_SECTION


def test_fmt_has_kind_and_lines():
    out = ps.fmt(["note"], [(0.5, "text", "a.md", 1, 3, "Раздел", "body")])
    assert "a.md:1-3" in out and "[text]" in out and "Раздел" in out and "note" in out


def test_hit_shape_and_raw_cosine_score(project):
    ps.update(project)
    _, hits = ps.Index(project).search("текст", k=5, kind="text")
    score, kind, path, l1, l2, head, body = hits[0]
    assert isinstance(score, float) and -1.0 <= score <= 1.0
    assert kind == "text" and path == "a.md" and head == "Раздел" and l1 <= l2


def test_explicit_kind_isolates(multi):
    ps.update(multi)
    idx = ps.Index(multi)
    _, code = idx.search("handler", k=10, kind="code")
    assert code and all(h[1] == "code" for h in code)
    _, text = idx.search("текст", k=10, kind="text")
    assert text and all(h[1] == "text" for h in text)


def test_auto_merges_present_kinds(multi):
    ps.update(multi)
    _, hits = ps.Index(multi).search("текст", k=20, kind="auto")
    assert any(h[1] == "text" for h in hits) and {h[1] for h in hits} <= {
        "code",
        "text",
    }


def test_path_filter(multi):
    ps.update(multi)
    _, hits = ps.Index(multi).search("текст", k=10, path="a.md")
    assert hits and all("a.md" in h[2] for h in hits)


def test_rerank_reorders(multi, monkeypatch):
    ps.update(multi)
    idx = ps.Index(multi)
    _, base = idx.search("текст", k=10, kind="text")
    assert len(base) >= 2 and base[0][2] != base[-1][2]
    monkeypatch.setattr(ps, "rerank", lambda q, docs: list(range(len(docs)))[::-1])
    _, rev = idx.search("текст", k=10, kind="text")
    assert len(rev) == len(base) and rev[0][2] == base[-1][2]


def test_notes_surface_last_index_error(project):
    ps.update(project)
    idx = ps.Index(project)  # свежий индекс, изменений нет -> refresh не трогает error
    idx.error = "Сервер эмбеддингов не отвечает"
    notes, hits = idx.search("текст", k=3, kind="text")
    assert idx.error in notes and hits
