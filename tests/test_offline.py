"""bitácora never connects anywhere (ADR 0001): no module may import a networking library."""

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


def test_no_network_imports():
    root = os.path.dirname(bitacora.__file__)
    bad = []
    for d, _, files in os.walk(root):
        for f in files:
            if f.endswith(".py"):
                for name in _imports(os.path.join(d, f)):
                    if name == "__import__" or any(name == x or name.startswith(x + ".") for x in FORBIDDEN):
                        bad.append((f, name))
    assert not bad
