"""project-search: единый движок поиска по проектам (код, тексты, wiki)."""

import argparse
import contextlib
import errno
import hashlib
import http.client
import ipaddress
import json
import math
import os
import posixpath
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import Counter, defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import chain, combinations
from pathlib import Path

import numpy as np

KINDS = ("code", "text", "wiki")


def _has_query_secret(query: str) -> bool:
    return any(
        name.casefold()
        in {"key", "api_key", "token", "access_token", "sig", "signature"}
        for name, _ in urllib.parse.parse_qsl(
            query.replace(";", "&"), keep_blank_values=True
        )
    )


def _redact_url(url: str) -> str:
    """URL для вывода без userinfo и параметров с ключами."""
    if url in ("", "0"):
        return url
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        port = parts.port  # битый/вне диапазона → ValueError
        if parts.scheme not in ("http", "https") or not host:
            return "<некорректный url>"
        if ":" in host:  # IPv6: hostname без скобок — обратно в скобки
            host = f"[{host}]"
        netloc = host if port is None else f"{host}:{port}"
        out = f"{parts.scheme}://{netloc}{parts.path}"
        if parts.query and not _has_query_secret(parts.query):
            out += f"?{parts.query}"
        if parts.fragment and not _has_query_secret(parts.fragment):
            out += f"#{parts.fragment}"
        return out
    except ValueError:
        return "<некорректный url>"


def _public_provider_url(url: str) -> str:
    # Query и fragment могут содержать ключи; панели достаточно адреса и пути.
    return _redact_url(url).split("?", 1)[0].split("#", 1)[0]


EMBED_URL = os.environ.get(
    "PROJECT_SEARCH_EMBED_URL", "http://127.0.0.1:8086/v1/embeddings"
)
EMBED_DOWN = (
    f"Сервер эмбеддингов не отвечает "
    f"(PROJECT_SEARCH_EMBED_URL={_public_provider_url(EMBED_URL)}). "
    "Запусти сервер эмбеддингов и повтори."
)
BATCH = 16
SCHEMA = 1

POOL = 200  # верхних векторных позиций на вид для RRF
RRF_K = 10
FTS_WEIGHT = 0.5
RERANK_N = 20  # сколько верхних hits гонять через реранкер
RERANK_CHARS = 1500
PER_SECTION = 2  # максимум hits на (файл, заголовок)
SNIPPET = int(os.environ.get("PROJECT_SEARCH_SNIPPET", "1500"))
STALE_PROGRESS = (
    600  # секунд: прогресс-файл с total>0 старше порога считается простаивающим
)
RERANK_URL = os.environ.get(
    "PROJECT_SEARCH_RERANK_URL", "http://127.0.0.1:8087/v1/rerank"
)

CODE = {
    "exts": [".php", ".js", ".ts", ".vue", ".py", ".go"],
    "exclude": r"(^|/)(vendor|bitrix|node_modules|libs|dist|build|upload|uploads|cache|wp-admin|wp-includes|fontawesome|font-awesome|\.venv|__pycache__)/|\.min\.js$|(^|/)wp-[\w-]+\.php$",
    "max_file": 100000,
    "paths": ["."],
}
TEXT = {
    "exts": [".md", ".txt"],
    "exclude": r"(^|/)(node_modules|\.?venv|dist|build|__pycache__)/",
    "max_file": 5000000,
    "paths": ["."],
}
WIKI = {**TEXT, "exts": [".md"]}
DEFAULTS = {"code": CODE, "text": TEXT, "wiki": WIKI}


def cache_dir() -> Path:
    """Абсолютный путь кеша. Каталог не создаёт: только write-пути вызывают _ensure_cache_dir."""
    d = os.environ.get("PROJECT_SEARCH_HOME")
    if d:
        p = Path(os.path.abspath(d))
    elif os.name == "nt":
        p = Path(os.environ["LOCALAPPDATA"]) / "project-search"
    else:
        p = Path.home() / ".cache" / "project-search"
    return p


def _ensure_cache_dir() -> Path:
    p = cache_dir()
    p.mkdir(parents=True, exist_ok=True)
    return p


@contextlib.contextmanager
def _index_lock(cfg, profile: dict | None = None, *, blocking: bool = True):
    """Эксклюзивный lock на время всего refresh'а индекса (discovery → commit)."""
    name = db_path(cfg, profile).name + ".lock"
    with (_ensure_cache_dir() / name).open("a", encoding="utf-8") as f:
        try:
            if os.name == "nt":
                import msvcrt

                mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
                msvcrt.locking(f.fileno(), mode, 1)
            else:
                import fcntl

                mode = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
                fcntl.flock(f, mode)
        except OSError as e:
            if not blocking and e.errno in (errno.EACCES, errno.EAGAIN):
                raise ProjectConflict("идёт индексация") from e
            raise
        yield


_registry_lock_depth = threading.local()


@contextlib.contextmanager
def _registry_lock():
    """Эксклюзивный lock на время чтения-изменения-записи реестра/провайдеров.
    Повторный захват в том же потоке — no-op: flock по второму fd ждал бы вечно,
    а load_providers() сеет под тем же локом, что и add/remove.
    shortcut: msvcrt.LK_LOCK на Windows ждёт ~100 с и бросает OSError, а не висит."""
    if getattr(_registry_lock_depth, "held", False):
        yield
        return
    with (_ensure_cache_dir() / "registry.lock").open("a", encoding="utf-8") as f:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX)
        _registry_lock_depth.held = True
        try:
            yield
        finally:
            _registry_lock_depth.held = False


def load_registry() -> dict[str, dict]:
    f = cache_dir() / "registry.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def save_registry(reg: dict[str, dict]) -> None:
    f = _ensure_cache_dir() / "registry.json"
    # уникальный tmp в той же папке: конкурентные сохранения не делят один путь
    fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=f.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as h:
            h.write(json.dumps(reg, ensure_ascii=False, indent=1))
        os.replace(
            tmp, f
        )  # атомарно: прерванная запись не оставляет битый registry.json
    except BaseException:
        os.unlink(tmp)
        raise


def providers_path() -> Path:
    """Путь к стору профилей моделей. Как cache_dir: только write-пути его создают."""
    return cache_dir() / "providers.json"


def _read_providers(path: Path) -> dict:
    try:
        profiles = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError):
        raise RuntimeError("Некорректный providers.json") from None
    if not isinstance(profiles, dict):
        raise RuntimeError("Некорректный providers.json")
    return profiles


def load_providers(*, seed: bool = True) -> dict[str, dict]:
    """Профили из providers.json; при первом чтении сеет local-embed/local-rerank из env.
    Сид идёт под локом с повторной проверкой файла: конкурентный add не затирается."""
    f = providers_path()
    try:
        return _read_providers(f)
    except FileNotFoundError:
        if not seed:
            return {}
    with _registry_lock():
        if f.exists():  # конкурентное сохранение успело записать — не затирать defaults
            return _read_providers(f)
        prov = {
            "local-embed": {
                "id": "local-embed",
                "type": "embed",
                "url": os.environ.get(
                    "PROJECT_SEARCH_EMBED_URL", "http://127.0.0.1:8086/v1/embeddings"
                ),
                "model": "",
                "api_key_env": "",
                "timeout": 120,
            },
            # env «0»/пусто сеет профиль всё равно: выключение — семантика provider_for
            "local-rerank": {
                "id": "local-rerank",
                "type": "rerank",
                "url": os.environ.get(
                    "PROJECT_SEARCH_RERANK_URL", "http://127.0.0.1:8087/v1/rerank"
                ),
                "model": "",
                "api_key_env": "",
                "timeout": 10,
            },
        }
        for profile in prov.values():
            _validate_provider_url(profile)
        save_providers(prov)
        return prov


def save_providers(prov: dict[str, dict]) -> None:
    f = _ensure_cache_dir() / "providers.json"
    # как save_registry: уникальный tmp + атомарный replace, битый файл не остаётся
    fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=f.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as h:
            h.write(json.dumps(prov, ensure_ascii=False, indent=1))
        os.replace(tmp, f)
    except BaseException:
        os.unlink(tmp)
        raise


def _validate_provider_url(profile: dict) -> None:
    url = profile["url"]
    if profile.get("type") == "rerank" and url in ("", "0"):
        return
    try:
        parts = urllib.parse.urlsplit(url)
        parts.port
        host = parts.hostname
        valid = (
            parts.scheme in ("http", "https")
            and host
            and "@" not in parts.netloc
            and not re.search(r"[\s\\\x00-\x1f\x7f]", url)
            and not _has_query_secret(parts.query)
            and not _has_query_secret(parts.fragment)
        )
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise RuntimeError(
            "Некорректный URL провайдера: нужен http(s)://hostname "
            "без ключей в URL; ключ задаётся через api_key_env"
        )
    if profile.get("api_key_env") and parts.scheme == "http" and host != "localhost":
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise RuntimeError("Для провайдера с ключом вне loopback требуется HTTPS")


class ProviderConflict(SystemExit):
    def __init__(self, message, projects=None):
        super().__init__(message)
        self.projects = projects


class ProviderNotFound(SystemExit):
    pass


def add_provider(pid, type, url, model="", api_key_env="", timeout=None) -> dict:
    """Профиль в сторе. Секрет не принимается: только имя env-переменной api_key_env."""
    if not pid:
        raise SystemExit("Нужен id провайдера")
    if not url:
        raise SystemExit("Нужен url провайдера")
    p = {
        "id": pid,
        "type": type,
        "url": url,
        "model": model,
        "api_key_env": api_key_env,
        "timeout": timeout if timeout is not None else (120 if type == "embed" else 10),
    }
    err = _profile_field_error(p)
    if err is not None:
        raise SystemExit(f"Некорректный профиль: {err}")
    try:
        _validate_provider_url(p)
    except RuntimeError as e:
        raise SystemExit(str(e)) from None
    # тот же lock, что у реестра: оба стора живут в одном кеше, писатель один
    with _registry_lock():
        prov = load_providers()
        if _provider_key(prov, pid) is not None:
            raise ProviderConflict("профиль существует")
        prov[pid] = p
        save_providers(prov)
    return p


def remove_provider(pid) -> None:
    with _registry_lock():
        prov = load_providers()
        key = _provider_key(prov, pid)
        if key is None:
            raise ProviderNotFound(
                f"Провайдер '{pid}' не найден. Доступны: "
                f"{', '.join(sorted(prov)) or '(нет)'}"
            )
        if projects := _projects_using(key, load_registry(), prov):
            raise ProviderConflict(
                f"Провайдер используется проектами: {', '.join(projects)}", projects
            )
        del prov[key]
        save_providers(prov)


def provider_secret(p: dict) -> str:
    """Значение ключа из env по имени api_key_env; пустое api_key_env — без ключа.
    Значение не логируется и не попадает в тексты ошибок — только имя переменной."""
    var = p.get("api_key_env", "")
    if not var:
        return ""
    val = os.environ.get(var, "")
    if not val:
        raise RuntimeError(
            f"нет ключа провайдера '{p.get('id', '')}': переменная окружения {var} не задана"
        )
    return val


def _env_default_provider(kind: str) -> dict:
    """Дефолт из env-глобалей: fallback, когда стор отсутствует/битый."""
    return {
        "id": "local-embed" if kind == "embed" else "local-rerank",
        "type": kind,
        "url": RERANK_URL if kind == "rerank" else EMBED_URL,
        "model": "",
        "api_key_env": "",
        "timeout": 120 if kind == "embed" else 10,
    }


def _profile_field_error(p) -> str | None:
    """Деталь первой проблемы в профиле или None, если профиль валиден.
    Строго: id/type/url/model/api_key_env — строки, type ∈ {embed,rerank},
    timeout — число > 0 (bool — не число, проверяется первым)."""
    if not isinstance(p, dict):
        return "ожидается объект"
    for f in ("id", "type", "url", "model", "api_key_env"):
        if not isinstance(p.get(f), str):
            return f"поле '{f}' должно быть строкой"
    if p["type"] not in ("embed", "rerank"):
        return f"поле 'type' должно быть embed или rerank"
    t = p.get("timeout")
    if (
        isinstance(t, bool)
        or not isinstance(t, (int, float))
        or t <= 0
        or (isinstance(t, float) and not math.isfinite(t))
    ):
        return f"поле 'timeout' должно быть числом > 0"
    return None


