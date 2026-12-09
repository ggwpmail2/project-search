import hashlib
import json
import os
import sqlite3
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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

    monkeypatch.setattr(ps, "_provider_open", urlopen)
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
        seen["model"] = json.loads(req.data).get("model")
        return _Resp(
            {
                "results": [
                    {"index": 0, "relevance_score": 0.2},
                    {"index": 1, "relevance_score": 0.9},
                ]
            }
        )

    monkeypatch.setattr(ps, "_provider_open", urlopen)
    p = ps.add_provider(
        "rr", "rerank", "https://api.example/v1/rerank", "ranker", timeout=4
    )
    assert ps.rerank("q", ["d0", "d1"], p) == [1, 0]
    assert seen["url"] == "https://api.example/v1/rerank"
    assert seen["timeout"] == 4  # таймаут берётся из профиля, а не захардкожен
    assert seen["model"] == "ranker"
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
    monkeypatch.setenv("PROJECT_SEARCH_RERANK_URL", "0")  # сид: выкл и в сторе
    monkeypatch.setattr(ps, "RERANK_URL", "0")
    s = ps.stats(project)
    assert s["models"] == {"embed": "local-embed", "rerank": None}
    ps.add_provider("e2", "embed", "http://127.0.0.1:9/v1/embeddings", model="mm")
    s = ps.stats({**project, "models": {"embed": "e2"}})
    assert s["models"] == {"embed": "e2", "rerank": None}


def test_status_and_errors_do_not_leak_token(tmp_path, monkeypatch, capsys):
    import io

    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PROJECT_SEARCH_RERANK_URL", "0")  # сид: реранкер выкл и в сторе
    monkeypatch.setattr(ps, "RERANK_URL", "0")
    monkeypatch.setenv("MY_KEY", "topsecret")

    def urlopen(req, timeout=None):
        if "api.example" in req.full_url and req.data:  # POST — сервер эхо-нет токен
            raise urllib.error.HTTPError(
                req.full_url,
                401,
                "denied",
                {},
                io.BytesIO(b'{"error": "bad key topsecret"}'),
            )
        if req.data:  # локальные эмбеды — успех
            n = len(json.loads(req.data)["input"])
            return _Resp(
                {"data": [{"index": i, "embedding": [1.0, 0.0]} for i in range(n)]}
            )
        return _Resp({"data": [{"id": "fake"}]})  # GET /models

    monkeypatch.setattr(ps, "_provider_open", urlopen)
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.md").write_text("# Т\n" + "текст " * 100, encoding="utf-8")
    cfg = ps.default_config("p", str(root), ["text"])
    ps.update(cfg)
    ps.status(cfg)
    out = capsys.readouterr().out
    assert "local-embed" in out and "отключён" in out
    # HTTP-ошибка с токеном в теле: исключение называет method/url/status, не значение
    ps.add_provider(
        "cloud", "embed", "https://api.example/v1/embeddings", api_key_env="MY_KEY"
    )
    cfg["models"] = {"embed": "cloud"}
    with pytest.raises(RuntimeError) as e:
        ps.embed(["x"], ps.provider_for(cfg, "embed"))
    assert "topsecret" not in str(e.value)
    assert "401" in str(e.value)  # только HTTP-статус: ни URL (креды), ни тела
    assert "api.example" not in str(e.value)
    # то же в статусе: ошибка пинга — строка, токен не печатается
    ps.status(cfg)
    out = capsys.readouterr().out
    assert "cloud" in out and "401" in out and "topsecret" not in out


def test_search_no_http_when_rerank_opted_out(tmp_path, monkeypatch, fake_model):
    # выключенный реранкер: query/docs не должны уезжать никуда — ноль HTTP-запросов
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.md").write_text("# Раздел\n" + "текст " * 200, encoding="utf-8")
    cfg = ps.default_config("p", str(root), ["text"])
    ps.update(cfg)  # fake embed/model_id: HTTP не нужен вообще
    calls = []

    def urlopen(req, timeout=None):
        calls.append(req.full_url)
        return _Resp({"results": [{"index": 0, "relevance_score": 1.0}]})

    monkeypatch.setattr(ps, "_provider_open", urlopen)
    for off in ("", "0"):
        cfg["models"] = {"rerank": off}
        _, hits = ps.Index(cfg).search("текст", kind="text")
        assert hits, "поиск должен работать и без реранкера"
    assert calls == []  # вызов rerank пропущен целиком, а не ушёл в env-эндпоинт
    # контроль: без opt-out мок обязан поймать вызов — иначе assert выше пустой
    cfg.pop("models", None)
    monkeypatch.setattr(ps, "RERANK_URL", "http://fake/v1/rerank")
    _, hits = ps.Index(cfg).search("текст", kind="text")
    assert hits and calls, "без opt-out реранкер должен вызываться"


