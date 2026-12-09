import json
import urllib.error

import pytest

import project_search as ps


def test_defaults_and_secret_not_stored(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PROJECT_SEARCH_EMBED_API_KEY", "s3cret")
    prov = ps.load_providers()
    assert {"local-embed", "local-rerank"} <= set(prov)
    assert prov["local-embed"]["type"] == "embed"
    # схема профиля: только имя переменной ключа, никогда значение
    assert set(prov["local-embed"]) == {
        "id",
        "type",
        "url",
        "model",
        "api_key_env",
        "timeout",
    }
    text = ps.providers_path().read_text(encoding="utf-8")
    assert "s3cret" not in text


def test_provider_secret_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MY_KEY", "abc")
    p = ps.add_provider(
        "cloud",
        "embed",
        "https://api.example/v1/embeddings",
        model="m",
        api_key_env="MY_KEY",
    )
    assert ps.provider_secret(p) == "abc"
    assert "abc" not in ps.providers_path().read_text(encoding="utf-8")


def test_config_requires_missing_key_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    p = ps.add_provider(
        "cloud", "embed", "https://api.example/v1/embeddings", api_key_env="NOPE_KEY"
    )
    try:
        ps.provider_secret(p)
    except RuntimeError as e:
        assert "NOPE_KEY" in str(e)
    else:
        raise AssertionError("должна быть ошибка про пустой ключ")


def test_provider_for_and_index_key(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.add_provider("e2", "embed", "http://127.0.0.1:9999/v1/embeddings", model="mm")
    project["models"] = {"embed": "e2"}
    assert ps.provider_for(project, "embed")["id"] == "e2"
    assert ps.db_path(project) != ps.db_path({**project, "id": "other"})


# --- дефолтный выбор: env-семантика, без записи стора (status остаётся read-only) ---


def test_provider_for_defaults_follow_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    cfg = {"id": "p", "root": "/tmp"}
    ep = ps.provider_for(cfg, "embed")
    assert ep["id"] == "local-embed" and ep["type"] == "embed"
    assert ep["url"] == ps.EMBED_URL
    monkeypatch.setattr(ps, "RERANK_URL", "0")
    assert ps.provider_for(cfg, "rerank") is None  # env «0» = реранкер выключен
    monkeypatch.setattr(ps, "RERANK_URL", "http://127.0.0.1:9/v1/rerank")
    rp = ps.provider_for(cfg, "rerank")
    assert rp["id"] == "local-rerank" and rp["url"] == ps.RERANK_URL
    # дефолтная ветка не создаёт providers.json: status/индекс-чтение — read-only
    assert not ps.providers_path().exists()


def test_provider_for_unknown_id_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.add_provider("e2", "embed", "http://127.0.0.1:9/v1/embeddings")
    cfg = {"id": "p", "root": "/tmp", "models": {"embed": "nope"}}
    with pytest.raises(RuntimeError, match="nope"):
        ps.provider_for(cfg, "embed")  # без молчаливой подмены дефолтом


def test_provider_for_rerank_off_values(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ps, "RERANK_URL", "http://127.0.0.1:9/v1/rerank")
    cfg = {"id": "p", "root": "/tmp"}
    for off in ("", "0"):
        # явное выключение в проекте сильнее включённого env
        assert ps.provider_for({**cfg, "models": {"rerank": off}}, "rerank") is None
    ps.add_provider("rr", "rerank", "http://127.0.0.1:9/v1/rerank")
    assert ps.provider_for({**cfg, "models": {"rerank": "rr"}}, "rerank")["id"] == "rr"


def test_provider_for_rejects_wrong_type(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.add_provider("e2", "embed", "http://127.0.0.1:9/v1/embeddings")
    cfg = {"id": "p", "root": "/tmp", "models": {"rerank": "e2"}}
    with pytest.raises(RuntimeError, match="e2"):
        ps.provider_for(cfg, "rerank")


# --- add/remove/save ---


def test_add_provider_validates_and_sets_timeouts(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    with pytest.raises(SystemExit):
        ps.add_provider("x", "bogus", "http://127.0.0.1:9/v")
    with pytest.raises(SystemExit):
        ps.add_provider("x", "embed", "")
    e = ps.add_provider("e", "embed", "http://127.0.0.1:9/v1/embeddings")
    r = ps.add_provider("r", "rerank", "http://127.0.0.1:9/v1/rerank")
    assert e["timeout"] == 120 and r["timeout"] == 10
    assert ps.load_providers()["e"] == e
    assert (
        ps.add_provider("fast", "embed", "http://127.0.0.1:9/v1/embeddings", timeout=3)[
            "timeout"
        ]
        == 3
    )


def test_remove_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.add_provider("cloud", "embed", "http://127.0.0.1:9/v1/embeddings")
    ps.remove_provider("cloud")
    assert "cloud" not in ps.load_providers()
    with pytest.raises(SystemExit):
        ps.remove_provider("cloud")  # повторное удаление — явная ошибка


def test_save_providers_roundtrip_and_seed_not_overwritten(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    prov = ps.load_providers()
    prov["local-embed"]["url"] = "http://changed/v1/embeddings"
    ps.save_providers(prov)
    assert ps.load_providers()["local-embed"]["url"] == "http://changed/v1/embeddings"
    assert json.loads(ps.providers_path().read_text(encoding="utf-8")) == prov


# --- транспорт через профиль ---


class _Resp:
    def __init__(self, payload):
        self._b = json.dumps(payload).encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_embed_uses_profile_url_model_and_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MY_KEY", "abc")
    seen = {}

    def urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["auth"] = req.get_header("Authorization")
        seen["timeout"] = timeout
        seen["body"] = json.loads(req.data)
        n = len(seen["body"]["input"])
        return _Resp(
            {"data": [{"index": i, "embedding": [1.0, 0.0]} for i in range(n)]}
        )

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    p = ps.add_provider(
        "cloud",
        "embed",
        "https://api.example/v1/embeddings",
        model="m",
        api_key_env="MY_KEY",
        timeout=7,
    )
    out = ps.embed(["x", "y"], p)
    assert out.shape == (2, 2)
    assert seen["url"] == "https://api.example/v1/embeddings"
    assert seen["auth"] == "Bearer abc"
    assert seen["timeout"] == 7 and seen["body"]["model"] == "m"
    # без api_key_env — заголовка Authorization нет
    plain = ps.add_provider("plain", "embed", "https://api.example/v1/embeddings")
    ps.embed(["x"], plain)
    assert seen["auth"] is None


def test_embed_missing_key_env_names_var(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    p = ps.add_provider(
        "cloud", "embed", "https://api.example/v1/embeddings", api_key_env="GONE_KEY"
    )
    with pytest.raises(RuntimeError, match="GONE_KEY"):
        ps.embed(["x"], p)


def test_model_id_prefers_profile_model(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    # мёртвый url: без явной model был бы сетевой запрос /models
    p = ps.add_provider("e2", "embed", "http://127.0.0.1:1/v1/embeddings", model="mm")
    assert ps.model_id(p) == "mm"


def test_rerank_profile_order_url_and_silent_fail(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    seen = {}

    def urlopen(req, timeout=None):
        if "127.0.0.1:1" in req.full_url:
            raise urllib.error.URLError("refused")
        seen["url"] = req.full_url
        seen["timeout"] = timeout
        return _Resp(
            {
                "results": [
                    {"index": 0, "relevance_score": 0.2},
                    {"index": 1, "relevance_score": 0.9},
                ]
            }
        )

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    p = ps.add_provider("rr", "rerank", "https://api.example/v1/rerank", timeout=4)
    assert ps.rerank("q", ["d0", "d1"], p) == [1, 0]
    assert seen["url"] == "https://api.example/v1/rerank"
    assert seen["timeout"] == 4  # таймаут берётся из профиля, а не захардкожен
    # недоступный провайдер — молча None, без исключения
    bad = ps.add_provider("bad", "rerank", "http://127.0.0.1:1/v1/rerank")
    assert ps.rerank("q", ["d0", "d1"], bad) is None


def test_db_path_depends_on_embed_profile(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    base = ps.db_path(project)
    ps.add_provider("e2", "embed", "http://127.0.0.1:9/v1/embeddings", model="mm")
    assert ps.db_path({**project, "models": {"embed": "e2"}}) != base


def test_stats_exposes_profile_ids(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ps, "RERANK_URL", "0")
    s = ps.stats(project)
    assert s["models"] == {"embed": "local-embed", "rerank": None}
    ps.add_provider("e2", "embed", "http://127.0.0.1:9/v1/embeddings", model="mm")
    s = ps.stats({**project, "models": {"embed": "e2"}})
    assert s["models"] == {"embed": "e2", "rerank": None}


def test_status_shows_profile_ids_without_secrets(
    tmp_path, monkeypatch, capsys, fake_model
):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ps, "RERANK_URL", "0")
    monkeypatch.setenv("MY_KEY", "topsecret")
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.md").write_text("# Т\n" + "текст " * 100, encoding="utf-8")
    cfg = ps.default_config("p", str(root), ["text"])
    ps.update(cfg)
    ps.status(cfg)
    out = capsys.readouterr().out
    assert "local-embed" in out  # id дефолтного профиля виден
    assert "реранкер" in out and "отключён" in out
    # профиль с env-ключом: id виден, значение ключа — нет
    ps.add_provider(
        "cloud",
        "embed",
        "https://api.example/v1/embeddings",
        api_key_env="MY_KEY",
    )
    cfg["models"] = {"embed": "cloud"}
    ps.status(cfg)
    out = capsys.readouterr().out
    assert "cloud" in out and "topsecret" not in out