def _stored_default_provider(kind: str, profiles: dict | None = None) -> dict | None:
    """Дефолтный профиль из providers.json без сида: правка local-* действует
    на неявный выбор сразу, а status/чтение индекса не создают файл (read-only).
    Стор отсутствует/битый/не тот тип/не тот объект → None — вызывающий падает
    на env; файл пользователя при этом не перезаписывается."""
    if profiles is None:
        try:
            profiles = json.loads(providers_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    if not isinstance(profiles, dict):
        return None
    p = profiles.get(f"local-{kind}")
    if _profile_field_error(p) is not None:
        return None  # битые поля → env-fallback, без записи в файл
    # у rerank пустой url — не битость, а «выключен»: отдаём, решит provider_for
    return p if p["type"] == kind else None


def provider_for(cfg: dict, kind: str, *, seed: bool = True) -> dict | None:
    """Профиль транспорта для вида: явный cfg['models'][kind] (rerank «»/'0' — выкл),
    иначе дефолт вида из стора (env — fallback); неизвестный id — RuntimeError,
    без молчаливой подмены. У rerank пустой/«0» url означает выключение → None."""
    if kind not in ("embed", "rerank"):
        raise RuntimeError(f"неизвестный вид транспорта: {kind}")
    sel = (cfg.get("models") or {}).get(kind)
    if kind == "rerank" and sel in ("", "0"):
        return None
    if sel:
        prov = load_providers(seed=seed)
        if sel not in prov:
            raise RuntimeError(
                f"неизвестный профиль '{sel}'. Доступны: "
                f"{', '.join(sorted(prov)) or '(нет)'}"
            )
        p = prov[sel]
        err = _profile_field_error(p)
        if err is not None:
            raise RuntimeError(f"профиль '{sel}' в providers.json битый: {err}")
        if p["type"] != kind:
            raise RuntimeError(
                f"профиль '{sel}' имеет тип '{p['type']}', а нужен '{kind}'"
            )
    else:
        p = _stored_default_provider(kind) or _env_default_provider(kind)
    if kind == "rerank" and p["url"] in ("", "0"):
        return None  # выключенный реранкер — не ошибка, а отсутствие профиля
    return p


def default_config(pid: str, root: str, kinds: list[str]) -> dict:
    cfg = {"id": pid, "root": os.path.realpath(root)}
    for kind in kinds:
        cfg[kind] = {
            **DEFAULTS[kind],
            "exts": list(DEFAULTS[kind]["exts"]),
            "paths": list(DEFAULTS[kind]["paths"]),
        }
    return cfg


def validate_project_id(pid: str) -> None:
    if not pid:
        raise ValueError("нужен id проекта")
    if pid in {".", ".."} or "/" in pid or "\\" in pid:
        raise ValueError(
            "В id проекта недопустимы «.» и «..» целиком, а также «/» и «\\»"
        )


def add_project(
    pid: str, root: str, kinds: list[str], config: dict | None = None
) -> dict:
    unknown = [k for k in kinds if k not in KINDS]
    if unknown:
        raise SystemExit(
            f"Неизвестные виды: {', '.join(unknown)}. Допустимы: {', '.join(KINDS)}"
        )
    pid = (pid or "").strip() or os.path.basename(os.path.realpath(root))
    try:
        validate_project_id(pid)
    except ValueError as e:
        raise RuntimeError(str(e)) from e
    cfg = (
        config
        if config is not None
        else default_config(pid, root, [k for k in KINDS if k in kinds])
    )
    cfg["id"] = pid
    cfg["root"] = os.path.realpath(root)
    # секции всегда в порядке KINDS, даже если config пришёл извне
    cfg = {
        **{k: v for k, v in cfg.items() if k not in KINDS},
        **{k: cfg[k] for k in KINDS if k in cfg},
    }
    with _registry_lock():
        reg = load_registry()
        reg[pid] = cfg
        save_registry(reg)
    return cfg


class ProjectConflict(RuntimeError):
    pass


def create_project(pid: str, root: str, kinds: list[str]) -> dict:
    if not isinstance(root, str) or not os.path.isdir(root):
        raise ValueError("корень не найден или не каталог")
    if not isinstance(kinds, list) or not kinds or any(k not in KINDS for k in kinds):
        raise ValueError(f"выберите виды из: {', '.join(KINDS)}")
    if not isinstance(pid, str):
        raise ValueError("id проекта должен быть строкой")
    root = os.path.realpath(root)
    pid = pid.strip() or os.path.basename(root)
    validate_project_id(pid)
    with _registry_lock():
        reg = load_registry()
        if pid in reg:
            raise ProjectConflict("проект уже существует")
        cfg = default_config(pid, root, list(dict.fromkeys(kinds)))
        reg[pid] = cfg
        save_registry(reg)
    return cfg


_INDEX_FILE_SUFFIXES = ("", "-wal", "-shm", ".progress.json", ".lock")


def _project_index_paths(cfg: dict) -> set[Path]:
    cache = cache_dir()
    prefix = _project_index_prefix(cfg)
    # Lock может появиться раньше БД, а спутники могут пережить саму БД.
    paths = {
        path.with_name(path.name.removesuffix(suffix))
        for suffix in _INDEX_FILE_SUFFIXES
        for path in cache.glob(f"{prefix}-*.db{suffix}")
        if path.is_file() or path.is_symlink()
    }
    if pointer := cfg.get("db"):
        pointed = Path(pointer)
        # Удаление чистит кэш; сохранённый путь не должен удалять исходники.
        if pointed.suffix == ".db" and pointed.parent.resolve() == cache.resolve():
            paths.add(cache / pointed.name)
    root = os.path.realpath(cfg["root"])
    for path in cache.glob("????????????.db"):
        if path.is_symlink() or not path.is_file():
            continue
        with contextlib.suppress(sqlite3.Error):
            db = db_for({"_db_override": str(path)}, readonly=True)
            if db is not None:
                with contextlib.closing(db):
                    if db.execute("select v from meta where k='root'").fetchone() == (
                        root,
                    ):
                        paths.add(path)
    return paths


def _unlink_index_file(path: Path) -> bool:
    try:
        path.unlink()
    except OSError:
        # Очистка кэша не отменяет уже сохранённое удаление из реестра.
        return False
    return True


def remove_project(pid: str) -> dict:
    with _registry_lock():
        reg = load_registry()
        paths = sorted(_project_index_paths(reg[pid]))
        lock_paths = [db.with_name(db.name + ".lock") for db in paths]
        new_locks = set()
        committed = False
        removed = 0
        with contextlib.ExitStack() as locks:
            try:
                for db, lock in zip(paths, lock_paths):
                    existed = lock.exists()
                    locks.enter_context(
                        _index_lock({"_db_override": str(db)}, blocking=False)
                    )
                    if not existed:
                        new_locks.add(lock)
                del reg[pid]
                save_registry(reg)
                committed = True
                for db in paths:
                    for suffix in _INDEX_FILE_SUFFIXES[:-1]:
                        removed += _unlink_index_file(db.with_name(db.name + suffix))
            finally:
                if os.name == "nt":
                    locks.close()  # Windows не позволяет удалить открытый lock-файл.
                for lock in lock_paths if committed else new_locks:
                    if _unlink_index_file(lock) and lock not in new_locks:
                        removed += 1
    return {"project": pid, "index_files": removed}


def _parts(path: str) -> tuple:
    return Path(path).parts


def resolve_project(
    pid: str | None, cwd: str | None = None, reg: dict | None = None
) -> dict:
    if reg is None:
        reg = load_registry()
    if pid:
        if pid not in reg:
            raise SystemExit(
                f"Проект '{pid}' не найден. Доступны: {', '.join(sorted(reg)) or '(нет)'}"
            )
        return reg[pid]
    cwd_p = _parts(os.path.realpath(cwd or os.getcwd()))
    # сравнение по компонентам: вложенные папки резолвятся, «project» и «project-other» различаются
    matches = [
        p for p in reg.values() if _parts(p["root"]) == cwd_p[: len(_parts(p["root"]))]
    ]
    if not matches:
        raise SystemExit(
            f"В текущей папке нет проекта. Доступны: {', '.join(sorted(reg)) or '(нет)'}"
        )
    matches.sort(key=lambda p: len(_parts(p["root"])), reverse=True)
    if len(matches) > 1 and _parts(matches[0]["root"]) == _parts(matches[1]["root"]):
        raise SystemExit(
            f"Неоднозначный проект для {cwd_p}: {', '.join(sorted(p['id'] for p in matches))}"
        )
    return matches[0]


def set_project_models(
    pid, embed: str | None = None, rerank: str | None = None, *, progress=None
) -> dict:
    """Назначает профили; для нового embed при наличии индекса сначала строит новый."""
    if embed == "":
        embed = "local-embed"
    changes = {k: v for k, v in (("embed", embed), ("rerank", rerank)) if v is not None}
    with _registry_lock():
        try:
            cfg = resolve_project(pid)
        except SystemExit as e:
            raise RuntimeError(str(e)) from e
        target = {**cfg, "models": {**(cfg.get("models") or {}), **changes}}
        if rerank is not None:
            provider_for(target, "rerank")
        ep = provider_for(target, "embed") if embed is not None else None
        switched = embed is not None and embed != _assigned_profile(cfg, "embed")
        if not (switched and _has_index(cfg)):
            reg = load_registry()
            entry = reg[cfg["id"]]
            entry["models"] = {**(entry.get("models") or {}), **changes}
            if switched:
                entry.pop("db", None)
                entry.pop("db_model", None)
            save_registry(reg)
            return entry
    return _build_and_switch(cfg, ep, changes, progress)


def _has_index(cfg: dict) -> bool:
    if cfg.get("db") and Path(cfg["db"]).is_file():
        return True
    # Только обычные БД; уникальные файлы незавершённых сборок не считаются.
    if any(
        p.is_file()
        for p in cache_dir().glob(f"{_project_index_prefix(cfg)}-????????????.db")
    ):
        return True
    # Старые БД без указателя не хранят id проекта. При общем корне выбираем
    # безопасную сборку; для проверки не нужен доступ к прежнему провайдеру.
    for path in cache_dir().glob("????????????.db"):
        with contextlib.suppress(sqlite3.Error):
            db = db_for({"_db_override": str(path)}, readonly=True)
            if db is not None:
                with contextlib.closing(db):
                    if db.execute("select v from meta where k='root'").fetchone() == (
                        cfg["root"],
                    ):
                        return True
    return False


def _fresh_db_path(cfg: dict, profile: dict) -> Path:
    """Уникальный новый файл для очередной сборки: база от ключа пары (проект,
    профиль, модель) + uuid вызова — параллельные reindex не делят файл и не
    перезаписывают старые индексы."""
    return cache_dir() / f"{_index_key(cfg, profile)}.{uuid.uuid4().hex[:12]}.db"


def _drop_built(built: Path) -> None:
    """Неудачная сборка: сам файл и всё семейство его уникального имени
    (wal/shm, progress, lock). Старые индексы затронуться не могут."""
    for p in built.parent.glob(built.name + "*"):
        with contextlib.suppress(OSError):
            p.unlink()


def _registry_selects(pid: str, built: Path) -> bool:
    """Уже опубликовано? Реестр пишется атомарно, поэтому состояние надёжнее
    флага: прерывание могло прийти между записью файла и присвоением флага."""
    try:
        return load_registry().get(pid, {}).get("db") == str(built)
    except Exception:
        return False


def reindex_project(
    pid,
    embed: str | None = None,
    progress: dict | None = None,
    log=lambda *a: None,
    *,
    snapshot: dict | None = None,
) -> dict:
    """Без embed обновляет активный индекс; с embed собирает и переключает указатель."""
    try:
        cfg = snapshot if snapshot is not None else resolve_project(pid)
    except SystemExit as e:
        raise RuntimeError(str(e)) from e
    if embed is None:
        changed, gone, chunks = update(cfg, progress, log)
        if progress is not None:
            progress.update(changed=changed, gone=gone, chunks=chunks)
        return cfg

    changes = {"embed": embed or "local-embed"}
    target = {**cfg, "models": {**(cfg.get("models") or {}), **changes}}
    return _build_and_switch(cfg, provider_for(target, "embed"), changes, progress, log)


def _build_and_switch(cfg, profile, assignments, progress=None, log=lambda *a: None):
    """Строит отдельную БД и публикует её, если снимок проекта ещё актуален."""
    captured_root = os.path.realpath(cfg["root"])
    ep = _pin_embed(profile)
    target = {**cfg, "models": {**(cfg.get("models") or {}), **assignments}}
    built = _fresh_db_path(target, ep)
    published = (
        False  # после фиксации реестра файл удалять нельзя: на него уже указывают
    )
    try:
        changed, gone, chunks = update(
            {**target, "_db_override": str(built)}, progress, log, profile=ep
        )
        # Per-index lock перед registry lock — порядок тот же, что у писателей.
        with _index_lock(target, ep):
            with _registry_lock():
                current = load_providers().get(assignments["embed"])
                if current != profile or _profile_field_error(current) is not None:
                    raise RuntimeError("профиль изменился во время сборки; повторите")
                reg = load_registry()
                entry = reg.get(cfg["id"])
                if entry is None:
                    raise RuntimeError("проект удалён во время сборки; повторите")
                if os.path.realpath(entry["root"]) != captured_root:
                    raise RuntimeError(
                        "корень проекта изменился во время сборки; повторите"
                    )
                if (entry.get("models") or {}).get("embed") != (
                    cfg.get("models") or {}
                ).get("embed") or any(
                    entry.get(k) != cfg.get(k) for k in ("db", "db_model", *KINDS)
                ):
                    raise RuntimeError(
                        "настройки индекса изменились во время сборки; повторите"
                    )
                models = {**(entry.get("models") or {}), **assignments}
                if "rerank" in assignments:
                    provider_for({**entry, "models": models}, "rerank")
                try:
                    entry["models"] = models
                    entry["db"] = str(built)
                    entry["db_model"] = ep["model"]
                    save_registry(reg)
                    published = True  # реестр зафиксирован: прерывание ниже не удаляет
                except OSError as e:  # диск/права — строка, а не traceback
                    raise RuntimeError(f"публикация индекса не удалась: {e}") from e
    except BaseException:
        # публикация = флаг после save И состояние реестра (запись атомарна):
        # прерывание между записью реестра и присвоением флага (Ctrl-C внутри
        # save_registry) не должно удалить уже выбранный файл
        if not published and not _registry_selects(cfg["id"], built):
            _drop_built(built)
        raise
    if progress is not None:
        progress.update(changed=changed, gone=gone, chunks=chunks)
    return entry


def _git_candidates(root: str) -> list[str] | None:
    """Файлы из git или None (нет git, ошибка git, work-tree корень != корень проекта)."""
    try:
        top = subprocess.run(
            ["git", "-C", root, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
        )
        if top.returncode:
            return None
        out = subprocess.run(
            ["git", "-C", root, "ls-files", "-z", "-co", "--exclude-standard"],
            capture_output=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):  # OSError: git не установлен
        return None
    # срезать ровно один перевод строки — терминатор вывода; в имени папки они сохраняются
    top_path = top.stdout[:-1] if top.stdout.endswith("\n") else top.stdout
    if not top_path or os.path.realpath(top_path) != root:
        return None
    names = out.stdout.decode("utf-8", "surrogateescape").split("\0")
    # -z: пути без кавычек; дедупликация на случай повтора (трекается + пересоздан)
    return list(dict.fromkeys(n for n in names if n))


def _kind_section(kind: str, sec: dict) -> dict:
    """Секция вида с дефолтами: опущенные exts/exclude/max_file/paths — из DEFAULTS.
    Пустые paths оставляем пустыми: такой вид не даёт файлов (выключен), а не падает."""
    merged = {**DEFAULTS[kind], **sec}
    merged["exts"] = list(merged["exts"])
    merged["paths"] = list(merged["paths"])
    merged["rx"] = re.compile(merged["exclude"])
    return merged


def _escapes(root_real: str, p: str) -> bool:
    """Реальный путь p уходит за realpath(root): симлинк/«..» за пределы корня.
    commonpath не спотыкается о хвостовой разделитель корня («/», «C:\\»).
    shortcut: между проверкой и open() есть TOCTOU — локально, нужен атакующий, гоняющий
    симлинк при индексации (upgrade: O_NOFOLLOW + fstat)."""
    rp = os.path.realpath(p)
    try:
        return os.path.commonpath([root_real, rp]) != os.path.commonpath([root_real])
    except ValueError:  # разные диски / нет общего префикса — точно за пределами
        return True


def _walk(root: str):
    """Ход-обход: пропуск только dot-каталогов; kind-specific excludes — на маршрутизации файла.
    Недоступная подпапка — ошибка, а не молчаливый пропуск (иначе файлы там «исчезнут»)."""

    def _onerr(err):
        raise err

    for d, subdirs, names in os.walk(root, onerror=_onerr):
        rel = os.path.relpath(d, root).replace(os.sep, "/")
        rel = "" if rel == "." else rel + "/"
        subdirs[:] = [s for s in subdirs if not s.startswith(".")]
        yield from (rel + n for n in names)


def list_files(cfg: dict) -> list[tuple[str, str]]:
    """Все файлы проекта как (relpath с «/», kind); вид — первый совпавший в порядке KINDS."""
    root = cfg["root"]
    if not os.path.isdir(root):
        raise OSError(f"корень проекта недоступен: {root}")
    root_real = os.path.realpath(root)
    sections = [(k, _kind_section(k, cfg[k])) for k in KINDS if k in cfg]
    candidates = _git_candidates(root)
    if candidates is None:
        candidates = _walk(root)
    out = []
    for f in candidates:
        if (
            os.sep == "\\"
        ):  # только Windows: нормализуем разделители; на POSIX «\» — обычный символ
            f = f.replace("\\", "/")
        p = os.path.join(root, f)
        if _escapes(root_real, p):
            continue  # симлинк/путь за пределы корня — пропустить
        size = None
        for kind, sec in sections:
            if not f.endswith(tuple(sec["exts"])) or sec["rx"].search(f):
                continue
            if not any(
                s == "." or f.startswith(s.rstrip("/") + "/") for s in sec["paths"]
            ):
                continue  # вне путей вида — игнор ДО stat, чтобы недоступный путь вне scope не падал
            if size is None:
                try:
                    st = os.stat(p)
                except (FileNotFoundError, NotADirectoryError):
                    break  # исчез или каталог стал файлом между обходом и stat — пропуск
                # PermissionError/прочий OSError уходит наверх и обрывает scan ДО удалений
                if not stat.S_ISREG(st.st_mode):
                    break
                size = st.st_size
            if size > sec["max_file"]:
                continue
            out.append((f, kind))
            break
    return out


# --- нарезка на куски и лексические запросы (алгоритмы перенесены из textsearch/codesearch) ---

TARGET, OVERLAP, MAX_CHARS = (
    1200,
    250,
    2500,
)  # символов на кусок текста, перекрытие, жёсткий предел
WINDOW, STEP = 40, 30  # строк в окне кода и сдвиг

HEAD = re.compile(
    r"^\s*(?:(#{1,6})\s+(\S.*)|(Глава\s+(?:\d+|(?:[а-яё]+\s+)?[а-яё]+[аь]я)(?:\.|$).*))$",
    re.I,
)
DECL = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+|final\s+)?(?:public\s+|private\s+|protected\s+)?(?:static\s+)?"
    r"(?:async\s+)?(?:class|interface|trait|enum|function|def|func|type)\s+\w+"
    r"|^\s*(?:export\s+)?(?:const|let)\s+\w+\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>"
)
HEADER = re.compile(r"licen[cs]e|copyright|\(c\)", re.I)