def test_implicit_selection_uses_stored_default(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    cfg = {"id": "p", "root": "/tmp"}
    # стора нет — fallback на env-глобали, файл не создаётся
    assert ps.provider_for(cfg, "embed")["url"] == ps.EMBED_URL
    assert not ps.providers_path().exists()
    prov = ps.load_providers()  # сид
    prov["local-embed"]["url"] = "http://stored/v1/embeddings"
    prov["local-rerank"]["url"] = "0"
    ps.save_providers(prov)
    # правка local-* действует на неявный выбор без назначения проекту
    assert ps.provider_for(cfg, "embed")["url"] == "http://stored/v1/embeddings"
    assert ps.provider_for(cfg, "rerank") is None  # url «0» в сторе = выключен
    # битый стор — fallback на env, а не ошибка
    ps.providers_path().write_text("{oops", encoding="utf-8")
    assert ps.provider_for(cfg, "embed")["url"] == ps.EMBED_URL


def test_model_lookup_uses_profile_credentials_on_each_operation(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    seen = []

    def urlopen(req, timeout=None):
        seen.append(req.get_header("Authorization"))
        return _Resp({"data": [{"id": f"m{len(seen)}"}]})

    monkeypatch.setattr(ps, "_provider_open", urlopen)
    monkeypatch.setenv("K1", "v1")
    monkeypatch.setenv("K2", "v2")
    url = "https://api.example/v1/embeddings"
    a = ps.add_provider("a", "embed", url, api_key_env="K1")
    b = ps.add_provider("b", "embed", url, api_key_env="K2")
    assert ps.model_id(a) == "m1"
    assert ps.model_id(b) == "m2"
    assert ps.model_id(b) == "m3"
    assert seen == ["Bearer v1", "Bearer v2", "Bearer v2"]


def test_db_path_accepts_resolved_profile(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.add_provider("e2", "embed", "http://127.0.0.1:9/v1/embeddings", model="mm")
    ep = ps.provider_for({**project, "models": {"embed": "e2"}}, "embed")
    # переданный профиль — источник ключа: то же, что и разрешение по cfg
    assert ps.db_path(project, ep) == ps.db_path({**project, "models": {"embed": "e2"}})
    assert ps.db_path(project, ep) != ps.db_path(project)


@pytest.mark.parametrize(
    "bad",
    [
        '{"local-embed": null, "local-rerank": null}',  # null вместо объекта
        '{"local-embed": 42}',
        '{"local-embed": {"type": "embed"}}',  # нет id/url
        '{"local-embed": {"id": 1, "type": "embed", "url": "u"}}',  # id не строка
        # валидный id/type/url, но битый тип другого поля:
        '{"local-embed": {"id": "x", "type": "embed", "url": "u", "model": "",'
        ' "api_key_env": ["KEY"], "timeout": 120}}',  # api_key_env — список
        '{"local-embed": {"id": "x", "type": "embed", "url": "u", "model": 123,'
        ' "api_key_env": "", "timeout": 120}}',  # model — число
        '{"local-embed": {"id": "x", "type": "embed", "url": 42, "model": "",'
        ' "api_key_env": "", "timeout": 120}}',  # url — число
        '{"local-embed": {"id": "x", "type": "embed", "url": "u", "model": "",'
        ' "api_key_env": "", "timeout": true}}',  # timeout — bool, а не число
    ],
)
def test_malformed_stored_default_falls_back_to_env(tmp_path, monkeypatch, bad):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ps, "RERANK_URL", "http://127.0.0.1:9/v1/rerank")  # env включён
    cfg = {"id": "p", "root": "/tmp"}
    ps.load_providers()  # файл существует (сид), затем портим содержимое
    ps.providers_path().write_text(bad, encoding="utf-8")
    # валидный JSON с битым значением: fallback на env, без краша и без записи в файл
    assert ps.provider_for(cfg, "embed")["url"] == ps.EMBED_URL
    assert ps.provider_for(cfg, "rerank")["url"] == ps.RERANK_URL
    assert ps.providers_path().read_text(encoding="utf-8") == bad  # не перезаписан


def test_explicit_malformed_profile_raises_naming_field(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    prov = ps.load_providers()
    prov["bad"] = {
        "id": "bad",
        "type": "embed",
        "url": "https://api.example/v1/embeddings",
        "model": "",
        "api_key_env": ["KEY"],  # список вместо строки
        "timeout": 120,
    }
    ps.save_providers(prov)
    cfg = {"id": "p", "root": "/tmp", "models": {"embed": "bad"}}
    # явная ссылка на битый профиль — RuntimeError с именем поля, не тихий fallback
    with pytest.raises(RuntimeError, match="api_key_env"):
        ps.provider_for(cfg, "embed")


def test_add_provider_rejects_wrong_field_types(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    with pytest.raises(SystemExit, match="timeout"):
        ps.add_provider("t", "embed", "http://127.0.0.1:9/v", timeout=True)
    with pytest.raises(SystemExit, match="model"):
        ps.add_provider("m", "embed", "http://127.0.0.1:9/v", model=123)
    prov = ps.load_providers()
    assert "t" not in prov and "m" not in prov  # битый профиль не сохранён


def test_concurrent_model_lookups_stay_consistent(tmp_path, monkeypatch):
    # Два потока, один endpoint, разные ключи: барьер держит оба запроса в полёте.
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    barrier = threading.Barrier(2, timeout=10)

    def urlopen(req, timeout=None):
        auth = req.get_header("Authorization")
        barrier.wait()
        return _Resp({"data": [{"id": "for-" + auth.split()[-1]}]})

    monkeypatch.setattr(ps, "_provider_open", urlopen)
    monkeypatch.setenv("K1", "v1")
    monkeypatch.setenv("K2", "v2")
    url = "https://api.example/v1/embeddings"
    a = ps.add_provider("a", "embed", url, api_key_env="K1")
    b = ps.add_provider("b", "embed", url, api_key_env="K2")
    results = {}
    lock = threading.Lock()

    def run(p):
        mid = ps.model_id(p)
        with lock:
            results[p["id"]] = mid

    threads = [threading.Thread(target=run, args=(p,)) for p in (a, b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(15)
        assert not t.is_alive()  # зависший поток = барьер не собрался
    assert results == {"a": "for-v1", "b": "for-v2"}


# --- назначение профилей и переиндексация со сменой ---


def test_switch_after_success(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)
    ps.add_provider("e2", "embed", ps.EMBED_URL, model="fake")
    old_db = ps.db_path(project)
    prog = {}
    out = ps.reindex_project("p", "e2", progress=prog)
    assert out["models"]["embed"] == "e2"
    assert ps.db_path(out) != old_db
    assert old_db.exists()  # старый индекс не удаляется
    pointed = Path(out["db"])  # переключение — смена указателя, без rename
    assert pointed.is_absolute() and pointed.exists() and pointed != old_db
    assert ps.load_registry()["p"]["db"] == str(pointed)
    assert ps.load_registry()["p"]["models"]["embed"] == "e2"
    assert prog["changed"] == 1 and prog["chunks"] >= 1  # итоги для CLI-сводки


def test_failed_reindex_keeps_profile(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.add_provider("bad", "embed", "http://127.0.0.1:1/v1/embeddings")
    ps.set_project_models("p", embed="local-embed")
    old_cfg = ps.load_registry()["p"]
    ps.update(old_cfg)  # старый индекс собран
    old_db = ps.db_path(old_cfg)

    def _down(*a, **k):  # фейк-эмбед из фикстуры подменён: сборка падает по-настоящему
        raise ps.EmbedDown(ps.EMBED_DOWN)

    monkeypatch.setattr(ps, "embed", _down)
    dbs_before = sorted(p.name for p in (tmp_path / "home").glob("*.db"))
    with pytest.raises(ps.EmbedDown):
        ps.reindex_project("p", "bad")
    reg = ps.load_registry()["p"]
    assert reg["models"]["embed"] == "local-embed" and "db" not in reg
    assert old_db.exists()  # старый индекс не тронут
    # построенный (неудачный) файл убран целиком: новых БД не появилось
    assert sorted(p.name for p in (tmp_path / "home").glob("*.db")) == dbs_before


def test_rerank_switch_no_reindex(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)
    before = ps.stats(project)

    def _no_update(*a, **k):  # спай: смена реранкера обязана мгновенно вызвать update
        raise AssertionError("смена реранкера не должна переиндексировать")

    monkeypatch.setattr(ps, "update", _no_update)
    ps.set_project_models("p", rerank="")
    after = ps.stats(ps.load_registry()["p"])
    assert after["files"] == before["files"] and after["chunks"] == before["chunks"]


def test_set_project_models_validates_and_saves(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.add_provider("e2", "embed", "http://127.0.0.1:9/v1/embeddings", model="m")
    with pytest.raises(RuntimeError, match="nope"):
        ps.set_project_models("p", embed="nope")  # неизвестный id
    with pytest.raises(RuntimeError, match="e2"):
        ps.set_project_models("p", rerank="e2")  # embed-профиль не бывает реранкером
    assert "models" not in ps.load_registry()["p"]  # невалидное назначение не сохранено
    out = ps.set_project_models("p", embed="e2", rerank="")
    assert out["models"] == {"embed": "e2", "rerank": ""}
    assert ps.load_registry()["p"]["models"] == {"embed": "e2", "rerank": ""}
    assert ps.provider_for(out, "rerank") is None  # "" — реранкер выключен
    with pytest.raises(RuntimeError):
        ps.set_project_models("nope", embed="e2")  # неизвестный проект


def test_reindex_unknown_profile_keeps_registry(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    with pytest.raises(RuntimeError, match="nope"):
        ps.reindex_project("p", "nope")
    assert "models" not in ps.load_registry()["p"]


# --- ревью Task 2: активный профиль, параллельность, идентичность, креды ---


def test_reindex_into_active_profile(tmp_path, monkeypatch, project):
    # явный reindex в активный профиль: свежий БД, указатель на неё, старый цел
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)
    old_db = ps.db_path(project)
    Path(project["root"], "b.md").write_text("новый файл текста", encoding="utf-8")
    out = ps.reindex_project("p", "local-embed")
    assert out["models"]["embed"] == "local-embed"
    pointed = Path(out["db"])
    assert pointed.is_absolute() and pointed.exists() and pointed != old_db
    assert old_db.exists()  # старый никогда не удаляется
    assert ps.load_registry()["p"]["db"] == str(pointed)
    assert ps.stats(ps.load_registry()["p"])["files"]["indexed"] == 2


def test_failed_reindex_active_db_byte_identical(tmp_path, monkeypatch, project):
    # сбой сборки в активный профиль: активный байт-в-байт, новых БД нет, реестр цел
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)
    active = ps.db_path(project)
    before = active.read_bytes()
    home = tmp_path / "home"
    dbs_before = sorted(p.name for p in home.glob("*.db"))

    def _down(*a, **k):
        raise ps.EmbedDown(ps.EMBED_DOWN)

    monkeypatch.setattr(ps, "embed", _down)
    with pytest.raises(ps.EmbedDown):
        ps.reindex_project("p", "local-embed")
    assert active.read_bytes() == before  # активный индекс не тронут
    assert sorted(p.name for p in home.glob("*.db")) == dbs_before  # новых БД нет
    reg = ps.load_registry()["p"]
    assert "models" not in reg and "db" not in reg  # реестр не тронут


def test_reindex_works_while_active_provider_unavailable(
    tmp_path, monkeypatch, project
):
    # раньше ключ активного индекса считался через model_id(active): мёртвый
    # активный провайдер ронял reindex в ДРУГОЙ, вполне рабочий профиль
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)
    ps.add_provider("dead", "embed", "http://127.0.0.1:1/v1/embeddings")
    ps.set_project_models(
        "p", embed="dead"
    )  # активный: без явной модели (пока отвечает)
    ps.add_provider("e2", "embed", ps.EMBED_URL, model="fake")

    def model_id_down(profile=None):
        if profile and profile.get("model"):
            return profile["model"]
        raise ps.EmbedDown(ps._embed_down(profile))  # без фейка: active недоступен

    monkeypatch.setattr(ps, "model_id", model_id_down)
    out = ps.reindex_project("p", "e2")  # не должен спотыкаться об активный
    assert out["models"]["embed"] == "e2"
    assert Path(out["db"]).exists()  # указатель ведёт на построенный файл


def test_reindex_without_embed_refreshes_active(tmp_path, monkeypatch, project):
    # embed опущен → пересборка активного профиля (как index), без переключения
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)
    Path(project["root"], "b.md").write_text("новый файл текста", encoding="utf-8")
    prog = {}
    out = ps.reindex_project("p", progress=prog)
    assert prog["changed"] == 1 and prog["chunks"] >= 1  # пересборка прошла
    assert "models" not in ps.load_registry()["p"]  # ничего не переключали
    assert out["id"] == "p"
    assert ps.stats(ps.load_registry()["p"])["files"]["indexed"] == 2


@pytest.mark.parametrize("field,value", [("model", "other"), ("type", "rerank")])
def test_reindex_aborts_if_profile_changed_during_build(
    tmp_path, monkeypatch, project, field, value
):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.add_provider("e2", "embed", ps.EMBED_URL, model="fake")
    real_update = ps.update

    def update_then_edit(cfg, progress=None, log=lambda *a: None, profile=None):
        out = real_update(cfg, progress, log, profile=profile)
        prov = ps.load_providers()  # конкурентная правка профиля во время сборки
        prov["e2"][field] = value
        ps.save_providers(prov)
        return out

    monkeypatch.setattr(ps, "update", update_then_edit)
    with pytest.raises(RuntimeError, match="изменил"):
        ps.reindex_project("p", "e2")
    assert "models" not in ps.load_registry()["p"]  # не переключили на другой профиль


def test_reindex_aborts_if_root_changed_during_build(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.add_provider("e2", "embed", ps.EMBED_URL, model="fake")
    real_update = ps.update

    def update_then_edit(cfg, progress=None, log=lambda *a: None, profile=None):
        out = real_update(cfg, progress, log, profile=profile)
        reg = ps.load_registry()  # проект переехал во время сборки
        reg["p"]["root"] = str(tmp_path / "moved")
        ps.save_registry(reg)
        return out

    monkeypatch.setattr(ps, "update", update_then_edit)
    with pytest.raises(RuntimeError, match="корень"):
        ps.reindex_project("p", "e2")
    reg = ps.load_registry()
    assert reg["p"]["root"] == str(tmp_path / "moved")
    assert "models" not in reg["p"]  # индекс для старого корня не публикуем


def test_concurrent_assignment_not_lost(tmp_path, monkeypatch, project):
    # правка rerank приходит между чтением и записью назначения embed:
    # merge по свежей записи (под локом) обязан её сохранить
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.add_provider("e2", "embed", "http://127.0.0.1:9/v1/embeddings", model="m")
    ps.add_provider("rr", "rerank", "http://127.0.0.1:9/v1/rerank")
    real_provider_for = ps.provider_for
    fired = []

    def racing_provider_for(cfg, kind):
        if kind == "embed" and not fired:
            fired.append(1)
            reg = ps.load_registry()  # другой писатель успел между чтением и записью
            reg["p"]["models"] = {**(reg["p"].get("models") or {}), "rerank": "rr"}
            ps.save_registry(reg)
        return real_provider_for(cfg, kind)

    monkeypatch.setattr(ps, "provider_for", racing_provider_for)
    out = ps.set_project_models("p", embed="e2")
    assert fired, "гонка не смоделирована — тест ничего не проверяет"
    assert out["models"] == {"embed": "e2", "rerank": "rr"}
    assert ps.load_registry()["p"]["models"] == {"embed": "e2", "rerank": "rr"}


def test_add_provider_rejects_url_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    with pytest.raises(SystemExit, match="api_key_env"):
        ps.add_provider("c", "embed", "https://user:pass@example.com/v1/embeddings")
    assert "c" not in ps.load_providers()  # битый профиль не сохранён
    # ошибка не эхо-нет самих кредов (ни напрямую, ни через CLI-границу)
    with pytest.raises(SystemExit) as e:
        ps.main(
            [
                "providers",
                "add",
                "c",
                "--type",
                "embed",
                "--url",
                "https://user:pass@example.com/v1/embeddings",
            ]
        )
    assert "user:pass" not in str(e.value)


def test_redact_url_at_in_password_and_malformed():
    # пароль с сырым @: userinfo — всё до ПОСЛЕДНЕГО @
    assert ps._redact_url("https://user:pa@ss@host/v1/x") == "https://host/v1/x"
    assert ps._redact_url("https://user:pass@127.0.0.1:9/v1") == (
        "https://127.0.0.1:9/v1"
    )
    assert ps._redact_url("http://127.0.0.1:9/v1") == "http://127.0.0.1:9/v1"
    assert ps._redact_url("0") == "0"
    # некорректный URL: не показываем сырым (в нём могут быть неотделённые креды)
    assert ps._redact_url("http://[bad/v1") == "<некорректный url>"
    # битая схема: authority нет, creds уехали в path — тоже не сырым
    assert ps._redact_url("https:/user:pass@host/v1") == "<некорректный url>"


def test_add_provider_rejects_at_password_and_malformed(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    with pytest.raises(SystemExit, match="api_key_env"):
        ps.add_provider("a1", "embed", "https://user:pa@ss@host/v1/embeddings")
    with pytest.raises(SystemExit, match="api_key_env"):  # битые скобки — тоже отказ
        ps.add_provider("a2", "embed", "http://[bad/v1/embeddings")
    assert "a1" not in ps.load_providers() and "a2" not in ps.load_providers()
    # через CLI: отказ без эхо самого url (в нём креды, которые парсер не разобрал)
    with pytest.raises(SystemExit) as e:
        ps.main(
            [
                "providers",
                "add",
                "a3",
                "--type",
                "embed",
                "--url",
                "https://user:pa@ss@host/v1/x",
            ]
        )
    assert "pa@" not in str(e.value) and "ss@" not in str(e.value)


def test_empty_embed_publishes_resolved_id(tmp_path, monkeypatch, project):
    # '' резолвится в дефолтный профиль — в реестр попадает его id, не пустая строка
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    out = ps.set_project_models("p", embed="")
    assert out["models"]["embed"] == "local-embed"
    ps.reindex_project("p", "")
    reg = ps.load_registry()["p"]
    assert reg["models"]["embed"] == "local-embed"
    assert Path(reg["db"]).exists()  # указатель на построенный файл


# --- ревью Task 2 (4): указатель вместо rename, свежий файл на сборку ---


def test_fresh_db_paths_unique(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ep = ps.provider_for(project, "embed")
    a, b = ps._fresh_db_path(project, ep), ps._fresh_db_path(project, ep)
    assert a != b and a.parent == ps.cache_dir() and a.suffix == ".db"
    assert a.name.startswith(ps._index_key(project, ep) + ".")  # база — ключ пары


@pytest.mark.skipif(os.name == "nt", reason="flock работает по-другому на Windows")
def test_publication_holds_final_index_lock(tmp_path, monkeypatch, project):
    # запись указателя в реестр обязана идти под тем же per-index lock, что и
    # update: параллельный index не может писать в активный индекс во время
    # переключения
    import fcntl

    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)
    ps.add_provider("e2", "embed", ps.EMBED_URL, model="fake")
    final = ps.db_path({**project, "models": {"embed": "e2"}})
    lock_path = ps.cache_dir() / (final.name + ".lock")
    held = []
    real_save = ps.save_registry

    def spy_save(reg):
        # другой fd того же процесса не берёт flock (описания независимы):
        # EWOULDBLOCK = публикация под финальным lock
        with open(lock_path, "a", encoding="utf-8") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                held.append(True)
            else:
                fcntl.flock(f, fcntl.LOCK_UN)
                held.append(False)
        return real_save(reg)

    monkeypatch.setattr(ps, "save_registry", spy_save)
    ps.reindex_project("p", "e2")
    assert held == [True]  # save_registry вызван ровно под занятым финальным lock


def test_registry_save_failure_keeps_old_index(tmp_path, monkeypatch, project):
    # сбой записи реестра: построенный файл убран, активный байт-в-байт,
    # мусора нет, реестр не переключён (механизма .old больше нет вовсе)
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)
    active = ps.db_path(project)
    before = active.read_bytes()
    home = tmp_path / "home"
    dbs_before = sorted(p.name for p in home.glob("*.db"))

    def boom(reg):
        raise OSError("disk full")

    monkeypatch.setattr(ps, "save_registry", boom)
    with pytest.raises(RuntimeError, match="удалась"):
        ps.reindex_project("p", "local-embed")
    assert active.read_bytes() == before  # активный не тронут
    assert sorted(p.name for p in home.glob("*.db")) == dbs_before  # сборка убрана
    assert not list(home.glob("*.old"))  # .old не используется вовсе
    reg = ps.load_registry()["p"]
    assert "models" not in reg and "db" not in reg  # save падал — записи не было


def test_add_provider_rejects_bad_scheme_and_host(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    for bad in (
        "https:/user:pass@host/v1",  # битая схема: authority нет, креды в path
        "ftp://host/v1",  # не http(s)
        "http:///v1",  # хоста нет
        "https://user:pass/word@host/v1",  # битый порт (netloc «user:pass»)
    ):
        with pytest.raises(SystemExit, match="api_key_env"):
            ps.add_provider("m", "embed", bad)
    assert "m" not in ps.load_providers()
    # через CLI — отказ без эхо самого url
    with pytest.raises(SystemExit) as e:
        ps.main(
            [
                "providers",
                "add",
                "m",
                "--type",
                "embed",
                "--url",
                "https:/user:pass@host/v1",
            ]
        )
    assert "pass@" not in str(e.value) and "user:" not in str(e.value)


def test_redact_url_reconstructs_without_userinfo():
    # пересборка scheme://host[:port]/path: userinfo падает безусловно
    assert ps._redact_url("https://user:pass@host/v1") == "https://host/v1"
    assert ps._redact_url("https://HOST:8443/v1?a=b#f") == "https://host:8443/v1?a=b#f"
    assert ps._redact_url("http://[::1]:8080/v1") == "http://[::1]:8080/v1"
    # битый порт/authority → плейсхолдер, сырым кредам — нет
    assert ps._redact_url("https://user:pass/word@host/v1") == "<некорректный url>"
    assert ps._redact_url("https:/user:pass@host/v1") == "<некорректный url>"
    assert ps._redact_url("0") == "0"  # маркер «выкл» — не URL, кредов нет


def test_index_after_switch_writes_to_pointed_db(tmp_path, monkeypatch, project):
    # после переключения «index» пишет в УКАЗАННЫЙ файл, старый не трогается
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)  # старый индекс: a.md
    old_db = ps.db_path(project)
    ps.add_provider("e2", "embed", ps.EMBED_URL, model="fake")
    out = ps.reindex_project("p", "e2")
    pointed = Path(out["db"])
    Path(project["root"], "b.md").write_text("новый файл", encoding="utf-8")
    ps.update(ps.load_registry()["p"])  # то, что делает CLI index

    def files_in(path):
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return con.execute("select count(*) from files").fetchone()[0]
        finally:
            con.close()

    assert files_in(pointed) == 2  # писалось в указанный файл
    assert files_in(old_db) == 1  # старый индекс не тронут


def test_model_cli_switches_index_pointer(tmp_path, monkeypatch, project):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)
    ps.add_provider("e2", "embed", ps.EMBED_URL, model="fake")
    out = ps.reindex_project("p", "e2")
    assert ps.load_registry()["p"]["db"] == out["db"]
    ps.set_project_models("p", embed="e2")  # та же назначка — указатель остаётся
    assert ps.load_registry()["p"]["db"] == out["db"]
    assert ps.main(["model", "p", "--embed", "local-embed"]) == 0
    reg = ps.load_registry()["p"]
    assert reg["models"]["embed"] == "local-embed" and reg["db_model"] == "fake"
    assert reg["db"] != out["db"] and Path(reg["db"]).exists()
    assert Path(out["db"]).exists()


def test_model_change_stages_if_only_a_previous_key_exists(project, monkeypatch):
    ps.save_registry({"p": project})
    key = hashlib.sha1(f"{project['root']}\0local-embed\0fake\0p".encode()).hexdigest()[
        :12
    ]
    legacy = ps.cache_dir() / f"{key}.db"
    ps.update({**project, "_db_override": str(legacy)})
    before = legacy.read_bytes()
    ps.add_provider("next", "embed", ps.EMBED_URL, model="next-model")

    def fail(*args):
        raise ps.EmbedDown("provider down")

    monkeypatch.setattr(ps, "embed", fail)
    with pytest.raises(ps.EmbedDown):
        ps.set_project_models("p", embed="next")
    assert ps.load_registry()["p"] == project and legacy.read_bytes() == before


def test_interrupt_after_save_keeps_selected_db(tmp_path, monkeypatch, project):
    # Ctrl-C сразу после фиксации реестра (между save и выходом из локов):
    # опубликованный файл удалять нельзя — реестр уже указывает на него
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)
    old_db = ps.db_path(project)
    ps.add_provider("e2", "embed", ps.EMBED_URL, model="fake")
    real_save = ps.save_registry

    def save_then_interrupt(reg):
        real_save(reg)
        raise KeyboardInterrupt  # прерывание между save и выходом из контекстов

    monkeypatch.setattr(ps, "save_registry", save_then_interrupt)
    with pytest.raises(KeyboardInterrupt):
        ps.reindex_project("p", "e2")
    reg = ps.load_registry()["p"]
    pointed = Path(reg["db"])
    assert pointed.exists()  # опублированный файл НЕ удалён
    assert reg["models"]["embed"] == "e2" and reg["db_model"] == "fake"
    assert old_db.exists()


def test_db_pointer_inactive_when_model_changes(tmp_path, monkeypatch, project):
    # эндпоинт начал отдавать другую модель под тем же профилем: указатель
    # перестаёт действовать (db_model != model_id), путь считается по ключу —
    # векторы разных моделей в одном индексе не мешаются
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    ps.save_registry({"p": project})
    ps.update(project)
    ps.add_provider("e2", "embed", ps.EMBED_URL, model="fake")
    out = ps.reindex_project("p", "e2")
    pointed = Path(out["db"])
    assert out["db_model"] == "fake"  # модель сборки зафиксирована
    assert ps.db_path(ps.load_registry()["p"]) == pointed  # указатель активен
    profiles = ps.load_providers()
    profiles["e2"]["model"] = "other"
    ps.save_providers(profiles)
    fallback = ps.db_path(ps.load_registry()["p"])
    assert fallback != pointed and fallback.suffix == ".db"  # вычисленный путь


@pytest.mark.parametrize(
    "suffix",
    [
        "?key=secret",
        "?API_KEY=secret",
        "?%74oken=secret",
        "?access_token=secret",
        "?sig=secret",
        "?signature=secret",
    ],
)
def test_provider_query_credentials_rejected_in_add_and_seed(
    tmp_path, monkeypatch, suffix
):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    url = "https://api.example/v1/embeddings" + suffix
    with pytest.raises(SystemExit) as exc:
        ps.add_provider("bad", "embed", url)
    assert "secret" not in str(exc.value)
    assert "secret" not in ps._redact_url(url)
    ps.providers_path().unlink(missing_ok=True)
    monkeypatch.setenv("PROJECT_SEARCH_EMBED_URL", url)
    with pytest.raises(RuntimeError) as exc:
        ps.load_providers()
    assert "secret" not in str(exc.value) and not ps.providers_path().exists()


def test_authenticated_non_loopback_provider_requires_https(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    with pytest.raises(SystemExit, match="HTTPS"):
        ps.add_provider(
            "bad", "embed", "http://example.test/embeddings", api_key_env="KEY"
        )
    assert "bad" not in ps.load_providers()


def test_provider_redirect_never_forwards_bearer(monkeypatch):
    monkeypatch.setenv("REDIRECT_TEST_KEY", "local-test-secret")
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            if self.path == "/v1/models":
                self.send_response(302)
                self.send_header(
                    "Location", f"http://127.0.0.1:{other.server_port}/target"
                )
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data":[{"id":"unexpected"}]}')

    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server,
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as other,
    ):
        threads = [
            threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.01})
            for s in (server, other)
        ]
        for thread in threads:
            thread.start()
        try:
            profile = {
                "id": "test",
                "url": f"http://127.0.0.1:{server.server_port}/v1/embeddings",
                "api_key_env": "REDIRECT_TEST_KEY",
            }
            with pytest.raises(ps.EmbedDown):
                ps.model_id(profile)
        finally:
            for s, thread in zip((server, other), threads):
                s.shutdown()
                thread.join()
    assert seen == [("/v1/models", "Bearer local-test-secret")]


@pytest.mark.parametrize(
    "change", ["embed", "db", "exts", "exclude", "kinds", "rerank"]
)
def test_stage_checks_live_index_settings_and_merges_rerank(
    project, monkeypatch, change
):
    ps.save_registry({"p": project})
    ps.add_provider("next", "embed", ps.EMBED_URL, model="next-model")
    original = ps.embed

    def concurrent_write(texts, profile):
        current = ps.load_registry()
        cfg = current["p"]
        if change == "embed":
            cfg["models"] = {"embed": "local-embed"}
        elif change == "db":
            cfg["db"] = "newer.db"
        elif change == "kinds":
            cfg.pop("text")
        elif change == "rerank":
            ps.set_project_models("p", rerank="")
            return original(texts, profile)
        else:
            cfg["text"][change] = [] if change == "exts" else "new-rule"
        ps.save_registry(current)
        return original(texts, profile)

    monkeypatch.setattr(ps, "embed", concurrent_write)
    if change == "rerank":
        assert ps.reindex_project("p", "next")["models"] == {
            "rerank": "",
            "embed": "next",
        }
    else:
        with pytest.raises(RuntimeError, match="изменил"):
            ps.reindex_project("p", "next")
        assert not list(ps.cache_dir().glob("*.db"))
        assert ps.load_registry()["p"].get("models", {}).get("embed") != "next"


def test_staged_build_and_open_index_pin_discovered_model(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_SEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ps, "RERANK_URL", "0")
    root = tmp_path / "project"
    root.mkdir()
    (root / "a.md").write_text("first document")
    (root / "b.md").write_text("second document")
    ps.add_project("p", str(root), ["text"])
    ps.set_project_models("p", rerank="")
    url = "https://example.test/v1/embeddings"
    ps.add_provider("next", "embed", url)
    calls = []

    def provider(req, timeout=None):
        body = json.loads(req.data) if req.data else None
        calls.append((req.full_url, body and body.get("model")))
        if body is None:
            return _Resp({"data": [{"id": "discovered"}]})
        return _Resp(
            {"model": "discovered", "data": [{"index": 0, "embedding": [1, 0]}]}
        )

    monkeypatch.setattr(ps, "_provider_open", provider)
    cfg = ps.reindex_project("p", "next")
    assert cfg["db_model"] == "discovered"
    models_url = "https://example.test/v1/models"
    assert calls == [(models_url, None), (url, "discovered"), (url, "discovered")]
    idx = ps.Index(cfg, readonly=True)
    try:
        profiles = ps.load_providers()
        profiles["next"].update(
            url="https://different.test/v1/embeddings", model="other"
        )
        ps.save_providers(profiles)
        transfers = {}
        assert idx.search("document", refresh=False, transfers=transfers)[1]
        assert calls[-2:] == [(models_url, None), (url, "discovered")]
        assert transfers["embed"]["model"] == "discovered"
    finally:
        idx.db.close()


@pytest.mark.parametrize(
    "data",
    [
        {"model": "different-private-id", "data": [{"index": 0, "embedding": [1, 0]}]},
        {"model": "pinned", "data": [{"index": 0, "embedding": ["private-value", 0]}]},
    ],
)
def test_bad_embed_response_fails_without_exposing_provider_values(
    project, monkeypatch, data
):
    ps.add_provider(
        "next", "embed", "https://example.test/v1/embeddings", model="pinned"
    )
    project["models"] = {"embed": "next"}
    monkeypatch.setattr(ps, "embed", EMBED_TRANSPORT)
    monkeypatch.setattr(ps, "_provider_open", lambda *a, **k: _Resp(data))
    with pytest.raises(RuntimeError) as exc:
        ps.update(project)
    assert "private" not in str(exc.value)
    assert "private" not in ps.progress_path(project).read_text()


EMBED_TRANSPORT = ps.embed
