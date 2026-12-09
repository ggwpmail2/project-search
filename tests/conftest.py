import numpy as np
import pytest

import project_search as ps


def _fake_embed(texts, *a, **k):
    v = np.array(
        [[len(t) % 13 + 1, sum(map(ord, t)) % 17 + 1] for t in texts], dtype=np.float32
    )
    return v / np.linalg.norm(v, axis=1, keepdims=True)


@pytest.fixture
def fake_model(monkeypatch):
    monkeypatch.setattr(ps, "embed", _fake_embed)
    monkeypatch.setattr(ps, "model_id", lambda *a, **k: "fake")


@pytest.fixture
def project(tmp_path, monkeypatch, fake_model):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.md").write_text("# Раздел\n" + "текст " * 200, encoding="utf-8")
    return ps.default_config("p", str(root), ["text"])