STOP_TEXT = set(
    """the and are for from how what when where which who why with that this into about
как где что это для при или чем его её она они оно там тут ли из на по от до за со во но же
кто когда почему зачем был была было были быть есть нет так уже ещё даже только тоже очень
этот эта эти том тем той них ней ним ему мне меня тебя себя свой своя свои который которая которые
над под про без после перед между через глава главе главы главах сцена сцене
""".split()
)
STOP_CODE = set(
    """a an and are as at be by can do does for from get go how i in into is it its of on or set
should that the their there these this to use used uses using via was what when where which who why will
with without you your again several times after before about code file files function method class
как где что это для при или чем его она они там тут ли из на по от до за с со в во и а но же
""".split()
)


def split_camel(text: str) -> str:
    return re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)


def stem(w: str) -> str:
    # ponytail: грубый стемминг обрезкой окончаний; точнее — snowball, если префиксов станет мало
    return w if len(w) <= 4 else w[: max(4, len(w) - 3)]


def sections(lines: list[str]):
    """Режет текст по заголовкам (# Markdown и «Глава …»). Отдаёт (путь заголовков, начало, конец)."""
    stack, head, start = [], "", 0
    for i, line in enumerate(lines):
        m = HEAD.match(line)
        if not m:
            continue
        if i > start:
            yield head, start, i
        level, title = (len(m[1]), m[2]) if m[1] else (1, m[3])
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title.strip()))
        head, start = " › ".join(t for _, t in stack), i
    if len(lines) > start:
        yield head, start, len(lines)


def chunks_text(text: str) -> list[tuple[int, int, str, str]]:
    """Куски ~TARGET символов по границам строк (абзацев), с перекрытием, не через заголовок."""
    lines = text.splitlines()
    out = []
    for head, a, b in sections(lines):
        start = a
        while start < b:
            end, size = start, 0
            while end < b and (size < TARGET or end == start):
                size += len(lines[end]) + 1
                end += 1
            body = "\n".join(lines[start:end]).strip()
            if body:
                out.append((start + 1, end, head, body[:MAX_CHARS]))
            if end >= b:
                break
            back, ov = end, 0
            while back > start + 1 and ov < OVERLAP:
                back -= 1
                ov += len(lines[back]) + 1
            start = back
    return out


def is_comment(line: str) -> bool:
    s = line.lstrip()
    return s.startswith(("//", "/*", "*")) or (
        s.startswith("#") and not s.startswith(("#[", "#!"))
    )


def header_end(lines: list[str]) -> int:
    i = 0
    while i < len(lines) and (
        not lines[i].strip()
        or lines[i].lstrip().startswith(("<?php", "#!", "declare("))
    ):
        i += 1
    if i >= len(lines) or not is_comment(lines[i]):
        return 0
    j = i
    if lines[i].lstrip().startswith("/*"):
        while j < len(lines) and "*/" not in lines[j]:
            j += 1
        j += 1
    else:
        while j < len(lines) and is_comment(lines[j]):
            j += 1
    if j - i > 40 or not HEADER.search("\n".join(lines[i:j])):
        return 0
    while j < len(lines) and not lines[j].strip():
        j += 1
    return j


def chunks_code(text: str) -> list[tuple[int, int, str, str]]:
    """Куски кода: индекс деклараций (0,0) + скользящие окна по WINDOW строк."""
    lines = text.splitlines()
    out = []
    decls = [l.strip() for l in lines if DECL.match(l)]
    if decls:
        out.append((0, 0, "", "\n".join(decls)[:MAX_CHARS]))
    first = header_end(lines)
    for start in range(first, max(len(lines) - WINDOW + STEP, first + 1), STEP):
        body = "\n".join(lines[start : start + WINDOW]).strip()
        if body:
            out.append(
                (start + 1, min(start + WINDOW, len(lines)), "", body[:MAX_CHARS])
            )
    return out


def chunks_for(kind: str, text: str) -> list[tuple[int, int, str, str]]:
    if kind == "code":
        return chunks_code(text)
    return chunks_text(text)


def fts_query_code(query: str) -> str:
    if re.search(r"[а-яё]", query, re.I):
        return ""  # кириллица в code-индексе бессмысленна
    words = {
        w.lower()
        for w in re.findall(r"\w+", f"{query} {split_camel(query)}")
        if len(w) > 1 and w.lower() not in STOP_CODE
    }
    return " OR ".join(f'"{w}"' for w in sorted(words))


def fts_query_text(query: str) -> str:
    words = {
        w.lower()
        for w in re.findall(r"\w+", query)
        if len(w) > 2 and w.lower() not in STOP_TEXT
    }
    return " OR ".join(f'"{stem(w)}"*' for w in sorted(words))


# --- эмбеддинги и SQLite-индекс (адаптировано из textsearch/codesearch) ---


class EmbedDown(Exception):
    pass


class _NoProviderRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _ProviderProxy(urllib.request.ProxyHandler):
    def proxy_open(self, req, proxy, type):
        # Bearer по HTTP допустим только напрямую на loopback.
        if req.type == "http" and req.has_header("Authorization"):
            return None
        return super().proxy_open(req, proxy, type)


_provider_open = urllib.request.build_opener(_NoProviderRedirect, _ProviderProxy).open


def _provider_headers(profile: dict) -> dict:
    _validate_provider_url(profile)
    if secret := provider_secret(profile):
        return {"Authorization": f"Bearer {secret}"}
    return {}


def _embed_down(profile) -> str:
    if profile is None:
        return EMBED_DOWN
    return (
        f"Сервер эмбеддингов не отвечает (профиль {profile['id']}, "
        f"{_public_provider_url(profile['url'])}). "
        "Запусти сервер эмбеддингов и повтори."
    )


