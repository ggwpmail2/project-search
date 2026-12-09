import json
from pathlib import Path

import numpy as np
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


class _Resp:
    """Фейковый ответ urlopen для rerank-ответов."""

    def __init__(self, payload):
        self._b = json.dumps(payload).encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _urlopen(payload):
    return lambda req, timeout=None: _Resp(payload)


def test_text_search(project):
    ps.update(project)
    _, hits = ps.Index(project).search("текст", k=3, kind="text")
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


def test_k_zero_returns_no_hits(project):
    ps.update(project)
    _, hits = ps.Index(project).search("текст", k=0, kind="text")
    assert hits == []


def test_hit_shape_and_raw_cosine_score(project):
    ps.update(project)
    _, hits = ps.Index(project).search("текст", k=5, kind="text")
    score, kind, path, l1, l2, head, _body = hits[
        0
    ]  # 7-кортеж: (score,kind,path,l1,l2,head,body)
    assert isinstance(score, float) and -1.0 <= score <= 1.0
    assert kind == "text" and path == "a.md" and head == "Раздел" and l1 <= l2


def test_score_is_known_cosine(tmp_path, monkeypatch):
    # куски нормализованы на записи → score = скалярное произведение = косинус
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ps, "model_id", lambda *a, **k: "fake")
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.md").write_text("# S\n" + "слово " * 50, encoding="utf-8")
    cfg = ps.default_config("p", str(root), ["text"])

    def fake_embed(texts, *a, **k):
        # вектор запроса [0.6,0.8] и вектор куска [1,0] оба единичные → dot = 0.6
        return np.array(
            [[0.6, 0.8] if "| query:" in t else [1.0, 0.0] for t in texts],
            dtype=np.float32,
        )

    monkeypatch.setattr(ps, "embed", fake_embed)
    ps.update(cfg)
    _, hits = ps.Index(cfg).search("слово", k=3, kind="text")
    assert hits and all(abs(h[0] - 0.6) < 1e-6 for h in hits)


def test_explicit_kind_isolates(multi):
    ps.update(multi)
    idx = ps.Index(multi)
    _, code = idx.search("handler", k=10, kind="code")
    assert code and all(h[1] == "code" for h in code)
    _, text = idx.search("текст", k=10, kind="text")
    assert text and all(h[1] == "text" for h in text)


def test_auto_merges_both_indexed_kinds(multi):
    # в multi проиндексированы code и text — auto обязан вернуть оба вида
    ps.update(multi)
    _, hits = ps.Index(multi).search("текст", k=20, kind="auto")
    assert {"code", "text"} <= {h[1] for h in hits}


def test_path_filter(multi):
    ps.update(multi)
    _, hits = ps.Index(multi).search("текст", k=10, path="a.md")
    assert hits and all("a.md" in h[2] for h in hits)


def test_rerank_reorders(multi, monkeypatch):
    ps.update(multi)
    idx = ps.Index(multi)
    _, base = idx.search("текст", k=10, kind="text")
    assert len(base) >= 2 and base[0][2] != base[-1][2]
    # rerank обязан быть включён (иначе вызов пропускается), сервер — мокается ниже
    monkeypatch.setattr(ps, "RERANK_URL", "http://fake/v1/rerank")
    monkeypatch.setattr(
        ps, "rerank", lambda q, docs, *a, **k: list(range(len(docs)))[::-1]
    )
    _, rev = idx.search("текст", k=10, kind="text")
    assert len(rev) == len(base) and rev[0][2] == base[-1][2]


# битые ответы: не хватает relevance_score, индекс не целочисленный, индексы вне диапазона
BAD_RERANK = [
    {"results": [{"index": 0}, {"index": 1}]},
    {
        "results": [
            {"index": "0", "relevance_score": 1.0},
            {"index": "1", "relevance_score": 0.5},
        ]
    },
    {
        "results": [
            {"index": 7, "relevance_score": 1.0},
            {"index": 8, "relevance_score": 0.5},
        ]
    },
]


@pytest.mark.parametrize("payload", BAD_RERANK)
def test_rerank_malformed_returns_none(monkeypatch, payload):
    monkeypatch.setattr(ps, "RERANK_URL", "http://fake/v1/rerank")
    monkeypatch.setattr(ps.urllib.request, "urlopen", _urlopen(payload))
    assert ps.rerank("q", ["d0", "d1", "d2", "d3"]) is None


def test_rerank_valid_permutation(monkeypatch):
    monkeypatch.setattr(ps, "RERANK_URL", "http://fake/v1/rerank")
    monkeypatch.setattr(
        ps.urllib.request,
        "urlopen",
        _urlopen(
            {
                "results": [
                    {"index": 0, "relevance_score": 0.2},
                    {"index": 1, "relevance_score": 0.9},
                ]
            }
        ),
    )
    assert ps.rerank("q", ["d0", "d1"]) == [1, 0]


