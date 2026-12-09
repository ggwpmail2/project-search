"""project-search: единый движок поиска по проектам (код, тексты, wiki)."""

import json
import os
import re
import subprocess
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


def load_registry() -> dict[str, dict]:
    f = cache_dir() / "registry.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def save_registry(reg: dict[str, dict]) -> None:
    (cache_dir() / "registry.json").write_text(
        json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8"
    )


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
    pid = pid or os.path.basename(os.path.realpath(root))
    cfg = config if config is not None else default_config(pid, root, kinds)
    cfg["id"] = pid
    cfg["root"] = os.path.realpath(root)
    reg = load_registry()
    reg[pid] = cfg
    save_registry(reg)
    return cfg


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
    cwd = os.path.realpath(cwd or os.getcwd())
    matches = [
        p
        for p in reg.values()
        if cwd == p["root"] or cwd.startswith(p["root"].rstrip("/") + "/")
    ]
    if not matches:
        raise SystemExit(
            f"В текущей папке нет проекта. Доступны: {', '.join(sorted(reg)) or '(нет)'}"
        )
    best = sorted(matches, key=lambda p: len(p["root"]), reverse=True)
    if len(best) > 1 and len(best[0]["root"]) == len(best[1]["root"]):
        raise SystemExit(
            f"Неоднозначный проект для {cwd}: {', '.join(sorted(p['id'] for p in best))}"
        )
    return best[0]


def _is_git(root: str) -> bool:
    return (
        subprocess.run(
            ["git", "-C", root, "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
        ).returncode
        == 0
    )


def _walk(root: str, excludes: list[re.Pattern]) -> list[str]:
    skip = re.compile(r"(^|/)\.[^/]*/")
    for d, subdirs, names in os.walk(root):
        rel = os.path.relpath(d, root).replace(os.sep, "/")
        rel = "" if rel == "." else rel + "/"
        subdirs[:] = [
            s
            for s in subdirs
            if not s.startswith(".")
            and not any(rx.search(rel + s + "/") for rx in excludes)
        ]
        for n in names:
            yield rel + n


def list_files(cfg: dict) -> list[tuple[str, str]]:
    """Все файлы проекта как (relpath с «/», kind); вид — первый совпавший в порядке KINDS."""
    root = cfg["root"]
    sections = [(k, cfg[k]) for k in KINDS if k in cfg]
    excludes = [re.compile(sec["exclude"]) for _, sec in sections]
    if _is_git(root):
        candidates = subprocess.run(
            ["git", "-C", root, "ls-files", "-co", "--exclude-standard"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
    else:
        candidates = _walk(root, excludes)
    out = []
    for f in candidates:
        f = f.replace("\\", "/")
        p = os.path.join(root, f)
        size = None
        for kind, sec in sections:
            if not f.endswith(tuple(sec["exts"])):
                continue
            if re.search(sec["exclude"], f):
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