def embed(texts, profile=None, *, shrink=3):
    profile = profile if profile is not None else _env_default_provider("embed")
    body = {"input": texts}
    if profile.get("model"):
        body["model"] = profile["model"]
    headers = {"content-type": "application/json", **_provider_headers(profile)}
    try:
        req = urllib.request.Request(profile["url"], json.dumps(body).encode(), headers)
        with _provider_open(req, timeout=profile.get("timeout") or 120) as r:
            response = json.load(r)
    except urllib.error.HTTPError as e:
        # тело ответа — только для детекта «too large»: оно может эхо-нуть Authorization;
        # в ошибку — только HTTP-статус (ни URL — он может содержать креды, ни тело)
        retry = False
        with e, contextlib.suppress(OSError, http.client.HTTPException):
            retry = e.code >= 400 and shrink and b"too large" in e.read(65536)
        if retry:
            return embed(
                [t[: len(t) * 2 // 3] for t in texts], profile, shrink=shrink - 1
            )
        raise RuntimeError(f"сервер эмбеддингов вернул HTTP {e.code}") from None
    except (OSError, http.client.HTTPException):
        raise EmbedDown(_embed_down(profile)) from None
    except (ValueError, RecursionError, OverflowError):
        raise RuntimeError("сервер эмбеддингов вернул некорректный ответ") from None
    if not isinstance(response, dict):
        raise RuntimeError("сервер эмбеддингов вернул некорректный ответ")
    if "model" in body and response.get("model", body["model"]) != body["model"]:
        raise RuntimeError("сервер эмбеддингов вернул другую модель")
    # ответ должен содержать ровно один вектор на вход с индексами 0..n-1:
    # иначе zip() ниже молча теряет чанки, а сохранённый mtime пропустит файл в следующий раз
    try:
        data = response["data"]
        if not isinstance(data, list) or any(
            not isinstance(d, dict) or type(d.get("index")) is not int for d in data
        ):
            raise TypeError
        ordered = sorted(data, key=lambda d: d["index"])
        if [d["index"] for d in ordered] != list(range(len(texts))):
            raise RuntimeError(
                f"сервер эмбеддингов вернул {len(data)} векторов на {len(texts)} входов"
            )
        with np.errstate(over="ignore", invalid="ignore"):
            v = np.array([d["embedding"] for d in ordered], dtype=np.float32)
        if v.ndim != 2:
            raise TypeError
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        raise RuntimeError("сервер эмбеддингов вернул некорректный ответ") from None
    # переполнение нормы (inf) ловим проверкой ниже; предупреждение numpy гасим errstate
    with np.errstate(over="ignore", invalid="ignore"):
        norms = np.linalg.norm(v, axis=1)
    # норму проверяем ДО деления: нулевая, переполненная (inf) или денормальная норма
    # отвергается сразу — деление на них дало бы NaN/нулевой вектор или предупреждение
    if (
        not np.all(np.isfinite(v))
        or np.any(norms == 0)
        or np.any(~np.isfinite(norms))
        or np.any(norms < np.finfo(np.float32).tiny)
    ):
        raise RuntimeError("сервер эмбеддингов вернул нулевой или некорректный вектор")
    out = v / norms[:, None]
    if not np.all(np.isfinite(out)) or np.any(np.linalg.norm(out, axis=1) == 0):
        raise RuntimeError("сервер эмбеддингов вернул нулевой или некорректный вектор")
    return out


def model_id(profile=None):
    """Модель профиля или свежий GET /models для этой операции."""
    profile = profile if profile is not None else _env_default_provider("embed")
    return profile.get("model") or _probe_model(profile)


def _pin_embed(profile: dict) -> dict:
    if profile["model"]:
        return profile
    return {**profile, "model": model_id(profile)}


def embed_prefix(kind: str) -> str:
    return "task: code retrieval | " if kind == "code" else "task: search result | "


def _project_index_prefix(cfg: dict) -> str:
    key = os.path.realpath(cfg["root"]) + "\0" + cfg["id"]
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def _index_key(cfg: dict, profile: dict) -> str:
    """Префикс проекта позволяет найти его индекс без запроса к старому провайдеру."""
    key = profile["id"] + "\0" + _pin_embed(profile)["model"]
    return f"{_project_index_prefix(cfg)}-{hashlib.sha1(key.encode()).hexdigest()[:12]}"


def db_path(cfg: dict, profile: dict | None = None) -> Path:
    # id в ключе: разные проекты с одним root (напр. код и wiki) получают свои индексы;
    # профиль эмбеддингов + его модель — смена профиля даёт новый индекс, старый остаётся.
    # profile — уже разрешённый профиль: писатель передаёт свой, чтобы ключ и запросы
    # не разъехались при параллельной правке cfg["models"].
    if override := cfg.get("_db_override"):
        # внутренняя сборка reindex: путь очередного уникального файла, выше
        # указателя (db_for/_index_lock/progress_path идут через db_path)
        return Path(override)
    pointer = cfg.get("db")
    if pointer and "db_model" not in cfg:  # существующие указатели без метки модели
        return Path(pointer)
    ep = _pin_embed(profile if profile is not None else provider_for(cfg, "embed"))
    if pointer and cfg["db_model"] == ep["model"]:
        return Path(pointer)
    return cache_dir() / (_index_key(cfg, ep) + ".db")


def db_for(
    cfg: dict, readonly: bool = False, profile: dict | None = None
) -> sqlite3.Connection | None:
    """readonly=True — индекс открывается только для чтения (mode=ro); нет файла — None.
    profile — уже разрешённый профиль эмбеддингов (см. db_path)."""
    path = db_path(cfg, profile)
    if readonly:
        if not path.exists():
            return None
        # mode=ro (без immutable): скоординированное read-соединение видит committed-данные
        # параллельного писателя; сам ничего не пишет (main-DB не меняется).
        return sqlite3.connect(
            path.as_uri() + "?mode=ro",
            uri=True,
            timeout=60,
            check_same_thread=False,
        )
    _ensure_cache_dir()
    db = sqlite3.connect(path, timeout=60, check_same_thread=False)
    try:
        db.execute("pragma journal_mode=wal")
        db.executescript(
            """
            create table if not exists meta(k text primary key, v text);
            create table if not exists files(path text primary key, kind text, mtime real);
            create table if not exists chunks(path text, kind text, l1 int, l2 int,
                                              head text, body text, vec blob);
            create index if not exists chunks_path on chunks(path);
            create virtual table if not exists fts_code using fts5(text, tokenize='porter unicode61');
            create virtual table if not exists fts_text using fts5(text, tokenize='unicode61 remove_diacritics 2');
        """
        )
        # проверка версии и зачистка — один write-transaction (BEGIN IMMEDIATE берёт
        # write-lock сразу): иначе два процесса могут оба увидеть старую схему и затереть
        # свежие строки друг друга
        db.execute("begin immediate")
        if db.execute("select v from meta where k='schema'").fetchone() != (
            str(SCHEMA),
        ):
            for t in ("files", "chunks", "fts_code", "fts_text"):
                db.execute(f"delete from {t}")
            db.execute(
                "insert or replace into meta values('schema', ?)", (str(SCHEMA),)
            )
        db.execute("insert or replace into meta values('root', ?)", (cfg["root"],))
        db.commit()
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            db.rollback()
        db.close()
        raise
    return db


def _readonly_db(cfg: dict) -> sqlite3.Connection | None:
    """Записи и графы читают готовый индекс без профиля эмбеддингов."""
    pointer = cfg.get("db")
    path = Path(pointer) if pointer else None
    if path is None or not path.is_file():
        candidates = cache_dir().glob(f"{_project_index_prefix(cfg)}-????????????.db")
        path = max(
            (p for p in candidates if p.is_file()),
            key=lambda p: (p.stat().st_mtime_ns, p.name),
            default=None,
        )
    if path is None:
        return None
    return db_for({"_db_override": str(path.absolute())}, readonly=True)


def fts_row(kind: str, path: str, head: str, body: str) -> str:
    if kind == "code":
        return f"{path}\n{body}\n{split_camel(body)}"
    return f"{path}\n{head}\n{body}"


def drop_path(db, path: str) -> None:
    for fts in ("fts_code", "fts_text"):
        db.execute(
            f"delete from {fts} where rowid in (select rowid from chunks where path=?)",
            (path,),
        )
    db.execute("delete from chunks where path=?", (path,))


def _bump_generation(db) -> None:
    """generation растёт в той же транзакции, что и commit файла: любой закоммиченный
    сдвиг инвалидирует кэш матрицы (Index.matrix) даже при частичном update."""
    row = db.execute("select v from meta where k='generation'").fetchone()
    gen = int(row[0]) + 1 if row else 1
    db.execute("insert or replace into meta values('generation', ?)", (str(gen),))


def changes(cfg: dict, db) -> tuple[list[str], set[str], dict]:
    """(изменённые/новые, удалённые, path -> (kind, mtime)) по сравнению с таблицей files."""
    known = {p: (k, m) for p, k, m in db.execute("select path, kind, mtime from files")}
    root = cfg["root"]
    current = {}
    for f, kind in list_files(cfg):
        try:
            m = os.path.getmtime(os.path.join(root, f))
        except (
            FileNotFoundError
        ):  # исчез между обходом и stat: пропуск, не падение всего update
            continue
        current[f] = (kind, m)
    return (
        [f for f, v in current.items() if known.get(f) != v],
        known.keys() - current.keys(),
        current,
    )


def progress_path(cfg: dict, profile: dict | None = None) -> Path:
    return Path(str(db_path(cfg, profile)) + ".progress.json")


def _write_progress(cfg: dict, state: dict, profile: dict | None = None) -> None:
    """Атомарная публикация прогресса в <db>.progress.json (done/total/error/updated)."""
    path = progress_path(cfg, profile)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as h:
            json.dump({**state, "updated": time.time()}, h, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def _read_progress(cfg: dict, profile: dict | None = None) -> dict:
    """{done,total,error,updated} из прогресс-файла; нет/битый файл — нули/None."""
    p = progress_path(cfg, profile)
    try:
        if not p.exists():
            return {"done": 0, "total": 0, "error": None, "updated": None}
        d = json.loads(p.read_text(encoding="utf-8"))
        upd = d.get("updated")
        return {
            "done": int(d.get("done") or 0),
            "total": int(d.get("total") or 0),
            "error": d.get("error"),
            "updated": upd if isinstance(upd, (int, float)) else None,
        }
    except (OSError, ValueError, TypeError):
        return {"done": 0, "total": 0, "error": None, "updated": None}


def update(
    cfg: dict, progress: dict | None = None, log=lambda *a: None, profile=None
) -> tuple[int, int, int]:
    # профиль один на весь update: ключ БД, lock, прогресс и запросы — один профиль,
    # иначе параллельная правка cfg["models"] смешала бы модель векторов и ключа.
    # profile — уже разрешённый вызывающим (staged reindex): не перечитываем стор,
    # чтобы сборка шла от пойманного в начале объекта, а не от изменившегося файла
    ep = _pin_embed(profile if profile is not None else provider_for(cfg, "embed"))
    with _index_lock(
        cfg, ep
    ):  # сериализация: discovery → commit не переплетается с другим писателем
        db = db_for(cfg, profile=ep)
        state = {"done": 0, "total": 0, "error": None}

        def pub():  # прогресс вспомогателен: сбой записи не должен ронять индексацию
            with contextlib.suppress(OSError):
                _write_progress(cfg, state, ep)

        try:
            pub()  # старт: фиксируем idle-состояние, затирая stale-файл прошлого писателя
            changed, gone, current = changes(cfg, db)  # сбой обхода бросает ДО удалений
            for f in gone:
                drop_path(db, f)
                db.execute("delete from files where path=?", (f,))
                _bump_generation(db)
                db.commit()  # per-file commit и для удалений
            state["total"] = len(changed)
            if progress is not None:
                progress.update(done=0, total=len(changed))
            pub()
            n = 0
            root = cfg["root"]
            root_real = os.path.realpath(root)
            for k, f in enumerate(changed, 1):
                kind = current[f][0]
                p = os.path.join(root, f)
                if _escapes(root_real, p):
                    continue  # симлинк за пределы корня появился после обхода
                try:
                    with open(p, encoding="utf-8", errors="replace") as fh:
                        parts = chunks_for(kind, fh.read())
                except FileNotFoundError:  # исчез между обходом и чтением
                    continue
                prefix = embed_prefix(kind)
                rows = []
                for i in range(0, len(parts), BATCH):
                    part = parts[i : i + BATCH]
                    vecs = embed(
                        [
                            prefix + f"title: {head or f} | text: {body}"
                            for _, _, head, body in part
                        ],
                        ep,
                    )
                    if len(vecs) != len(
                        part
                    ):  # молча потерянные чанки + сохранённый mtime = дыра
                        raise RuntimeError(
                            f"embed вернул {len(vecs)} векторов на {len(part)} чанков"
                        )
                    rows += [
                        (f, kind, a, b, head, body, v.tobytes())
                        for (a, b, head, body), v in zip(part, vecs)
                    ]
                drop_path(db, f)
                for row in rows:
                    rowid = db.execute(
                        "insert into chunks values(?,?,?,?,?,?,?)", row
                    ).lastrowid
                    db.execute(
                        f"insert into {('fts_code' if kind == 'code' else 'fts_text')}(rowid, text) values(?, ?)",
                        (rowid, fts_row(kind, row[0], row[4], row[5])),
                    )
                db.execute(
                    "insert or replace into files values(?,?,?)",
                    (f, kind, current[f][1]),
                )
                _bump_generation(db)  # с commit'ом файла: инвалидирует кэш матрицы
                db.commit()
                n += len(rows)
                state["done"] = k
                if progress is not None:
                    progress["done"] = k
                pub()
                log(f"{k}/{len(changed)} файлов")
            # generation больше не растёт одним финальным bump — росла на каждый commit
            db.execute(
                "insert or replace into meta values('updated', ?)", (str(time.time()),)
            )
            db.commit()
            state.update(done=0, total=0, error=None)  # простаивает
            pub()
            return len(changed), len(gone), n
        except BaseException as e:
            db.rollback()  # не дописывать половину файла при ошибке (embed/DB)
            # str(KeyboardInterrupt) == '' — панель должна видеть «interrupted», а не пустоту
            state.update(
                done=0,
                total=0,
                error="interrupted" if isinstance(e, KeyboardInterrupt) else str(e),
            )  # не «активен навсегда»
            pub()
            raise
        finally:
            db.close()


# --- поиск: вектор + FTS, слияние видов, реранк, вывод (адаптировано из textsearch/codesearch) ---


def rerank(query: str, docs: list[str], profile=None, *, transfers=None):
    """Порядок индексов docs по релевантности или None (выключен/битый ответ — молча)."""
    if not docs:
        return None
    profile = profile if profile is not None else _env_default_provider("rerank")
    url = profile["url"]
    if url in ("", "0"):
        return None
    body = {"query": query, "documents": docs}
    if model := profile.get("model"):
        body["model"] = model
    try:
        headers = {"content-type": "application/json", **_provider_headers(profile)}
        req = urllib.request.Request(url, json.dumps(body).encode(), headers)
        if transfers is not None:
            transfers["rerank"] = {
                "url": _public_provider_url(url),
                "model": model or "",
                "query": query,
                "snippets": docs,
            }
        with _provider_open(req, timeout=profile.get("timeout") or 10) as r:
            results = json.load(r)["results"]
        scores = [x["relevance_score"] for x in results]
        order = [
            x["index"] for x in sorted(results, key=lambda x: -x["relevance_score"])
        ]
    except (
        OSError,
        http.client.HTTPException,
        RuntimeError,
        OverflowError,
        KeyError,
        TypeError,
        ValueError,
    ):
        return None
    # score — настоящее число: bool отвергаем (подвид int), int конечен всегда, а float
    # обязан быть конечным — NaN/Inf дают бессмысленный порядок (math.isfinite на huge int бросает OverflowError)
    if any(
        isinstance(s, bool)
        or not isinstance(s, (int, float))
        or (isinstance(s, float) and not math.isfinite(s))
        for s in scores
    ):
        return None
    if any(type(i) is not int for i in order) or sorted(order) != list(
        range(len(docs))
    ):
        return None
    return order


class Index:
    """Поиск по одному проекту: своё соединение, кэш матрицы, фоновый refresh."""

    def __init__(self, cfg: dict, readonly: bool = False, *, profile=None):
        self.cfg = cfg
        self.embed_profile = _pin_embed(
            profile if profile is not None else provider_for(cfg, "embed")
        )
        self.db = db_for(cfg, readonly=readonly, profile=self.embed_profile)
        self.progress = {"done": 0, "total": 0}
        self.error = None
        self.lock = threading.Lock()
        self.thread = None
        self.sig = None
        self.cache = None

    def refresh(self, wait_limit=20):
        if self.thread and self.thread.is_alive():
            return
        changed, gone, _ = changes(self.cfg, self.db)
        if not changed and not gone:
            return
        if len(changed) <= wait_limit:
            self._run()
        else:
            self.progress.update(done=0, total=len(changed))
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def _run(self):
        with self.lock:
            try:
                self.error = None
                update(self.cfg, self.progress, profile=self.embed_profile)
            except (EmbedDown, RuntimeError) as e:
                self.error = str(e)
            finally:
                self.progress["total"] = 0

    def matrix(self):
        """(rows, mat): rows = (path,kind,l1,l2,head,body), кэш по generation из meta."""
        row = self.db.execute("select v from meta where k='generation'").fetchone()
        gen = int(row[0]) if row else 0
        if gen != self.sig:
            rows = self.db.execute(
                "select rowid, path, kind, l1, l2, head, body, vec from chunks"
            ).fetchall()
            mat = (
                np.frombuffer(b"".join(r[7] for r in rows), dtype=np.float32).reshape(
                    len(rows), -1
                )
                if rows
                else np.zeros((0, 768), np.float32)
            )
            self.pos = {r[0]: i for i, r in enumerate(rows)}
            self.cache, self.sig = ([r[1:7] for r in rows], mat), gen
        return self.cache

    def _rrf(self, kind, rows, order, query, path=""):
        """RRF вида (позиция матрицы -> вес): топ-POOL векторов вида + лексика bm25.
        path-фильтр применяется ДО пула/лимита, чтобы файл в path нашёлся и вне топ-POOL."""
        fused, r = {}, 0
        for i in order:
            i = int(i)
            if rows[i][1] != kind:
                continue
            if path and path not in rows[i][0]:
                continue
            r += 1
            if r > POOL:
                break
            fused[i] = 1 / (RRF_K + r)
        table = "fts_code" if kind == "code" else "fts_text"
        q = fts_query_code(query) if kind == "code" else fts_query_text(query)
        if q:
            # отсекаем по виду ДО order by bm25 / limit: text и wiki делят fts_text,
            # иначе wiki-хиты вытеснили бы лексический буст text (и наоборот)
            sub = "select rowid from chunks where kind=?"
            params = [q, kind]
            if path:
                sub += " and instr(path, ?) > 0"
                params.append(path)
            sql = (
                f"select rowid from {table} where {table} match ?"
                f" and rowid in ({sub}) order by bm25({table}) limit ?"
            )
            params.append(POOL)
            matched = self.db.execute(sql, params).fetchall()
            for rank, (rowid,) in enumerate(matched, 1):
                i = self.pos.get(rowid)
                if i is not None:
                    fused[i] = fused.get(i, 0) + FTS_WEIGHT / (RRF_K + rank)
        return fused

    def search(self, query, k=8, kind="auto", path="", refresh=True, transfers=None):
        if (
            self.db is None
        ):  # индекс ещё не создан (режим readonly) — пустой ответ без записи
            return ["Индекс ещё не создан: project-search index."], []
        if refresh:  # False у JSON API: GET не должен ничего обновлять и писать
            self.refresh()
        # read-snapshot: matrix и FTS читают одно committed состояние (WAL) на одном соединении
        self.db.execute("begin")
        try:
            return self._search(query, k, kind, path, transfers)
        finally:
            self.db.execute("commit")

    def _search(self, query, k, kind, path, transfers):
        rows, mat = self.matrix()
        notes = []
        if self.progress["total"]:
            notes.append(
                f"Индексация идёт: {self.progress['done']}/{self.progress['total']} файлов, "
                "результаты могут быть неполными."
            )
        if self.error:
            notes.append(self.error)
        if not rows:
            return notes, []
        prefix = embed_prefix(kind) if kind != "auto" else "task: search result | "
        ep = self.embed_profile
        embed_query = f"{prefix}query: {query}"
        if transfers is not None:
            transfers["embed"] = {
                "url": _public_provider_url(ep["url"]),
                "model": ep["model"],
                "query": embed_query,
            }
        scores = mat @ embed([embed_query], ep)[0]
        order = np.argsort(-scores)
        in_rows = {r[1] for r in rows}
        kinds = [kind] if kind != "auto" else [x for x in KINDS if x in in_rows]
        fused = {}
        for ckind in kinds:  # auto: суммы RRF всех present-видов, явный — только свой
            for i, v in self._rrf(ckind, rows, order, query, path).items():
                fused[i] = fused.get(i, 0) + v
        if not fused:
            return notes, []
        ranked = sorted(fused, key=fused.get, reverse=True)
        ranked = [i for i in ranked if not path or path in rows[i][0]]
        top = ranked[:RERANK_N]
        # профиль None = реранкер выключен: вызов пропускаем целиком, query/docs
        # не должны уезжать никуда (иначе rerank(None) ушёл бы в env-эндпоинт)
        rp = provider_for(self.cfg, "rerank")
        if rp is not None:
            snippets = [
                f"{rows[i][4] or rows[i][0]}\n{rows[i][5][:RERANK_CHARS]}" for i in top
            ]
            new = rerank(query, snippets, rp, transfers=transfers)
            if new is not None:
                ranked = [top[j] for j in new] + ranked[RERANK_N:]
        hits, per = [], {}
        for i in ranked:
            if len(hits) >= k:
                break
            key = (rows[i][0], rows[i][4])  # у кода head "" → кап на файл
            if per.get(key, 0) >= PER_SECTION:
                continue
            per[key] = per.get(key, 0) + 1
            p, ckind, l1, l2, head, body = rows[i]
            hits.append((float(scores[i]), ckind, p, l1, l2, head, body))
        return notes, hits


def fmt(notes: list[str], hits: list[tuple]) -> str:
    out = [
        f"{p}:{a}-{b}  [{kind}]"
        + (f"  [{head}]" if head else "")
        + f"  score {s:.3f}\n{body[:SNIPPET]}"
        for s, kind, p, a, b, head, body in hits
    ]
    return "\n\n".join(notes + out) or "Ничего не найдено."


# --- статистика и JSON API для панели (только loopback) ---


def stats(cfg: dict) -> dict:
    """Состояние проекта только для чтения: индекс не создаёт и не меняет;
    сбои обхода/эмбеддингов/БД — в error, исключений не бросает никогда."""
    s = {
        "id": cfg.get("id", ""),
        "root": cfg.get("root", ""),
        "db": None,
        "size_mb": 0,
        "files": {"total": 0, "indexed": 0, "by_kind": {}},
        "chunks": {},
        "updated": None,
        "stale": {"changed": 0, "gone": 0},
        "indexing": {"done": 0, "total": 0},
        "models": {"embed": None, "rerank": None},  # id профилей, без секретов
        "error": None,
    }
    try:
        ep = provider_for(cfg, "embed")
        s["models"]["embed"] = ep["id"]
        rp = provider_for(cfg, "rerank")
        s["models"]["rerank"] = rp["id"] if rp else None
        s["files"]["total"] = len(list_files(cfg))
        ep = _pin_embed(ep)
        db = db_for(cfg, readonly=True, profile=ep)
        if db is None:
            return s  # индекса ещё нет — нули и db=None, файл не создаём
        p = db_path(cfg, ep)
        s["db"] = str(p)
        try:
            s["files"]["indexed"] = db.execute("select count(*) from files").fetchone()[
                0
            ]
            s["files"]["by_kind"] = dict(
                db.execute("select kind, count(*) from files group by kind")
            )
            s["chunks"] = dict(
                db.execute("select kind, count(*) from chunks group by kind")
            )
            upd = db.execute("select v from meta where k='updated'").fetchone()
            if upd:
                s["updated"] = float(upd[0])
            changed, gone, _ = changes(cfg, db)
            s["stale"] = {"changed": len(changed), "gone": len(gone)}
        finally:
            db.close()
        s["size_mb"] = round(os.path.getsize(p) / 2**20, 2)
        prog = _read_progress(cfg, ep)  # прогресс/ошибка CLI-писателя из прогресс-файла
        done, total = prog["done"], prog["total"]
        if total and prog["updated"] and time.time() - prog["updated"] > STALE_PROGRESS:
            done = total = (
                0  # прерванный писатель: active-файл старше порога простаивает
            )
        s["indexing"] = {"done": done, "total": total}
        s["error"] = prog["error"]
    except Exception as e:  # best-effort: один битый проект не роняет /api/projects
        s["error"] = str(e)
    return s


def all_stats() -> list[dict]:
    return [stats(cfg) for cfg in load_registry().values()]


def hits_json(notes: list[str], hits: list[tuple]) -> dict:
    return {
        "notes": notes,
        "hits": [
            {
                "score": score,
                "kind": kind,
                "path": path,
                "l1": l1,
                "l2": l2,
                "head": head,
                "snippet": body[:SNIPPET],
            }
            for score, kind, path, l1, l2, head, body in hits
        ],
    }


def records_page(
    cfg: dict,
    *,
    kind: str = "",
    path: str = "",
    q: str = "",
    offset: int = 0,
    limit: int = 50,
) -> dict | None:
    if kind not in ("", *KINDS):
        raise ValueError(f"неизвестный вид: {kind}")
    offset, limit = max(0, int(offset)), min(200, max(1, int(limit)))
    db = _readonly_db(cfg)
    if db is None:
        return None
    with contextlib.closing(db):
        where, args = [], []
        if kind:
            where.append("kind = ?")
            args.append(kind)
        if path:
            where.append("path like ?")
            args.append(f"%{path}%")
        if q:
            db.create_function("cf", 1, str.casefold, deterministic=True)
            where.append("(instr(cf(head), cf(?)) > 0 or instr(cf(body), cf(?)) > 0)")
            args.extend((q, q))
        clause = (" where " + " and ".join(where)) if where else ""
        db.execute("begin")  # total и страница из одного снимка индекса
        total = db.execute(f"select count(*) from chunks{clause}", args).fetchone()[0]
        rows = []
        if offset < total:
            rows = db.execute(
                f"select path, kind, l1, l2, head, body from chunks{clause}"
                " order by path, l1 limit ? offset ?",
                [*args, limit, offset],
            ).fetchall()
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "records": [
            {"path": p, "kind": k, "l1": a, "l2": b, "head": h, "snippet": body[:400]}
            for p, k, a, b, h, body in rows
        ],
    }


_WIKI_LINK = re.compile(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]")
_MD_LINK = re.compile(r"\]\(([^)\s]+\.md)(?:#[^)]*)?\)")

# shortcut: шаблоны распознают распространённые формы, полный синтаксис потребует парсеров языков.
_JS_IMPORTS = (
    re.compile(r"""\brequire\(\s*['"]([^'"\n]+)['"]\s*\)""", re.MULTILINE),
    re.compile(r"""\bimport\s+[\w$*,{}\s]+\bfrom\s+['"]([^'"\n]+)['"]""", re.MULTILINE),
)
CODE_IMPORTS = {
    ".py": (
        re.compile(r"^[ \t]*import[ \t]+([\w.]+)", re.MULTILINE),
        re.compile(r"^[ \t]*from[ \t]+([\w.]+)[ \t]+import\b", re.MULTILINE),
    ),
    ".js": _JS_IMPORTS,
    ".ts": _JS_IMPORTS,
    ".vue": _JS_IMPORTS,
    ".php": (
        re.compile(
            r"""\b(?:require|include)(?:_once)?\s*\(?\s*['"]([^'"\n]+)['"]""",
            re.MULTILINE,
        ),
        re.compile(r"(?:^|[;{]|<\?php)\s*use\s+([\w\\]+)", re.MULTILINE),
    ),
    ".go": (
        re.compile(
            r'^[ \t]*(?:import[ \t]+(?:(?:\w+|\.)[ \t]+)?)?"([^"\n]+)"', re.MULTILINE
        ),
    ),
}

ENTITY_WORD = re.compile(r"[А-ЯЁA-Z][а-яёa-z]+")
ENTITY_LOWER = re.compile(r"(?<![А-ЯЁа-яёA-Za-z])[а-яё]+")
# «ов»/«ев» оставляем в основе фамилии: Петров и Петрова дают один ключ.
ENTITY_ENDINGS = sorted(
    "а я у ю ы и е ой ей ом ем ою ею ам ям ами ями ах ях".split(),
    key=len,
    reverse=True,
)
SENT_END = '.!?…—–-«"(:'
MIN_MENTIONS = 4
MIN_EDGE = 2
MAX_NODES = 90


def _graph_files(db) -> dict[str, str]:
    return dict(db.execute("select path, kind from files"))


def _graph_suffixes(files):
    suffixes = {}
    for path in files:
        suffix = path
        while suffix:
            suffixes[suffix] = None if suffix in suffixes else path
            suffix = suffix.partition("/")[2]
    return suffixes


def _resolve_md(target, src, files, suffixes):
    target = target.strip().replace("\\", "/").lstrip("/").removesuffix(".md")
    if not target:
        return None
    candidate = (
        target if "/" in target else posixpath.join(posixpath.dirname(src), target)
    )
    candidate = posixpath.normpath(candidate) + ".md"
    if candidate in files:
        return candidate
    return suffixes.get(target + ".md")


def _limit_graph(pair, files) -> tuple[list[dict], list[dict]]:
    degree = {}
    for (source, target), weight in pair.items():
        degree[source] = degree.get(source, 0) + weight
        degree[target] = degree.get(target, 0) + weight
    keep = set(sorted(degree, key=lambda path: (-degree[path], path))[:300])
    ranked = sorted(pair.items(), key=lambda item: (-item[1], item[0]))
    edges = [
        {"source": source, "target": target, "weight": weight}
        for (source, target), weight in ranked
        if source in keep and target in keep
    ][:2000]
    nodes = [
        {
            "id": path,
            "label": posixpath.splitext(posixpath.basename(path))[0],
            "file": path,
            "kind": files[path],
        }
        for path in sorted(keep)
    ]
    return nodes, edges


def _graph_chunks(db, path):
    rows = db.execute(
        "select l1, l2, body from chunks where path=? and l1 > 0 order by l1, l2",
        (path,),
    )
    previous, end, truncated = [], 0, False
    for first, last, body in rows:
        lines = body.split("\n")
        covered = 0
        if first <= end:
            # .strip() при индексации убирает крайние пустые строки; сверяем текст перекрытия.
            # shortcut: одинаковый текст у обрезанных границ неоднозначен без точных позиций.
            overlap = end - first + 1
            tail = [line.strip() for line in previous[-overlap:]]
            prefix = [line.strip() for line in lines[:overlap]]
            if truncated and overlap == 1 and prefix[0].startswith(tail[-1]):
                covered = len(tail[-1])
            else:
                shared = min(len(tail), len(prefix))
                while shared and tail[-shared:] != prefix[:shared]:
                    shared -= 1
                covered = len("\n".join(lines[:shared]))
        yield body, covered
        previous, end, truncated = lines, last, len(body) == MAX_CHARS


def _wiki_graph(db, files: dict[str, str]) -> tuple[list[dict], list[dict]]:
    markdown = {path: kind for path, kind in files.items() if path.endswith(".md")}
    suffixes = _graph_suffixes(markdown)
    pair = {}
    for src in markdown:
        for body, covered in _graph_chunks(db, src):
            for match in chain(_WIKI_LINK.finditer(body), _MD_LINK.finditer(body)):
                if match.end() <= covered:
                    continue
                dst = _resolve_md(match[1], src, markdown, suffixes)
                if dst and dst != src:
                    pair[src, dst] = pair.get((src, dst), 0) + 1
    return _limit_graph(pair, markdown)


def _resolve_code(spec, src, files, suffixes):
    if not spec:
        return None
    if spec.startswith(("./", "../")):
        path = posixpath.normpath(posixpath.join(posixpath.dirname(src), spec))
        candidates = (
            path,
            path + ".py",
            path + ".js",
            path + ".ts",
            path + ".vue",
            path + "index.js",
            path + "/index.js",
        )
        matches = [candidate for candidate in candidates if candidate in files]
    else:
        ext = posixpath.splitext(src)[1]
        if ext == ".py":
            candidates = (spec.replace(".", "/") + ext,)
        elif ext == ".php":
            path = spec.replace("\\", "/").lstrip("/")
            candidates = (path.removesuffix(ext) + ext,)
        elif ext == ".go":
            candidates = (spec + ext,)
        else:
            candidates = (spec, spec + ext)
        matches = [
            suffixes[candidate]
            for candidate in candidates
            if suffixes.get(candidate) is not None
        ]
    return matches[0] if len(matches) == 1 else None


def _code_graph(db, files: dict[str, str]) -> tuple[list[dict], list[dict]]:
    suffixes = _graph_suffixes(files)
    pair = {}
    for src in files:
        patterns = CODE_IMPORTS.get(posixpath.splitext(src)[1])
        if patterns is None:
            continue
        for body, covered in _graph_chunks(db, src):
            matches = chain.from_iterable(
                pattern.finditer(body) for pattern in patterns
            )
            for match in matches:
                if match.end() <= covered:
                    continue
                dst = _resolve_code(match[1], src, files, suffixes)
                if dst is not None:
                    pair[src, dst] = pair.get((src, dst), 0) + 1
    return _limit_graph(pair, files)


def _entity_key(word):
    word = word.lower().replace("ё", "е")
    for ending in ENTITY_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 2:
            return word[: -len(ending)]
    return word


def _entity_scan(body):
    forms, mid, low = defaultdict(Counter), Counter(), Counter()
    for line in body.splitlines():
        for match in ENTITY_WORD.finditer(line):
            word = match[0]
            key = _entity_key(word)
            forms[key][word] += 1
            before = line[: match.start()].rstrip()
            if before and before[-1] not in SENT_END:
                mid[key] += 1
        low.update(_entity_key(word) for word in ENTITY_LOWER.findall(line))
    return forms, mid, low


def _entity_label(forms, key):
    ranked = forms.most_common()
    return next((word for word, _ in ranked if word.lower() == key), ranked[0][0])


def _entity_graph(db, files: dict[str, str]) -> tuple[list[dict], list[dict]]:
    forms, mid, low = defaultdict(Counter), Counter(), Counter()
    blocks = []
    for path, body in db.execute(
        "select path, body from chunks where kind in ('text', 'wiki')"
    ):
        if path not in files:
            continue
        found, block_mid, block_low = _entity_scan(body)
        mid.update(block_mid)
        low.update(block_low)
        counts = {}
        for key, variants in found.items():
            forms[key].update(variants)
            counts[key] = sum(variants.values())
        blocks.append((path, counts))

    total = {key: sum(variants.values()) for key, variants in forms.items()}
    names = sorted(
        (
            key
            for key, count in total.items()
            if count >= MIN_MENTIONS and (mid[key] > max(low[key], 1) or low[key] == 0)
        ),
        key=lambda key: (-total[key], key),
    )[:MAX_NODES]
    keep = set(names)
    mention_file, pairs = defaultdict(Counter), Counter()
    for path, counts in blocks:
        here = sorted(keep.intersection(counts))
        for key in here:
            mention_file[key][path] += counts[key]
        pairs.update(combinations(here, 2))

    nodes = [
        {
            "id": key,
            "label": _entity_label(forms[key], key),
            "file": max(mention_file[key], key=mention_file[key].get),
            "kind": "text",
        }
        for key in names
    ]
    ranked = sorted(pairs.items(), key=lambda item: (-item[1], item[0]))
    edges = [
        {"source": source, "target": target, "weight": weight}
        for (source, target), weight in ranked
        if weight >= MIN_EDGE
    ][:2000]
    return nodes, edges


def graph(cfg: dict | None, type: str = "wiki") -> dict:
    empty = {"type": type, "nodes": [], "edges": []}
    if cfg is None:
        return empty
    if type == "wiki":
        build = _wiki_graph
    elif type == "code":
        build = _code_graph
    elif type == "text":
        build = _entity_graph
    else:
        return empty
    db = _readonly_db(cfg)
    if db is None:
        return empty
    with contextlib.closing(db):
        db.execute("begin")  # файлы и чанки из одного снимка индекса
        files = _graph_files(db)
        nodes, edges = build(db, files)
    return {"type": type, "nodes": nodes, "edges": edges}


def _assigned_profile(cfg: dict, kind: str) -> str | None:
    selected = (cfg.get("models") or {}).get(kind)
    if kind == "rerank" and selected in ("", "0"):
        return None
    return selected or f"local-{kind}"


def _assigned_models(cfg: dict) -> dict:
    rerank_id = _assigned_profile(cfg, "rerank")
    if (cfg.get("models") or {}).get("rerank") is None and provider_for(
        cfg, "rerank"
    ) is None:
        rerank_id = None
    return {"embed": _assigned_profile(cfg, "embed"), "rerank": rerank_id}


def _provider_key(profiles: dict, pid: str) -> str | None:
    if pid in profiles:
        return pid
    return next(
        (
            key
            for key, p in profiles.items()
            if isinstance(p, dict) and p.get("id") == pid
        ),
        None,
    )


def _projects_using(pid: str, registry: dict, profiles: dict) -> list[str]:
    ids, default_kinds = [pid], set()
    for kind in ("embed", "rerank"):
        default = _stored_default_provider(kind, profiles)
        if default is not None and pid in (f"local-{kind}", default["id"]):
            ids.extend((f"local-{kind}", default["id"]))
            default_kinds.add(kind)
    projects = []
    for project, cfg in registry.items():
        models = cfg.get("models") or {}
        embed, rerank_id = models.get("embed"), models.get("rerank")
        if (
            embed in ids
            or (not embed and "embed" in default_kinds)
            or (rerank_id not in ("", "0") and rerank_id in ids)
            or (rerank_id is None and "rerank" in default_kinds)
        ):
            projects.append(project)
    return sorted(projects)


def _provider_status(pid: str, profile, projects: list[str]) -> dict:
    if _profile_field_error(profile) is not None:
        return {
            "id": pid,
            "type": "",
            "url": "",
            "model": "",
            "timeout": 0,
            "available": False,
            "projects": projects,
            "error": "Некорректный профиль",
        }
    row = {key: profile[key] for key in ("id", "type", "model", "timeout")}
    row.update(
        url=_public_provider_url(profile["url"]), available=False, projects=projects
    )
    if profile["url"] in ("", "0"):
        row["error"] = "Отключён"
        return row
    try:
        _provider_headers(profile)
    except RuntimeError as e:
        row["error"] = str(e)
        return row
    try:
        if profile["type"] == "embed":
            _probe_model(profile, timeout=min(5, profile["timeout"]))
        elif (
            rerank("ping", ["ping"], {**profile, "timeout": min(5, profile["timeout"])})
            is None
        ):
            raise RuntimeError("rerank ping")
    except (Exception, SystemExit):
        row["error"] = "Провайдер не отвечает или вернул некорректный ответ"
    else:
        row["available"] = True
    return row


class _ApiHandler(BaseHTTPRequestHandler):
    def log_message(self, *a) -> None:  # тишина в консоли serve
        pass

    def _send(self, code: int, ctype: str, body: bytes, *, no_store=False) -> None:
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        if no_store:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200, *, no_store=False) -> None:
        self._send(
            code,
            "application/json; charset=utf-8",
            json.dumps(obj, ensure_ascii=False).encode("utf-8"),
            no_store=no_store,
        )

    def _cfg(self, qs: dict) -> dict:
        return resolve_project(qs.get("project", [""])[0] or None)

    def _project(self, pid) -> dict:
        if not isinstance(pid, str) or not pid.strip():
            raise SystemExit("Нужен id проекта")
        return resolve_project(pid)

    def _authorized_host(self) -> bool:
        # DNS-rebinding: принимаем только loopback-хост и наш порт, иначе 403 до диспатча
        host = self.headers.get("Host", "").strip()
        port = str(self.server.server_address[1])
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _static(self, name: str, ctype: str) -> None:
        f = Path(__file__).with_name(name)
        if not f.exists():
            self._json({"error": f"нет файла: {name}"}, 404)
            return
        self._send(200, ctype, f.read_bytes())

    def do_GET(self) -> None:
        if not self._authorized_host():
            self._json({"error": "недопустимый Host"}, 403)
            return
        hide_error_details = False
        try:
            u = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(
                u.query, keep_blank_values=u.path == "/api/graph"
            )
            hide_error_details = u.path in (
                "/api/providers",
                "/api/model",
                "/api/reindex",
                "/api/records",
                "/api/graph",
            ) or (u.path == "/api/search" and qs.get("preview") == ["1"])
            if u.path == "/":
                self._static("panel.html", "text/html; charset=utf-8")
            elif u.path == "/panel.js":
                self._static("panel.js", "text/javascript; charset=utf-8")
            elif u.path == "/api/projects":
                self._json({"projects": all_stats()})
            elif u.path == "/api/search":
                self._search(qs)
            elif u.path == "/api/records":
                cfg = self._project(qs.get("project", [""])[0])
                try:
                    offset = int(qs.get("offset", ["0"])[0])
                    limit = int(qs.get("limit", ["50"])[0])
                except ValueError:
                    self._json({"error": "offset и limit — целые числа"}, 400)
                    return
                try:
                    page = records_page(
                        cfg,
                        kind=qs.get("kind", [""])[0],
                        path=qs.get("path", [""])[0],
                        q=qs.get("q", [""])[0],
                        offset=offset,
                        limit=limit,
                    )
                except ValueError as e:
                    self._json({"error": str(e)}, 400)
                    return
                if page is None:
                    self._json({"error": "индекс не создан"}, 404)
                else:
                    self._json(page, no_store=True)
            elif u.path == "/api/graph":
                graph_type = qs.get("type", ["wiki"])[0]
                if graph_type not in KINDS:
                    self._json({"error": "неизвестный тип графа"}, 400)
                    return
                try:
                    cfg = self._project(qs.get("project", [""])[0])
                except SystemExit:
                    cfg = None
                self._json(graph(cfg, graph_type))
            elif u.path == "/api/providers":
                profiles, registry = load_providers(), load_registry()
                self._json(
                    {
                        "providers": [
                            _provider_status(
                                pid, profile, _projects_using(pid, registry, profiles)
                            )
                            for pid, profile in sorted(profiles.items())
                        ]
                    },
                    no_store=True,
                )
            elif u.path in ("/api/model", "/api/reindex"):
                cfg = self._project(qs.get("project", [""])[0])
                if u.path == "/api/model":
                    try:
                        provider_for(cfg, "embed", seed=False)
                        provider_for(cfg, "rerank", seed=False)
                        models = _assigned_models(cfg)
                    except RuntimeError:
                        self._json(
                            {"error": "Некорректное назначение профиля проекта"}, 400
                        )
                    else:
                        self._json(models, no_store=True)
                else:
                    with self.server.reindex_lock:
                        status = self._reindex_status(cfg["id"])
                    self._json(status, no_store=True)
            else:
                self._json({"error": f"нет пути: {u.path}"}, 404)
        except SystemExit as e:  # unknown project / не резолвится из cwd
            self._json({"error": str(e)}, 400)
        except Exception as e:  # EmbedDown, битый БД-файл — ответ, а не обрыв
            self._json({"error": "Ошибка API" if hide_error_details else str(e)}, 500)

    def _body(self) -> dict:
        lengths = self.headers.get_all("Content-Length", [])
        if (
            len(lengths) != 1
            or self.headers.get("Transfer-Encoding")
            or not re.fullmatch(r"[0-9]{1,10}", lengths[0])
        ):
            raise RuntimeError("Нужен Content-Length для JSON")
        size = int(lengths[0])
        if not 0 < size <= 65536:
            raise RuntimeError("Размер JSON должен быть от 1 до 65536 байт")
        self.connection.settimeout(5)
        try:
            raw = self.rfile.read(size)
        except TimeoutError:
            raise RuntimeError("Не удалось дочитать тело JSON") from None
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            raise RuntimeError("Некорректный JSON") from None
        if len(raw) != size or not isinstance(body, dict):
            raise RuntimeError("Ожидается объект JSON")
        return body

    def do_POST(self) -> None:
        if not self._authorized_host():
            self._json({"error": "недопустимый Host"}, 403)
            return
        if (
            len(self.headers.get_all("Content-Type", [])) != 1
            or self.headers.get_content_type() != "application/json"
        ):
            self._json({"error": "Нужен Content-Type: application/json"}, 415)
            return
        try:
            path = urllib.parse.urlparse(self.path).path
            if self.command == "POST" and path == "/api/providers":
                self._add_provider(self._body())
            elif self.command == "DELETE" and path.startswith("/api/providers/"):
                self._delete_provider(
                    urllib.parse.unquote(path.removeprefix("/api/providers/"))
                )
            elif self.command == "POST" and path == "/api/projects":
                self._create_project(self._body())
            elif self.command == "DELETE" and path.startswith("/api/projects/"):
                self._delete_project(
                    urllib.parse.unquote(path.removeprefix("/api/projects/"))
                )
            elif (self.command, path) in (
                ("PUT", "/api/model"),
                ("POST", "/api/reindex"),
            ):
                self._change_model(self._body())
            else:
                self._json({"error": "Нет такого пути"}, 404)
        except (RuntimeError, SystemExit) as e:
            self._json({"error": str(e)}, 400)
        except EmbedDown as e:
            self._json({"error": str(e)}, 502)
        except Exception:
            self._json({"error": "Ошибка API"}, 500)

    do_PUT = do_DELETE = do_POST

    def _create_project(self, body: dict) -> None:
        try:
            cfg = create_project(
                body.get("id", ""), body.get("root"), body.get("kinds")
            )
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except ProjectConflict as e:
            self._json({"error": str(e)}, 409)
        else:
            self._json({"project": cfg}, 201)

    def _delete_project(self, pid: str) -> None:
        try:
            with self.server.reindex_lock:
                if self.server.reindex_jobs.get(pid, {}).get("running"):
                    raise ProjectConflict("идёт индексация")
                deleted = remove_project(pid)
                self.server.reindex_jobs.pop(pid, None)
        except KeyError:
            self._json({"error": "проект не найден"}, 404)
        except ProjectConflict as e:
            self._json({"error": str(e)}, 409)
        else:
            self._json({"deleted": deleted})

    def _add_provider(self, body: dict) -> None:
        if "api_key_env" in body:
            raise RuntimeError("ключи задаются только через CLI/конфиг")
        for field in ("id", "type", "url", "model"):
            if not isinstance(body.get(field, ""), str):
                raise RuntimeError(f"Поле '{field}' должно быть строкой")
        timeout = body.get("timeout")
        if isinstance(timeout, float) and not math.isfinite(timeout):
            raise RuntimeError("Таймаут должен быть конечным числом")
        pid = body.get("id")
        try:
            add_provider(
                pid,
                body.get("type"),
                body.get("url"),
                body.get("model", ""),
                timeout=timeout,
            )
        except ProviderConflict as e:
            self._json({"error": str(e)}, 409)
        else:
            self._json({"id": pid}, 201)

    def _delete_provider(self, pid: str) -> None:
        try:
            remove_provider(pid)
        except ProviderNotFound:
            self._json({"error": "Провайдер не найден"}, 404)
        except ProviderConflict as e:
            self._json(
                {"error": "Провайдер используется проектами", "projects": e.projects},
                409,
            )
        else:
            self.send_response(204)
            self.end_headers()

    def _reindex_status(self, pid: str) -> dict:
        idle = {"running": False, "done": 0, "total": 0, "error": None}
        job = self.server.reindex_jobs.get(pid, idle).copy()
        return {key: job[key] for key in idle}

    def _change_model(self, body: dict) -> None:
        embed, rerank_id = body.get("embed"), body.get("rerank")
        for field in ("embed", "rerank"):
            if field in body and not isinstance(body[field], str):
                raise RuntimeError(f"Поле '{field}' должно быть строкой")
        requested = body.get("project")
        if self.command == "PUT" and embed is None:
            pid = self._project(requested)["id"]
            self._json(_assigned_models(set_project_models(pid, rerank=rerank_id)))
            return
        job = {"running": True, "done": 0, "total": 0, "error": None}
        with self.server.reindex_lock:
            cfg = self._project(requested)
            pid = cfg["id"]
            if self._reindex_status(pid)["running"]:
                self._json({"error": "Проект уже переиндексируется"}, 409)
                return
            if self.command == "POST":
                # Для панели переиндексация всегда строит новый файл.
                if embed is None:
                    embed = _assigned_profile(cfg, "embed")
                embed = embed or "local-embed"
                provider_for({"models": {"embed": embed}}, "embed")
                threading.Thread(
                    target=self._run_reindex, args=(cfg, embed, job), daemon=True
                ).start()
            self.server.reindex_jobs[pid] = job
        if self.command == "POST":
            self._json({"project": pid}, 202)
            return
        succeeded = False
        try:
            cfg = set_project_models(pid, embed=embed, rerank=rerank_id, progress=job)
            succeeded = True
        finally:
            with self.server.reindex_lock:
                job.update(
                    running=False,
                    error=None if succeeded else "Переиндексация не удалась",
                )
        self._json(_assigned_models(cfg))

    def _run_reindex(self, cfg: dict, embed: str, job: dict) -> None:
        error = None
        try:
            reindex_project(cfg["id"], embed=embed, progress=job, snapshot=cfg)
        except EmbedDown:
            error = "Сервер эмбеддингов не отвечает"
        except (Exception, SystemExit) as e:
            error = "Переиндексация не удалась"
            if isinstance(e, RuntimeError) and str(e) in (
                "профиль изменился во время сборки; повторите",
                "проект удалён во время сборки; повторите",
                "корень проекта изменился во время сборки; повторите",
                "настройки индекса изменились во время сборки; повторите",
            ):
                error = str(e)
        finally:
            with self.server.reindex_lock:
                job.update(running=False, error=error)

    def _search(self, qs: dict) -> None:
        if not (q := qs.get("q", [""])[0]):
            self._json({"error": "нужен параметр q"}, 400)
            return
        kind = qs.get("kind", [""])[0] or "auto"
        if kind not in ("auto", *KINDS):
            self._json(
                {
                    "error": f"неизвестный вид: {kind}. Допустимы: auto, {', '.join(KINDS)}"
                },
                400,
            )
            return
        cfg = self._cfg(qs)
        idx = Index(cfg, readonly=True)  # локальная переменная: API не хранит Index-ы
        transfers = {} if qs.get("preview") == ["1"] else None
        try:
            notes, hits = idx.search(
                q,
                kind=kind,
                path=qs.get("path", [""])[0],
                refresh=False,  # GET не запускает индексацию и не пишет в БД
                transfers=transfers,
            )
        finally:
            if idx.db is not None:
                idx.db.close()
        result = hits_json(notes, hits)
        if transfers is not None:
            result["transfers"] = transfers
        self._json(result, no_store=transfers is not None)


def make_server(port: int = 8765) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), _ApiHandler)
    server.reindex_jobs = {}
    server.reindex_lock = threading.Lock()
    return server


