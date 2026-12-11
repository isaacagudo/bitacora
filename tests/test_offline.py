"""bitácora never connects anywhere on its own (ADR 0001): no module may import a networking library. The
exceptions are web.py, the local web interface (ADR 0004), which may use http.server and must listen on the
loopback address, and model.py, the client of the configured model (ADR 0006), which refuses any host other than
this machine unless the owner allowed that host by name."""

import ast
import os

import bitacora

FORBIDDEN = {"socket", "ssl", "http", "urllib.request", "urllib3", "requests", "httpx", "aiohttp", "smtplib",
             "imaplib", "poplib", "ftplib", "telnetlib", "xmlrpc", "socketserver", "asyncio", "webbrowser",
             "subprocess", "multiprocessing.connection", "importlib"}


def _imports(path):
    tree = ast.parse(open(path, encoding="utf-8").read(), path)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield a.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            yield node.module or ""
            for a in node.names:
                yield "%s.%s" % (node.module, a.name)
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "__import__":
            yield "__import__"


ALLOWED = {"web.py": {"http", "http.server"}, "model.py": {"http", "http.client"}}


def test_no_network_imports():
    root = os.path.dirname(bitacora.__file__)
    bad = []
    for d, _, files in os.walk(root):
        for f in files:
            if f.endswith(".py"):
                for name in _imports(os.path.join(d, f)):
                    if name in ALLOWED.get(f, ()):
                        continue
                    if name == "__import__" or any(name == x or name.startswith(x + ".") for x in FORBIDDEN):
                        bad.append((f, name))
    assert not bad


def test_web_listens_on_loopback_only():
    from bitacora import web
    assert web.HOST == "127.0.0.1"
    src = open(web.__file__, encoding="utf-8").read()
    assert src.count("ThreadingHTTPServer(") == 1 and "ThreadingHTTPServer((HOST, port)" in src


def test_model_refuses_other_hosts_unless_allowed():
    import pytest
    from bitacora import model
    cfg = dict(model.DEFAULTS)
    for ok in ("http://127.0.0.1:11434", "http://localhost:11434", "http://[::1]:8000"):
        model.Client(dict(cfg, endpoint=ok))
    for bad in ("http://192.168.1.10:11434", "https://gpu.example.org/v1", "http://127.0.0.1.example.com:80",
                "ftp://127.0.0.1/"):
        with pytest.raises(model.ModelError):
            model.Client(dict(cfg, endpoint=bad))
    model.Client(dict(cfg, endpoint="https://gpu.example.org", allow_remote="gpu.example.org"))
    with pytest.raises(model.ModelError):
        model.Client(dict(cfg, endpoint="https://other.example.org", allow_remote="gpu.example.org"))