def test_rerank_rejects_boolean_score(monkeypatch):
    # True/False — подвид int, но не настоящий score: порядок по ним бессмысленен
    monkeypatch.setattr(ps, "RERANK_URL", "http://fake/v1/rerank")
    monkeypatch.setattr(
        ps.urllib.request,
        "urlopen",
        _urlopen(
            {
                "results": [
                    {"index": 0, "relevance_score": True},
                    {"index": 1, "relevance_score": False},
                ]
            }
        ),
    )
    assert ps.rerank("q", ["d0", "d1"]) is None


@pytest.mark.parametrize("score", [float("nan"), float("inf"), float("-inf")])
def test_rerank_rejects_nonfinite_score(monkeypatch, score):
    monkeypatch.setattr(ps, "RERANK_URL", "http://fake/v1/rerank")
    monkeypatch.setattr(
        ps.urllib.request,
        "urlopen",
        _urlopen(
            {
                "results": [
                    {"index": 0, "relevance_score": score},
                    {"index": 1, "relevance_score": 0.5},
                ]
            }
        ),
    )
    assert ps.rerank("q", ["d0", "d1"]) is None


def test_rerank_accepts_huge_int_score(monkeypatch):
    # int всегда конечен; math.isfinite(10**309) бросает OverflowError, поэтому huge int обязан
    # проходить без вызова isfinite (сортировка по -score для int тоже точная, float 1e309 = inf)
    monkeypatch.setattr(ps, "RERANK_URL", "http://fake/v1/rerank")
    monkeypatch.setattr(
        ps.urllib.request,
        "urlopen",
        _urlopen(
            {
                "results": [
                    {"index": 0, "relevance_score": 10**309},
                    {"index": 1, "relevance_score": 0.5},
                ]
            }
        ),
    )
    assert ps.rerank("q", ["d0", "d1"]) == [0, 1]


@pytest.mark.parametrize("payload", BAD_RERANK)
def test_search_falls_back_to_vector_when_rerank_broken(multi, monkeypatch, payload):
    ps.update(multi)
    idx = ps.Index(multi)
    _, base = idx.search(
        "текст", k=10, kind="text"
    )  # rerank выключен → векторный порядок
    monkeypatch.setattr(ps, "RERANK_URL", "http://fake/v1/rerank")
    monkeypatch.setattr(ps.urllib.request, "urlopen", _urlopen(payload))
    _, hits = idx.search("текст", k=10, kind="text")
    assert [(h[2], h[3]) for h in hits] == [(h[2], h[3]) for h in base]


def test_notes_surface_last_index_error(project):
    ps.update(project)
    idx = ps.Index(project)  # свежий индекс, изменений нет -> refresh не трогает error
    idx.error = "Сервер эмбеддингов не отвечает"
    notes, hits = idx.search("текст", k=3, kind="text")
    assert idx.error in notes and hits


def test_path_filter_finds_outside_pool(tmp_path, monkeypatch, fake_model):
    # path-фильтр применяется ДО пула/лимита: файл в path находится вне топ-POOL
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ps, "POOL", 1)
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.md").write_text("# A\n" + "слово " * 100, encoding="utf-8")
    (root / "b.md").write_text("# B\n" + "слово " * 100, encoding="utf-8")
    cfg = ps.default_config("p", str(root), ["text"])

    def fake_embed(texts, *a, **k):
        # a.md ближе к запросу, чем b.md → без path-фильтра b.md выпал бы из POOL=1
        out = []
        for t in texts:
            if "| query:" in t:
                out.append([1.0, 0.0])
            elif "title: A" in t:
                out.append([0.9, 0.1])
            else:
                out.append([0.1, 0.9])
        a = np.array(out, dtype=np.float32)
        return a / np.linalg.norm(a, axis=1, keepdims=True)

    monkeypatch.setattr(ps, "embed", fake_embed)
    ps.update(cfg)
    _, hits = ps.Index(cfg).search("слово", k=10, path="b.md")
    assert hits and all("b.md" in h[2] for h in hits)


def test_same_size_edit_invalidates_matrix_cache(project):
    ps.update(project)
    idx = ps.Index(project)
    _, h1 = idx.search("текст", k=3, kind="text", refresh=False)
    assert h1 and h1[0][5] == "Раздел"
    old = "# Раздел\n" + "текст " * 200
    new = "# Другое\n" + "текст " * 200
    assert len(old) == len(
        new
    )  # та же длина → то же число кусков и rowid могут совпасть
    (Path(project["root"]) / "a.md").write_text(new, encoding="utf-8")
    ps.update(project)  # generation растёт на каждый committed update
    _, h2 = idx.search("текст", k=3, kind="text", refresh=False)
    assert h2 and h2[0][5] == "Другое"  # кэш матрицы пересчитан по generation