# --- CLI (адаптировано из textsearch/codesearch) ---


def status(cfg: dict) -> None:
    """Печатает состояние индекса, серверов и id активных профилей (без секретов).
    Сбой model lookup (нельзя вычислить имя индекса) — EmbedDown в конце
    (main: сообщение, rc 1); отсутствующий env-ключ модели — та же ветка:
    строка «эмбеддинги» + rc 1, не traceback. Падение ping при известной модели —
    только строка «эмбеддинги», rc 0. Реранкер печатается всегда.
    Открывает индекс только для чтения (mode=ro): не создаёт cache_dir, БД
    и providers.json."""
    down: EmbedDown | None = None
    db = None
    idx = files = kinds = when = stale = embs = "—"
    ep = provider_for(cfg, "embed")  # read-only: дефолт из стора либо env-fallback
    try:
        ep = _pin_embed(ep)
        db = db_for(cfg, readonly=True, profile=ep)  # нет файла -> None, без mkdir
    except EmbedDown as e:
        embs = f"{_redact_url(ep['url'])} — НЕ ОТВЕЧАЕТ, запусти сервер эмбеддингов"
        down = e
    except RuntimeError as e:
        # нет env-ключа: имя индекса не вычислить — строка + rc 1, не traceback
        embs = f"{_redact_url(ep['url'])} — {e} (профиль: {ep['id']})"
        down = EmbedDown(str(e))
    if db is not None:
        try:
            files_n, chunks_n = db.execute(
                "select (select count(*) from files), (select count(*) from chunks)"
            ).fetchone()
            upd = db.execute("select v from meta where k='updated'").fetchone()
            kinds_rows = db.execute(
                "select kind, count(distinct path), count(*) from chunks group by kind"
            ).fetchall()
            changed, gone, current = changes(cfg, db)
            path = db_path(cfg, ep)
            idx = f"{path} ({os.path.getsize(path) / 2**20:.0f} МБ)"
            files = f"{files_n} из {len(current)}, кусков {chunks_n}"
            kinds = (
                "; ".join(f"{k}: {f} файлов, {c} кусков" for k, f, c in kinds_rows)
                or "—"
            )
            when = (
                time.strftime("%Y-%m-%d %H:%M", time.localtime(float(upd[0])))
                if upd
                else "никогда"
            )
            stale = f"изменённых {len(changed)}, удалённых {len(gone)}"
        finally:
            db.close()
    if down is None:  # модель известна: ping; недоступен/мисконфиг -> строка, rc 0
        try:
            embed(["ping"], ep)
            embs = (
                f"{_redact_url(ep['url'])} ({ep['model']}) — работает "
                f"(профиль: {ep['id']})"
            )
        except EmbedDown:
            embs = (
                f"{_redact_url(ep['url'])} ({ep['model']}) — НЕ ОТВЕЧАЕТ, "
                f"запусти сервер эмбеддингов (профиль: {ep['id']})"
            )
        except RuntimeError as e:  # нет env-ключа и т.п.: строка, а не traceback
            embs = f"{_redact_url(ep['url'])} — {e} (профиль: {ep['id']})"
    rp = provider_for(cfg, "rerank")
    if rp is None:
        rr = "отключён"
        rurl = _redact_url(RERANK_URL) if RERANK_URL in ("", "0") else "—"
        rpid = "—"
    else:
        rurl, rpid = _redact_url(rp["url"]), rp["id"]
        rr = (
            "работает"
            if rerank("ping", ["ping"], rp) is not None
            else "НЕ ОТВЕЧАЕТ, запусти сервер реранкера"
        )
    print(
        f"проект:      {cfg['id']} — {cfg['root']}\n"
        f"индекс:      {idx}\n"
        f"файлов:      {files}\n"
        f"по видам:    {kinds}\n"
        f"обновлён:    {when}\n"
        f"устарело:    {stale}\n"
        f"эмбеддинги:  {embs}\n"
        f"реранкер:    {rurl} — {rr} (профиль: {rpid})"
    )
    if down is not None:
        raise down


