"""MCP-сервер через настоящий JSON-RPC по stdio: initialize → tools/list → tools/call.

Тест герметичен: эмбеддинги даёт локальный фейковый OpenAI-совместимый HTTP-сервер,
сервер запускается подпроцессом и общается только newline-delimited JSON-RPC.
"""

import contextlib
import hashlib
import json
import math
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import project_search as ps

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TIMEOUT = 60  # сервер поднимает anyio + импорт numpy: запас нужен большой
DIM = 64


def _vector(text):
    """Детерминированный вектор: мешок токенов по хешу, L2-нормированный."""
    v = [0.0] * DIM
    for tok in re.findall(r"\w+", text.lower(), re.UNICODE):
        h = int.from_bytes(
            hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest(), "big"
        )
        v[h % DIM] += 1.0
    n = math.sqrt(sum(x * x for x in v))
    if n == 0:  # безбуквенный вход: нулевой вектор движок отвергает, даём базисный
        return [1.0] + [0.0] * (DIM - 1)
    return [x / n for x in v]


class _EmbedHandler(BaseHTTPRequestHandler):
    def _json(self, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.endswith("/models"):
            self._json({"object": "list", "data": [{"id": "fake"}]})
        else:
            self.send_error(404)

    def do_POST(self):
        if not self.path.endswith("/embeddings"):
            self.send_error(404)
            return
        texts = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))))[
            "input"
        ]
        self._json(
            {
                "data": [
                    {"index": i, "embedding": _vector(t)} for i, t in enumerate(texts)
                ]
            }
        )

    def log_message(self, *args):
        pass  # тишина: иначе логи сервера мешают читать вывод теста


def _stop_embed(srv, thread):
    """shutdown() ждёт цикл serve_forever и висит вечно, если поток не стартовал."""
    if thread is not None and thread.ident is not None:  # start() прошёл
        srv.shutdown()
        thread.join(TIMEOUT)  # serve_forever застревает не у нас: сокет закроем и так
    srv.server_close()  # освободить слушающий сокет — при любом исходе setup


@pytest.fixture
def child_env(tmp_path, monkeypatch):
    """Фейковые эмбеддинги + зарегистрированный и проиндексированный проект; env для подпроцесса."""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _EmbedHandler)
    thread = None  # падает и создание потока, и его start(): сокет закрывает finally
    try:
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        # EMBED_URL читается при импорте: правим модуль для своего процесса и env — для ребёнка
        url = f"http://127.0.0.1:{srv.server_address[1]}/v1/embeddings"
        monkeypatch.setattr(ps, "EMBED_URL", url)
        monkeypatch.setattr(ps, "RERANK_URL", "0")  # реранкер не трогаем
        monkeypatch.setattr(ps, "_model", None)  # кэш id модели между тестами
        for var in (
            "no_proxy",
            "NO_PROXY",
        ):  # прокси из окружения не должен уводить loopback-вызовы эмбеддингов наружу
            hosts = {h.strip() for h in os.environ.get(var, "").split(",") if h.strip()}
            monkeypatch.setenv(
                var, ",".join(sorted(hosts | {"127.0.0.1", "localhost"}))
            )
        home = str(tmp_path / "home")
        monkeypatch.setenv("PROJECT_SEARCH_HOME", home)
        root = tmp_path / "proj"
        root.mkdir()
        (root / "a.md").write_text("# Раздел\n" + "текст " * 200, encoding="utf-8")
        env = {
            **os.environ,
            "PROJECT_SEARCH_HOME": home,
            "PROJECT_SEARCH_EMBED_URL": url,
            "PROJECT_SEARCH_RERANK_URL": "0",
            "PYTHONIOENCODING": "utf-8",  # кириллица в stdout ребёнка не должна зависеть от локали
        }
        ps.update(ps.add_project("p", str(root), ["text"]))
        yield env  # pytest закрывает генератор после теста — cleanup ниже отработает и здесь
    finally:  # слушатель и поток не переживают фикстуру ни при каком исходе setup
        _stop_embed(srv, thread)


