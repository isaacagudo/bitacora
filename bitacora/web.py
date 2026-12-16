"""Local web interface (ADR 0004). The one module that opens a socket: it listens on 127.0.0.1 only, makes no
outgoing connection, and serves the archive read-only, except own labels (ADR 0007) and moving attachments to and
from the trash (ADR 0008; deleting them for good is only done by `bitacora purge`).

Safeguards: the server answers only requests addressed to 127.0.0.1 or localhost on its own port (against DNS
rebinding); unless --no-token, a secret link printed at start sets a cookie that every request must carry (so
other users of the same machine cannot read the archive); every page forbids loading anything from elsewhere
(Content-Security-Policy), mail HTML is never rendered (view.py turns it into text) and attachments are only
offered as downloads. From another computer, use an ssh tunnel: ssh -L 8770:127.0.0.1:8770 host.
"""

import http.server
import json
import os
import secrets
import threading
import urllib.parse

from . import detach, history, labels, search, view
from .store import Archive

WRITE_LOCK = threading.Lock()

HOST = "127.0.0.1"
STATIC = os.path.join(os.path.dirname(__file__), "static")
FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
         "/style.css": ("style.css", "text/css; charset=utf-8")}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                               "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Frame-Options": "DENY",
}


def make_handler(archive_path, port, token):
    local = threading.local()

    def arch():
        if getattr(local, "a", None) is None:
            local.a = Archive.read_only(archive_path)
        return local.a

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "bitacora"
        sys_version = ""

        def log_message(self, fmt, *args):      # nothing about the archive goes to the terminal
            pass

        def send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            elif isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def allowed_host(self):
            return self.headers.get("Host", "") in ("%s:%d" % (HOST, port), "localhost:%d" % port)

        def has_token(self):
            if token is None:
                return True
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "bitacora" and secrets.compare_digest(v, token):
                    return True
            return False

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self.allowed_host():
                return self.send(403, {"error": "wrong host"})
            url = urllib.parse.urlsplit(self.path)
            qs = dict(urllib.parse.parse_qsl(url.query))
            if url.path == "/" and token is not None and "t" in qs:
                if not secrets.compare_digest(qs["t"], token):
                    return self.send(403, {"error": "wrong link"})
                return self.send(303, "", "text/plain", {
                    "Location": "/", "Set-Cookie": "bitacora=%s; HttpOnly; SameSite=Strict; Path=/" % token})
            if not self.has_token():
                return self.send(403, "Open the link bitacora printed when it started.", "text/plain; charset=utf-8")
            try:
                if url.path in FILES:
                    name, ctype = FILES[url.path]
                    with open(os.path.join(STATIC, name), "rb") as f:
                        return self.send(200, f.read(), ctype)
                if url.path.startswith("/api/"):
                    return self.api(url.path[5:].split("/"), qs)
                return self.send(404, {"error": "not found"})
            except ValueError as err:
                return self.send(400, {"error": str(err)})

        def do_POST(self):
            """Changes to own labels, and removing or restoring attachments (to and from the trash: deleting for good
            is only done by `bitacora purge`). Besides the host and token checks, a request must be JSON with the
            X-Bitacora header (a page elsewhere cannot send that without the browser asking first) and, if the
            browser says where it comes from, come from this page."""
            if not self.allowed_host() or not self.has_token():
                return self.send(403, {"error": "forbidden"})
            origin = self.headers.get("Origin")
            if origin and origin not in ("http://%s:%d" % (HOST, port), "http://localhost:%d" % port):
                return self.send(403, {"error": "wrong origin"})
            if self.headers.get("X-Bitacora") != "1" or \
                    not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self.send(403, {"error": "missing header"})
            path = urllib.parse.urlsplit(self.path).path
            if path not in ("/api/labels", "/api/remove", "/api/restore"):
                return self.send(404, {"error": "not found"})
            try:
                body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1 << 20)))
                if path != "/api/labels":
                    return self.post_detach(path[5:], body)
                con = arch().con
                if "query" in body:
                    hashes = [r["hash"] for r in search.search(con, body["query"], limit=10_000_000,
                                                                relax=bool(body.get("relaxed")))]
                else:
                    hashes = [str(h) for h in body.get("hashes", [])][:100_000]
                added = sum(labels.add(con, x, hashes) for x in body.get("add", []))
                removed = sum(labels.remove(con, x, hashes) for x in body.get("remove", []))
                return self.send(200, {"messages": len(hashes), "added": added, "removed": removed})
            except (ValueError, TypeError, KeyError) as err:
                return self.send(400, {"error": str(err)})

        def post_detach(self, what, body):
            """Remove (dry_run unless "dry_run": false) or restore attachments, with a connection that may write."""
            from . import model
            with WRITE_LOCK:
                a = Archive(archive_path)
                try:
                    con = a.con
                    if what == "restore":
                        done, problems = detach.restore(a, [str(b) for b in body.get("blobs", [])][:10_000])
                        return self.send(200, {"restored": done, "problems": problems})
                    selected = None
                    if "query" in body:
                        selected = [r["hash"] for r in search.search(con, body["query"], limit=10_000_000,
                                                                     relax=bool(body.get("relaxed")))]
                        larger = search._size_bound(str(body["larger"]), ">=")[1] if body.get("larger") else 0
                        blobs = detach.blobs_of_messages(con, selected, larger, body.get("kind") or None)
                    else:
                        blobs = [str(b) for b in body.get("blobs", [])][:10_000]
                    p = detach.plan(con, blobs, selected, everywhere=bool(body.get("everywhere")))
                    p["detach_dir"] = a.get_meta("detach_dir")
                    p["trash_days"] = detach.trash_days(con)
                    if body.get("dry_run", True) is not False:
                        return self.send(200, p)
                    action = body.get("action", "delete")
                    if action == "detach" and not p["detach_dir"]:
                        raise ValueError("no folder to save to: set one with bitacora trash --save-to DIR")
                    todo = [d["blob"] for d in p["items"] if d["state"] == "ok"]
                    try:
                        res = detach.remove(a, todo, action=action, to=p["detach_dir"],
                                            replace=body.get("replace", "note"))
                    except model.ModelError as err:
                        return self.send(503, {"error": str(err)})
                    return self.send(200, dict(res, plan=p))
                finally:
                    a.close()

        def api(self, parts, qs):
            a = arch()
            con = a.con
            what = parts[0]
            if what == "search":
                q = qs.get("q", "")
                order = qs.get("order") or None
                if order == "meaning":
                    return self.model_api(a, "meaning", qs)
                if order not in (None,) + search.ORDERS:
                    raise ValueError("order")
                offset = int(qs.get("offset", 0))
                if offset:
                    rows = search.search(con, q, limit=100, offset=offset, order=order,
                                         relax=qs.get("relaxed") == "1")
                    return self.send(200, {"rows": rows})
                return self.send(200, search.find(con, q, limit=100, order=order))
            if what == "message" and len(parts) == 2:
                v = view.message_view(a, parts[1])
                if not v:
                    return self.send(404, {"error": "no such message"})
                history.record(con, v["hash"], "web")
                v["labels"] = labels.of_message(con, v["hash"])
                v["detach_dir"] = a.get_meta("detach_dir")
                return self.send(200, v)
            if what == "labels":
                return self.send(200, labels.all_labels(con))
            if what == "trash":
                return self.send(200, {"items": detach.trash(con), "totals": detach.totals(con),
                                       "days": detach.trash_days(con), "detach_dir": a.get_meta("detach_dir")})
            if what == "space":
                from . import space
                return self.send(200, space.report(a))
            if what in ("meaning", "ask", "topics", "questions"):
                return self.model_api(a, what, qs)
            if what == "people":
                order = qs.get("order", "messages")
                return self.send(200, search.people(con, qs.get("q", ""), limit=500, order=order))
            if what == "lists":
                return self.send(200, search.lists(con))
            if what == "summary":
                one = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
                return self.send(200, {
                    "messages": one("SELECT count(*) FROM messages WHERE hidden=0 AND embedded_in IS NULL"),
                    "first": one("SELECT min(date) FROM messages WHERE hidden=0"),
                    "last": one("SELECT max(date) FROM messages WHERE hidden=0"),
                    "people": one("SELECT count(*) FROM people WHERE is_owner=0"),
                    "lists": one("SELECT count(*) FROM lists")})
            if what == "attachment" and len(parts) == 3:
                got = view.attachment_bytes(a, parts[1], parts[2])
                if got and got[1] is None:
                    return self.send(410, {"error": "attachment removed from the archive (see its note)"})
                if not got:
                    return self.send(404, {"error": "attachment not in the archive"})
                return self.download(got[0], got[1])
            if what == "raw" and len(parts) == 2:
                row = con.execute("SELECT skeleton FROM copies WHERE hash=? ORDER BY deleted, "
                                  "coalesce(damage,'')<>'' LIMIT 1", (parts[1],)).fetchone()
                if not row:
                    return self.send(404, {"error": "no such message"})
                return self.download("%s.eml" % parts[1][:12], a.message_bytes(row[0])[0])
            return self.send(404, {"error": "not found"})

        def model_api(self, a, what, qs):
            from . import meaning, model
            try:
                if what == "meaning":
                    text, filters = search.split_filters(qs.get("q", ""))
                    if not text:
                        raise ValueError("write what you are looking for, not only filters")
                    rows = meaning.find_by_meaning(a, text, filters=filters, limit=100)
                    return self.send(200, {"rows": rows, "total": len(rows), "relaxed": False})
                if what == "ask":
                    q = qs.get("q", "").strip()
                    if not q:
                        raise ValueError("empty question")
                    return self.send(200, meaning.ask(a, q, filters=qs.get("filters", "")))
                if what == "topics":
                    return self.send(200, meaning.topics(a.con))
                return self.send(200, meaning.past_questions(a.con))
            except model.ModelError as err:
                return self.send(503, {"error": str(err)})

        def download(self, filename, data):
            safe = "".join(c if c.isalnum() or c in "._- " else "_" for c in filename)[:150] or "attachment"
            disp = "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (safe, urllib.parse.quote(filename[:150]))
            return self.send(200, data, "application/octet-stream", {"Content-Disposition": disp})

    return Handler


def serve(archive, port=8770, open_token=True):
    path = archive.path
    archive.close()
    token = secrets.token_urlsafe(24) if open_token else None
    httpd = http.server.ThreadingHTTPServer((HOST, port), make_handler(path, port, token))
    httpd.daemon_threads = True
    url = "http://%s:%d/%s" % (HOST, port, "?t=" + token if token else "")
    print("bitácora on %s  (only this machine; Ctrl-C to stop)" % url)
    print("From another computer: ssh -L %d:127.0.0.1:%d <this host>, then open the same link there." % (port, port),
          flush=True)    # also when the output is a pipe or a log, not a terminal
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