def selftest() -> None:
    text = "# Канон\n## Бейн\nшрам на ладони\n\nГлава первая. Лес\n" + "\n".join(
        f"абзац {i} " * 30 for i in range(20)
    )
    parts = chunks_text(text)
    assert parts[0][2] == "Канон" and parts[1][2] == "Канон › Бейн", parts[:2]
    assert all(p[2] == "Глава первая. Лес" for p in parts[2:]) and len(parts) > 3
    assert all(parts[i][0] <= parts[i - 1][1] for i in range(3, len(parts))), (
        "нет перекрытия"
    )
    assert chunks_for("wiki", text) == parts  # wiki режется как текст
    code = "\n".join(["class Foo:", "    def bar(self):", "        return 1"] * 20)
    cparts = chunks_code(code)
    assert cparts[0][:2] == (0, 0) and "class Foo" in cparts[0][3], cparts[0]
    assert len(cparts) > 1, cparts
    assert fts_query_text("Где шрам у Бейна?") == '"бейн"* OR "шрам"*'
    assert stem("ножницами") == "ножниц" and stem("Бейн") == "Бейн"
    # RRF на синтетике: мини-индекс с подменёнными эмбеддингами обязан вернуть hit
    old_embed, old_model = embed, model_id
    old_home = os.environ.get("PROJECT_SEARCH_HOME")
    try:

        def _e(texts, *args, **kw):
            v = np.array(
                [[1.0, 0.0] if "| query:" in t else [1.0, 0.0] for t in texts],
                dtype=np.float32,
            )
            return v / np.linalg.norm(v, axis=1, keepdims=True)

        globals()["embed"], globals()["model_id"] = _e, lambda *a, **k: "fake"
        with tempfile.TemporaryDirectory() as td:
            os.environ["PROJECT_SEARCH_HOME"] = td
            root = os.path.join(td, "proj")
            os.mkdir(root)
            with open(os.path.join(root, "a.md"), "w", encoding="utf-8") as fh:
                fh.write("# Тема\n" + "слово " * 200)
            cfg = default_config("p", root, ["text"])
            update(cfg)
            idx = Index(cfg)
            rows, _ = idx.matrix()
            # FTS обязан дать буст поверх векторного базиса (вес > 1/(RRF_K+1)):
            # иначе «слово» — чистый векторный hit, и удаление FTS прошло бы незамеченным.
            # Один кусок (текст < TARGET) -> гарантированно первый rank и по вектору, и по bm25.
            fused = idx._rrf("text", rows, list(range(len(rows))), "слово")
            assert any(v > 1 / (RRF_K + 1) for v in fused.values()), (
                "FTS-вклад отсутствует в RRF"
            )
            _, hits = idx.search("слово", kind="text")
            assert hits, "RRF/поиск не вернул hit"
    finally:
        globals()["embed"], globals()["model_id"] = old_embed, old_model
        if old_home is None:
            os.environ.pop("PROJECT_SEARCH_HOME", None)
        else:
            os.environ["PROJECT_SEARCH_HOME"] = old_home
    print("ok")


