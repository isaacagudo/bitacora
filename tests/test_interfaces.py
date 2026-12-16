import http.client
import os
import sys
import threading
import time

import pytest
from conftest import by_subject

from bitacora import search, view, web


@pytest.fixture
def server(archive):
    search.index(archive)
    archive.con.commit()
    httpd = web.http.server.ThreadingHTTPServer((web.HOST, 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = web.make_handler(archive.path, port, "secret-token")
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield port
    httpd.shutdown()
    httpd.server_close()


def get(port, path, cookie=True, host=None):
    c = http.client.HTTPConnection(web.HOST, port, timeout=10)
    headers = {"Host": host or "127.0.0.1:%d" % port}
    if cookie:
        headers["Cookie"] = "bitacora=secret-token"
    c.request("GET", path, headers=headers)
    r = c.getresponse()
    return r.status, dict(r.getheaders()), r.read()


def test_web_needs_the_token_and_the_right_host(server):
    assert get(server, "/api/summary", cookie=False)[0] == 403
    assert get(server, "/api/summary", host="evil.example:%d" % server)[0] == 403
    status, headers, _ = get(server, "/?t=secret-token", cookie=False)
    assert status == 303 and "HttpOnly" in headers["Set-Cookie"] and "SameSite=Strict" in headers["Set-Cookie"]
    assert get(server, "/?t=wrong", cookie=False)[0] == 403


def test_web_pages_and_api(server, archive):
    import json
    status, headers, body = get(server, "/")
    assert status == 200 and "bitácora" in body.decode("utf-8")
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    status, _, body = get(server, "/api/search?q=cena&order=oldest")
    res = json.loads(body)
    assert res["total"] == 3 and res["rows"][0]["subject"] == "Cena del viernes"
    h = res["rows"][0]["hash"]
    v = json.loads(get(server, "/api/message/" + h)[2])
    assert "camión-bar" in v["text"] and len(v["where"]) == 3
    assert json.loads(get(server, "/api/people")[2])[0]["address"] == "ana@example.org"
    assert get(server, "/api/search?q=is:nonsense")[0] == 400


def test_web_downloads(server, archive):
    k = by_subject(archive, "La foto de la playa")
    status, headers, body = get(server, "/api/attachment/%s/2" % k["hash"])
    assert status == 200 and headers["Content-Type"] == "application/octet-stream"
    assert headers["Content-Disposition"].startswith("attachment;") and body.startswith(b"\xff\xd8")
    status, headers, body = get(server, "/api/raw/%s" % k["hash"])
    assert status == 200 and b"La foto de la playa" in body


def test_html_is_turned_into_text():
    msg = view.parse_raw(b"From: a@example.org\nContent-Type: text/html\n\n<html><head><style>p{}</style></head>"
                         b"<body><p>Hola <b>mundo</b></p><img src='http://tracker.example/x.gif'>"
                         b"<script>alert(1)</script></body></html>\n")
    assert view.body_text(msg) == "Hola mundo"


def test_alternative_prefers_plain_and_forwarded_text():
    raw = (b"From: a@example.org\nContent-Type: multipart/mixed; boundary=M\n\n--M\n"
           b"Content-Type: multipart/alternative; boundary=A\n\n--A\nContent-Type: text/plain\n\nplano\n--A\n"
           b"Content-Type: text/html\n\n<p>html</p>\n--A--\n--M\nContent-Type: message/rfc822\n\n"
           b"From: b@example.org\nSubject: dentro\n\ntexto reenviado\n--M--\n")
    text = view.body_text(view.parse_raw(raw))
    assert "plano" in text and "html" not in text and "texto reenviado" in text and "Subject: dentro" in text


@pytest.mark.skipif(sys.platform == "win32", reason="needs a pseudo-terminal")
def test_text_interface_runs(archive):
    import pty
    import select
    search.index(archive)
    archive.con.commit()
    pid, fd = pty.fork()
    if pid == 0:
        os.environ.update(TERM="xterm", LINES="30", COLUMNS="110")
        os.execv(sys.executable, [sys.executable, "-m", "bitacora", "--archive", archive.path, "tui"])
    out = b""
    for keys in [b"", b"/cena", b"\r", b"\r", b"t", b"q", b"q", b"p", b"\r", b"q", b"q", b"l", b"q", b"q", b"q"]:
        os.write(fd, keys)
        end = time.time() + 0.4
        while time.time() < end:
            r, _, _ = select.select([fd], [], [], 0.05)
            if r:
                try:
                    out += os.read(fd, 65536)
                except OSError:
                    break
    _, status = os.waitpid(pid, 0)
    txt = out.decode("utf-8", "replace")
    assert status == 0, txt[-2000:]
    for word in ("Cena del viernes", "thread of", "People", "Ana Garcia", "Mailing lists", "Copies ("):
        assert word in txt


def test_web_prints_its_link_when_the_output_is_not_a_terminal(archive):
    import socket
    import subprocess
    import sys
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
    p = subprocess.Popen([sys.executable, "-m", "bitacora", "--archive", archive.path, "web", "--port", str(port)],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                         cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        import select
        ready, _, _ = select.select([p.stdout], [], [], 30)
        assert ready, "the link was not printed (output not flushed?)"
        line = p.stdout.readline().decode()
        assert "http://127.0.0.1:%d/?t=" % port in line
    finally:
        p.kill()
        p.wait()
