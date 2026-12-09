"""project-search: единый движок поиска по проектам (код, тексты, wiki)."""

import contextlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

KINDS = ("code", "text", "wiki")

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
    d = os.environ.get("PROJECT_SEARCH_HOME")
    if d:
        p = Path(d)
    elif os.name == "nt":
        p = Path(os.environ["LOCALAPPDATA"]) / "project-search"
    else:
        p = Path.home() / ".cache" / "project-search"
    p.mkdir(parents=True, exist_ok=True)
    return p


@contextlib.contextmanager
def _registry_lock():
    """Эксклюзивный lock на время чтения-изменения-записи реестра.
    shortcut: msvcrt.LK_LOCK на Windows ждёт ~100 с и бросает OSError, а не висит."""
    with (cache_dir() / "registry.lock").open("a", encoding="utf-8") as f:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX)
        yield


def load_registry() -> dict[str, dict]:
    f = cache_dir() / "registry.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def save_registry(reg: dict[str, dict]) -> None:
    f = cache_dir() / "registry.json"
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


def default_config(pid: str, root: str, kinds: list[str]) -> dict:
    cfg = {"id": pid, "root": os.path.realpath(root)}
    for kind in kinds:
        cfg[kind] = {
            **DEFAULTS[kind],
            "exts": list(DEFAULTS[kind]["exts"]),
            "paths": list(DEFAULTS[kind]["paths"]),
        }
    return cfg


def add_project(
    pid: str, root: str, kinds: list[str], config: dict | None = None
) -> dict:
    unknown = [k for k in kinds if k not in KINDS]
    if unknown:
        raise SystemExit(
            f"Неизвестные виды: {', '.join(unknown)}. Допустимы: {', '.join(KINDS)}"
        )
    pid = pid or os.path.basename(os.path.realpath(root))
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


def _walk(root: str):
    """Ход-обход: пропуск только dot-каталогов; kind-specific excludes — на маршрутизации файла."""
    for d, subdirs, names in os.walk(root):
        rel = os.path.relpath(d, root).replace(os.sep, "/")
        rel = "" if rel == "." else rel + "/"
        subdirs[:] = [s for s in subdirs if not s.startswith(".")]
        yield from (rel + n for n in names)


def list_files(cfg: dict) -> list[tuple[str, str]]:
    """Все файлы проекта как (relpath с «/», kind); вид — первый совпавший в порядке KINDS."""
    root = cfg["root"]
    sections = [(k, cfg[k], re.compile(cfg[k]["exclude"])) for k in KINDS if k in cfg]
    candidates = _git_candidates(root)
    if candidates is None:
        candidates = _walk(root)
    out = []
    for f in candidates:
        f = f.replace("\\", "/")
        p = os.path.join(root, f)
        size = None
        for kind, sec, rx in sections:
            if not f.endswith(tuple(sec["exts"])) or rx.search(f):
                continue
            if size is None:
                if not os.path.isfile(p):
                    break
                size = os.path.getsize(p)
            if size > sec["max_file"]:
                continue
            if not any(
                s == "." or f.startswith(s.rstrip("/") + "/") for s in sec["paths"]
            ):
                continue
            out.append((f, kind))
            break
    return out