def _log_progress(msg: str) -> None:
    print(msg, end="\r", file=sys.stderr, flush=True)


def _probe_model(p: dict, timeout: float = 5) -> str:
    """Свежий GET /models, в том числе для проверки профиля с явной моделью."""
    headers = _provider_headers(p)
    parts = urllib.parse.urlsplit(p["url"])
    path = parts.path.rstrip("/").removesuffix("/embeddings") + "/models"
    url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))
    try:
        with _provider_open(
            urllib.request.Request(url, headers=headers), timeout=timeout
        ) as r:
            mid = json.load(r)["data"][0]["id"]
            if (
                not isinstance(mid, str)
                or not mid
                or f"Bearer {mid}" == headers.get("Authorization")
            ):
                raise ValueError("Некорректный id модели")
            mid.encode("utf-8")
            return mid
    except urllib.error.HTTPError as e:
        e.close()
        raise EmbedDown(f"сервер эмбеддингов вернул HTTP {e.code}") from None
    except (OSError, http.client.HTTPException, OverflowError):
        raise EmbedDown(_embed_down(p)) from None
    except (KeyError, TypeError, IndexError, ValueError, RecursionError):
        raise EmbedDown(
            "сервер эмбеддингов вернул некорректный список моделей"
        ) from None


def _cmd_providers(args) -> int:
    """Диспетчер providers: list/add/remove печатают результат (URL — без userinfo);
    test гоняет свежий GET /models (embed) или пинг реранкера, url «0»/«» = отключён
    (не ошибка). rc 1 — недоступен/нет ключа; EmbedDown → main (сообщение, rc 1)."""
    if args.pfunc == "list":
        for pid, p in sorted(load_providers().items()):
            print(
                f"{pid}  {p['type']}  {_redact_url(p['url'])}  "
                f"model={p['model'] or '—'}  "
                f"key-env={p['api_key_env'] or '—'}  timeout={p['timeout']}"
            )
        return 0
    if args.pfunc == "add":
        p = add_provider(
            args.id, args.type, args.url, args.model, args.key_env, args.timeout
        )
        print(f"профиль '{p['id']}' добавлен: {_redact_url(p['url'])} ({p['type']})")
        return 0
    if args.pfunc == "remove":
        remove_provider(args.id)
        print(f"профиль '{args.id}' удалён")
        return 0
    prov = load_providers()
    if args.id not in prov:
        raise SystemExit(
            f"Провайдер '{args.id}' не найден. Доступны: "
            f"{', '.join(sorted(prov)) or '(нет)'}"
        )
    p = prov[args.id]
    if p["type"] == "embed":
        try:
            mid = _probe_model(p)
        except RuntimeError as e:  # нет env-ключа и т.п.: строка, не traceback
            print(f"{args.id}: {e}", file=sys.stderr)
            return 1
        print(f"{args.id}: работает, модель {mid}")
        return 0
    if p["url"] in ("", "0"):
        print(f"{args.id}: отключён")
        return 0
    if rerank("ping", ["ping"], p) is None:
        print(
            f"{args.id}: НЕ ОТВЕЧАЕТ, запусти сервер реранкера "
            f"({_redact_url(p['url'])})",
            file=sys.stderr,
        )
        return 1
    print(f"{args.id}: работает")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="project-search", description="поиск по проектам: код, тексты, wiki"
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add", help="зарегистрировать проект (без индексации)")
    add.add_argument(
        "--id",
        default="",
        help="id проекта в реестре; по умолчанию — имя папки; повторный add с тем же id заменяет запись",
    )
    add.add_argument(
        "--root", default="", help="корень проекта; по умолчанию — текущая папка"
    )
    add.add_argument(
        "--kind",
        dest="kinds",
        action="append",
        metavar="KIND",
        help="вид файлов: code, text или wiki; можно повторять; по умолчанию code",
    )
    for name, help_ in (
        ("index", "обновить индекс"),
        ("status", "состояние индекса и серверов"),
    ):
        s = sub.add_parser(name, help=help_)
        s.add_argument("id", nargs="?", help="по умолчанию — проект по текущей папке")
    s = sub.add_parser("search", help="гибридный поиск")
    s.add_argument("query")
    s.add_argument("--project", help="по умолчанию — проект по текущей папке")
    s.add_argument("--kind", default="auto", choices=("auto", *KINDS))
    s.add_argument(
        "--path", default="", help="только файлы, чей путь содержит подстроку"
    )
    s = sub.add_parser("serve", help="локальный JSON API (127.0.0.1)")
    s.add_argument("--port", type=int, default=8765)
    sub.add_parser("selftest", help="самопроверка движка")
    sub.add_parser("mcp", help="запустить MCP-сервер (stdio)")
    prov = sub.add_parser("providers", help="профили моделей")
    psub = prov.add_subparsers(dest="pfunc", required=True)
    psub.add_parser("list", help="список профилей")
    pa = psub.add_parser("add", help="добавить профиль")
    pa.add_argument("id")
    pa.add_argument("--type", required=True, choices=("embed", "rerank"))
    pa.add_argument("--url", required=True)
    pa.add_argument("--model", default="")
    pa.add_argument(
        "--key-env", dest="key_env", default="", help="имя env-переменной с ключом"
    )
    pa.add_argument("--timeout", type=float, default=None)
    pr = psub.add_parser("remove", help="удалить профиль")
    pr.add_argument("id")
    pt = psub.add_parser("test", help="проверить доступность профиля")
    pt.add_argument("id")
    mo = sub.add_parser("model", help="назначение профилей проекту")
    mo.add_argument("project", nargs="?", help="по умолчанию — проект по текущей папке")
    mo.add_argument("--embed", help="id профиля эмбеддингов")
    mo.add_argument("--rerank", help="id профиля реранкера; «0» — выкл")
    rx = sub.add_parser(
        "reindex",
        help="собрать индекс для другого эмбед-профиля и переключиться; "
        "без --embed — пересборка активного профиля (как index, без переключения)",
    )
    rx.add_argument("project", nargs="?", help="по умолчанию — проект по текущей папке")
    rx.add_argument(
        "--embed",
        default=None,
        help="id профиля эмбеддингов; без флага — пересборка "
        "активного профиля (как index)",
    )
    args = p.parse_args(argv)
    try:
        if args.cmd == "add":
            cfg = add_project(args.id, args.root or os.getcwd(), args.kinds or ["code"])
            kinds = ", ".join(k for k in KINDS if k in cfg)
            print(f"проект '{cfg['id']}' добавлен: {cfg['root']} [{kinds}]")
        elif args.cmd == "index":
            changed, gone, chunks = update(resolve_project(args.id), log=_log_progress)
            print(file=sys.stderr, flush=True)  # завершить строку прогресса
            print(f"файлов изменено {changed}, удалено {gone}, кусков {chunks}")
        elif args.cmd == "status":
            status(resolve_project(args.id))
        elif args.cmd == "providers":
            return _cmd_providers(args)
        elif args.cmd == "model":
            try:
                cfg = (
                    resolve_project(args.project)
                    if args.embed is None and args.rerank is None
                    else set_project_models(
                        args.project, embed=args.embed, rerank=args.rerank
                    )
                )
            except (
                RuntimeError
            ) as e:  # helper'ы кидают RuntimeError; граница — SystemExit
                raise SystemExit(str(e)) from e
            m = cfg.get("models") or {}
            r = m.get("rerank")
            print(
                f"проект {cfg['id']}: embed={m.get('embed') or 'по умолчанию'}  "
                f"rerank={'отключён' if r in ('', '0') else (r or 'по умолчанию')}"
            )
        elif args.cmd == "reindex":
            prog = {}
            try:
                cfg = reindex_project(
                    args.project, args.embed, progress=prog, log=_log_progress
                )
            except RuntimeError as e:  # граница CLI: сообщение, rc 1, без traceback
                raise SystemExit(str(e)) from e
            print(file=sys.stderr, flush=True)  # завершить строку прогресса
            print(
                f"файлов изменено {prog['changed']}, удалено {prog['gone']}, "
                f"кусков {prog['chunks']}"
            )
            print(
                f"профиль эмбеддингов: "
                f"{(cfg.get('models') or {}).get('embed') or 'по умолчанию'}"
            )
        elif args.cmd == "search":
            cfg = resolve_project(args.project)
            ep = _pin_embed(provider_for(cfg, "embed"))
            update(cfg, log=_log_progress, profile=ep)
            print(file=sys.stderr, flush=True)  # завершить строку прогресса
            idx = Index(cfg, readonly=True, profile=ep)
            try:
                print(
                    fmt(
                        *idx.search(
                            args.query, kind=args.kind, path=args.path, refresh=False
                        )
                    )
                )
            finally:
                if idx.db is not None:
                    idx.db.close()
        elif args.cmd == "serve":
            print(f"project-search API: http://127.0.0.1:{args.port}")
            try:
                make_server(args.port).serve_forever()
            except KeyboardInterrupt:
                pass
        elif args.cmd == "mcp":
            import mcp_server

            try:
                mcp_server.serve()
            except KeyboardInterrupt:
                pass
            return 0
        else:
            selftest()
    except (EmbedDown, RuntimeError) as e:
        print(file=sys.stderr, flush=True)  # завершить строку прогресса перед ошибкой
        print(str(e), file=sys.stderr)
        return 1
    except BaseException:
        print(file=sys.stderr, flush=True)  # завершить строку прогресса перед traceback
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