class RpcClient:
    """Клиент newline-delimited JSON-RPC: читает stdout до ответа с нужным id."""

    def __init__(self, proc):
        self.stdin = proc.stdin
        self.lines = queue.Queue()
        self.proc = proc
        self.err = []  # stderr копит отдельный поток: полный pipe остановил бы сервер
        threading.Thread(target=self._pump, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()

    def _pump(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)  # EOF: сервер умер или закрыл stdout

    def _pump_err(self):
        self.err.extend(self.proc.stderr)

    def _send(self, msg):
        self.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.stdin.flush()

    def notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def _parse(self, line):
        """Строка stdout — только JSON-RPC 2.0, иначе это шум."""
        try:
            got = json.loads(line)
        except json.JSONDecodeError as e:
            pytest.fail(f"шум в stdout MCP-сервера: {line!r} ({e})")
        if not isinstance(got, dict) or got.get("jsonrpc") != "2.0":
            pytest.fail(f"не JSON-RPC 2.0 в stdout MCP-сервера: {line!r}")
        if "method" in got:
            if not isinstance(got["method"], str) or not got["method"]:
                pytest.fail(f"уведомление без method: {line!r}")
            if "id" in got:  # запрос сервера: клиент на него не отвечает — вешаем не мы
                pytest.fail(f"неожиданный запрос от сервера: {line!r}")
            return got
        if "id" not in got or ("result" in got) == ("error" in got):
            pytest.fail(f"ответ без id либо с result и error сразу: {line!r}")
        return got

    def _too_late(self, what):
        pytest.fail(
            f"сервер не ответил ({what}) за {TIMEOUT} с: {''.join(self.err)[:2000]}"
        )

    def _line(self, deadline, what):
        """Один абсолютный дедлайн: болтливый сервер его не продлевает, item после — не ответ."""
        left = deadline - time.monotonic()
        if (
            left <= 0
        ):  # очередь может быть полна и после дедлайна — читаем до, а не после
            self._too_late(what)
        try:
            line = self.lines.get(timeout=left)
        except queue.Empty:
            self._too_late(what)
        if time.monotonic() > deadline:  # проснулись поздно, за дедлайном: не принимаем
            self._too_late(what)
        return line

    def call(self, msg_id, method, params=None):
        msg = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)
        deadline = time.monotonic() + TIMEOUT
        while True:
            line = self._line(deadline, method)
            if line is None:
                pytest.fail(
                    f"сервер закрыл stdout на {method}: {''.join(self.err)[:2000]}"
                )
            got = self._parse(line)
            if got.get("id") == msg_id and "method" not in got:
                return got

    def drain(self):
        """Хвост stdout после остановки сервера: он тоже обязан быть только JSON-RPC."""
        deadline = time.monotonic() + TIMEOUT
        while True:
            line = self._line(deadline, "drain")
            if line is None:
                return
            self._parse(line)


def _stop(proc):
    with contextlib.suppress(OSError):
        proc.stdin.close()  # штатный выход: сервер на stdio закрывается по EOF и флешит stdout
    try:
        proc.wait(10)
    except (
        subprocess.TimeoutExpired
    ):  # висящий на anyio процесс не должен пережить тест
        proc.terminate()
        try:
            proc.wait(TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(TIMEOUT)


def test_stdio_initialize_list_call(child_env):
    proc = subprocess.Popen(
        [sys.executable, "mcp_server.py"],
        cwd=REPO,
        env=child_env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    try:
        client = RpcClient(proc)

        init = client.call(
            1,
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        )
        assert "error" not in init, init
        assert init["result"]["serverInfo"]["name"] == "project-search"
        assert init["result"]["protocolVersion"]
        client.notify("notifications/initialized")

        listed = client.call(2, "tools/list")
        assert "error" not in listed, listed
        tools = listed["result"]["tools"]
        assert [t["name"] for t in tools] == ["project_recall"]
        assert "query" in tools[0]["inputSchema"]["properties"]

        called = client.call(
            3,
            "tools/call",
            {
                "name": "project_recall",
                "arguments": {"query": "текст", "project": "p", "k": 3},
            },
        )
        assert "error" not in called, called
        result = called["result"]
        assert not result.get("isError"), result
        text = "\n".join(
            c["text"] for c in result["content"] if c.get("type") == "text"
        )
        assert "a.md" in text and "[text]" in text, text
    finally:
        _stop(proc)
    client.drain()


def test_stop_embed_closes_socket_if_thread_never_ran():
    """bind есть, а поток не создан или не стартовал — finally всё равно закрывает слушателя."""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _EmbedHandler)
    port = srv.server_address[1]
    _stop_embed(srv, None)  # упало само создание threading.Thread(...)
    _stop_embed(
        srv, threading.Thread(target=srv.serve_forever)
    )  # создан, но не запущен
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=5)


def test_line_drops_item_returned_after_deadline():
    """Поток вернул item уже за дедлайном (позднее пробуждение) — запрос считается просроченным."""
    client = RpcClient.__new__(RpcClient)
    client.lines = queue.Queue()
    client.err = []

    def late_get(timeout):  # get() отдал готовое, но проснулся после deadline
        time.sleep(0.05)
        return '{"jsonrpc":"2.0","id":1,"result":{}}'

    client.lines.get = late_get
    with pytest.raises(pytest.fail.Exception):
        client._line(time.monotonic() + 0.01, "initialize")
