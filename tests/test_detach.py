import email
import json
import os
import shutil

import mailgen
import pytest
from conftest import make_archive, snapshot
from fakemodel import Fake

from bitacora import cli, detach, extract, model, ops, search, view
from bitacora.message import blake
from bitacora.store import SCHEMA_VERSION, Archive

CONTRATO = blake(mailgen.CONTRATO)
PLANO = blake(mailgen.PLANO)


@pytest.fixture
def mail(tmp_path):
    return mailgen.build_attachments(str(tmp_path / "mail"))


@pytest.fixture
def arch(tmp_path, mail):
    a = make_archive(tmp_path / "arch", mail)
    yield a
    a.close()


def msg_hash(a, subject):
    return a.con.execute("SELECT hash FROM messages WHERE subject=? AND embedded_in IS NULL", (subject,)).fetchone()[0]


def skel(a, h):
    return a.con.execute("SELECT skeleton FROM copies WHERE hash=?", (h,)).fetchone()[0]


def parts(raw):
    return [p for p in email.message_from_bytes(raw).walk() if not p.is_multipart()]


# ---------------------------------------------------------------- text of attachments
def test_extract_reads_office_pdf_html_and_messages():
    assert "fianza es de 900 euros" in extract.text_of(mailgen.CONTRATO, "zip", "contrato.docx")[0]
    assert "pintura" in extract.text_of(mailgen.odt(["Presupuesto de pintura"]), "zip", "p.odt")[0]
    assert extract.text_of(mailgen.xlsx(["Gastos", "Luz"]), "zip", "g.xlsx")[0].split() == ["Gastos", "Luz"]
    text, method = extract.text_of(mailgen.PLANO, "pdf", "plano.pdf")
    assert "Plano de la vivienda" in text and "84 metros" in text and method in ("pdftotext", "pdf-basic")
    assert extract._pdf_basic(mailgen.PLANO).split("\n") == ["Plano de la vivienda", "Superficie util 84 metros"]
    assert extract.text_of(b"<p>Hola <b>mundo</b><script>x()</script></p>", None, "a.html")[0] == "Hola mundo"
    assert extract.text_of(mailgen.A.encode(), "message", "a.eml")[0].startswith("From: Ana Garcia")
    assert extract.text_of(b"\x89PNG....", "png", "foto.png") == ("", "none")
    assert extract.text_of(b"PK\x03\x04 broken", "zip", "roto.docx")[1] == "unreadable"


# ---------------------------------------------------------------- plan
def test_plan_shows_shared_attachments_and_inline_ones(arch):
    p1 = msg_hash(arch, "Contrato del piso")
    blobs = detach.blobs_of_messages(arch.con, [p1])
    assert set(blobs) == {CONTRATO, PLANO}
    p = detach.plan(arch.con, blobs, selected=[p1])
    states = {d["blob"]: d["state"] for d in p["items"]}
    assert states == {CONTRATO: "ok", PLANO: "shared"}          # the PDF is also in "Otra vez el plano"
    assert p["count"] == 1 and p["frees"] > 0
    assert detach.plan(arch.con, blobs, selected=[p1], everywhere=True)["count"] == 2
    every = detach.plan(arch.con, [PLANO])
    assert every["items"][0]["messages"] == 2 and every["count"] == 1
    fwd = msg_hash(arch, "Fwd: Contrato del piso")
    inner = detach.blobs_of_messages(arch.con, [fwd])
    assert len(inner) == 1 and detach.messages_of(arch.con, inner[0]) == [fwd]


# ---------------------------------------------------------------- remove, view, search, verify
def test_remove_keeps_the_mail_and_puts_a_note_with_its_text(arch, mail, tmp_path):
    before = snapshot(mail)
    p1 = msg_hash(arch, "Contrato del piso")
    original = arch.original_copy(skel(arch, p1))
    assert arch.message_bytes(skel(arch, p1)) == (original, False)
    out = tmp_path / "saved"
    res = detach.remove(arch, [CONTRATO], action="detach", to=str(out), replace="extract")
    assert res["removed"] == 1 and not res["errors"] and res["frees"] > 0
    saved = res["saved"][0]
    assert os.path.basename(saved) == "2004-05-03 contrato.docx"
    assert blake(open(saved, "rb").read()) == CONTRATO
    assert not os.path.exists(arch.blob_path(CONTRATO)) and os.path.exists(arch.trash_path(CONTRATO))
    assert snapshot(mail) == before                         # sources never touched

    data, edited = arch.message_bytes(skel(arch, p1))
    assert edited
    ps = parts(data)
    note = [p for p in ps if p.get("X-Bitacora-Removed")]
    assert len(note) == 1 and note[0].get_content_type() == "text/plain"
    assert note[0].get_filename() == "contrato.docx.txt"
    text = note[0].get_payload(decode=True).decode("utf-8")
    assert "Name:     contrato.docx" in text and "fianza es de 900 euros" in text and saved in text
    assert [p.get_payload(decode=True) for p in ps if p.get_filename() == "plano.pdf"] == [mailgen.PLANO]

    v = view.message_view(arch, p1)
    a = {x["filename"]: x for x in v["attachments"]}
    assert a["contrato.docx"]["removed"]["saved_to"] == saved and a["plano.pdf"]["removed"] is None
    assert "fianza" in a["contrato.docx"]["removed"]["extract"]
    assert view.attachment_bytes(arch, p1, a["contrato.docx"]["part"]) == ("contrato.docx", None)
    assert view.attachment_bytes(arch, p1, a["plano.pdf"]["part"])[1] == mailgen.PLANO

    assert [r["hash"] for r in search.search(arch.con, "fianza")] == [p1]      # its text is searchable
    assert [r["hash"] for r in search.search(arch.con, "has:removed")] == [p1]
    assert p1 in [r["hash"] for r in search.search(arch.con, "attachment:>4k")]   # the PDF is still there
    assert detach.remove(arch, [CONTRATO])["removed"] == 0                         # already removed
    assert ops.verify(arch) == 0
    assert arch.original_copy(skel(arch, p1)) == original                           # rebuilt from the trash


def test_restore_from_trash_gives_back_the_original(arch):
    p1 = msg_hash(arch, "Contrato del piso")
    original = arch.original_copy(skel(arch, p1))
    detach.remove(arch, [CONTRATO, PLANO])
    assert len(search.search(arch.con, "has:removed")) == 2
    done, problems = detach.restore(arch, [CONTRATO, PLANO])
    assert (done, problems) == (2, [])
    assert arch.message_bytes(skel(arch, p1)) == (original, False)
    assert search.search(arch.con, "has:removed") == []
    assert ops.verify(arch) == 0


def test_purge_then_restore_from_the_saved_copy(arch, tmp_path, capsys):
    p1 = msg_hash(arch, "Contrato del piso")
    original = arch.original_copy(skel(arch, p1))
    detach.remove(arch, [CONTRATO], action="detach", to=str(tmp_path / "saved"))
    assert detach.purge(arch) == (0, 0)                       # trash period not over
    n, freed = detach.purge(arch, now=True)
    assert n == 1 and freed > 0 and not os.path.exists(arch.trash_path(CONTRATO))
    assert ops.verify(arch) == 0
    assert "Copies with removed attachments: 1" in capsys.readouterr().out
    with pytest.raises(KeyError):
        arch.original_copy(skel(arch, p1))
    note = [p for p in parts(arch.message_bytes(skel(arch, p1))[0]) if p.get("X-Bitacora-Removed")][0]
    assert "State:    deleted on" in note.get_payload(decode=True).decode()
    assert detach.restore(arch, [CONTRATO])[1][0][1].startswith("purged")
    assert detach.restore(arch, [CONTRATO], source=str(tmp_path / "saved")) == (1, [])
    assert arch.message_bytes(skel(arch, p1)) == (original, False)
    assert ops.verify(arch) == 0


def test_trash_period_is_honoured(arch):
    arch.set_meta("trash_days", 0)
    detach.remove(arch, [PLANO])
    assert detach.purge(arch)[0] == 1


def test_forwarded_and_single_part_messages_get_a_valid_note(arch):
    fwd = msg_hash(arch, "Fwd: Contrato del piso")
    odt_blob = detach.blobs_of_messages(arch.con, [fwd])[0]
    scan = msg_hash(arch, "Documento escaneado")
    scan_blob = detach.blobs_of_messages(arch.con, [scan])[0]
    detach.remove(arch, [odt_blob, scan_blob], replace="extract")
    data, edited = arch.message_bytes(skel(arch, fwd))
    note = [p for p in parts(data) if p.get("X-Bitacora-Removed")]
    assert edited and len(note) == 1 and note[0].get_filename() == "presupuesto.odt.txt"
    assert "pintura" in note[0].get_payload(decode=True).decode()
    inner = email.message_from_bytes(data).get_payload()[1].get_payload()[0]
    assert inner["Subject"] == "Presupuesto"                  # the forwarded message keeps its headers
    data, edited = arch.message_bytes(skel(arch, scan))
    m = email.message_from_bytes(data)
    assert edited and b"\r\n" in data and m["Subject"] == "Documento escaneado"
    assert m.get_content_type() == "text/plain" and m.get_filename() == "escaneo.pdf.txt"
    assert "recibo de la luz" in m.get_payload(decode=True).decode()
    assert m["X-Bitacora-Removed"].startswith(scan_blob)
    assert ops.verify(arch) == 0


def test_summary_by_the_local_model(arch):
    fake = Fake()
    try:
        model.set_config(arch.con, endpoint=fake.url)
        res = detach.remove(arch, [CONTRATO], replace="summary")
        assert res["removed"] == 1
        d = detach.info(arch.con, CONTRATO)
        assert d["summary"] == "Resumen de prueba: contrato.docx" and d["summary_method"].startswith("model:")
        assert "fianza" in fake.prompts[-1] and "Contrato del piso" in fake.prompts[-1]
    finally:
        fake.close()
    model.set_config(arch.con, endpoint="http://127.0.0.1:9")    # nothing listens: nothing is removed
    res = detach.remove(arch, [PLANO], replace="summary")
    assert res["removed"] == 0 and "ModelError" in res["errors"][0][1]
    assert os.path.exists(arch.blob_path(PLANO))


def test_import_again_keeps_it_removed_and_export_has_the_note(arch, mail, tmp_path):
    detach.remove(arch, [PLANO])
    copy = tmp_path / "copia"
    shutil.copytree(mail, copy)
    from bitacora import importer
    importer.import_sources(arch, importer.find_sources([str(copy)]))
    assert arch.removed_seen >= 2 and not os.path.exists(arch.blob_path(PLANO))
    out = tmp_path / "out.mbox"
    assert ops.export_mbox(arch, str(out), query="plano") == 2
    assert out.read_bytes().count(b"X-Bitacora-Removed: " + PLANO.encode()) == 2


def test_backup_carries_the_trash(arch, tmp_path):
    dest = tmp_path / "backup"
    assert ops.backup(arch, str(dest)) == 0
    detach.remove(arch, [CONTRATO])
    assert ops.backup(arch, str(dest)) == 0
    assert (dest / "trash" / CONTRATO).exists()
    assert not (dest / "blobs" / CONTRATO[:2] / CONTRATO[2:4] / CONTRATO).exists()
    detach.purge(arch, now=True)
    assert ops.backup(arch, str(dest)) == 0
    assert (dest / "trash" / CONTRATO).exists()              # never deleted in a backup
    assert detach.restore(arch, [CONTRATO], source=str(dest)) == (1, [])
    assert ops.verify(arch) == 0


def test_old_archive_gains_the_tables(tmp_path, mail):
    a = make_archive(tmp_path / "old", mail)
    a.con.execute("DROP TABLE removals")
    a.con.execute("DROP TABLE attachment_text")
    a.set_meta("schema_version", 3)
    a.close()
    b = Archive(str(tmp_path / "old"))
    assert b.get_meta("schema_version") == str(SCHEMA_VERSION) and detach.totals(b.con)["removed"] == 0
    b.close()


# ---------------------------------------------------------------- command line
def test_cli_remove_asks_first(arch, tmp_path, capsys):
    path = arch.path
    arch.close()
    cli.main(["--archive", path, "remove", "has:pdf", "from:ana", "--kind", "pdf"])
    out = capsys.readouterr().out
    assert "Nothing removed yet" in out and "To remove: 1 attachments" in out
    with pytest.raises(SystemExit) as e:
        cli.main(["--archive", path, "remove", "has:pdf", "from:ana", "--kind", "pdf", "--replace", "extract",
                  "--detach", str(tmp_path / "sep"), "--yes"])
    assert e.value.code == 0
    assert os.listdir(tmp_path / "sep") == ["2004-05-03 plano.pdf"]
    cli.main(["--archive", path, "trash"])
    out = capsys.readouterr().out
    assert "plano.pdf" in out and "in the trash until" in out
    with pytest.raises(SystemExit) as e:
        cli.main(["--archive", path, "purge", "--now"])
    assert "--yes" in str(e.value)
    with pytest.raises(SystemExit) as e:
        cli.main(["--archive", path, "restore", PLANO[:10]])
    assert e.value.code == 0


# ---------------------------------------------------------------- web
def test_web_remove_and_restore(arch, tmp_path):
    import http.client
    import threading

    from bitacora import web
    arch.set_meta("detach_dir", str(tmp_path / "web-saved"))
    arch.con.commit()
    httpd = web.http.server.ThreadingHTTPServer((web.HOST, 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = web.make_handler(arch.path, port, "tok")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def call(method, path, body=None, headers=None):
        h = {"Host": "127.0.0.1:%d" % port, "Cookie": "bitacora=tok", "Content-Type": "application/json",
             "X-Bitacora": "1"}
        h.update(headers or {})
        c = http.client.HTTPConnection(web.HOST, port, timeout=10)
        c.request(method, path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        return r.status, json.loads(r.read())

    try:
        p = call("POST", "/api/remove", {"query": "subject:contrato from:ana"})[1]
        assert p["count"] == 1 and p["detach_dir"] and not os.path.exists(tmp_path / "web-saved")
        assert call("POST", "/api/remove", {"blobs": [PLANO], "dry_run": False}, {"X-Bitacora": "0"})[0] == 403
        st, res = call("POST", "/api/remove", {"blobs": [PLANO], "dry_run": False, "action": "detach",
                                               "replace": "extract"})
        assert st == 200 and res["removed"] == 1
        assert os.listdir(tmp_path / "web-saved") == ["2004-05-03 plano.pdf"]
        p1 = msg_hash(arch, "Contrato del piso")
        v = call("GET", "/api/message/" + p1)[1]
        removed = [a for a in v["attachments"] if a["removed"]]
        assert len(removed) == 1 and "Plano de la vivienda" in removed[0]["removed"]["extract"]
        assert call("GET", "/api/attachment/%s/%s" % (p1, removed[0]["part"]))[0] == 410
        t = call("GET", "/api/trash")[1]
        assert t["totals"]["in_trash"] == 1 and t["items"][0]["filename"] == "plano.pdf"
        assert call("POST", "/api/restore", {"blobs": [PLANO]})[1]["restored"] == 1
        assert call("GET", "/api/trash")[1]["totals"]["removed"] == 0
    finally:
        httpd.shutdown()
        httpd.server_close()


# ---------------------------------------------------------------- text interface
def test_text_interface_removes_and_restores(arch):
    import pty
    import select
    import sys
    import time
    path = arch.path
    arch.close()
    pid, fd = pty.fork()
    if pid == 0:
        os.environ.update(TERM="xterm", LINES="30", COLUMNS="110")
        os.execv(sys.executable, [sys.executable, "-m", "bitacora", "--archive", path, "tui"])
    out = b""
    keys = [b"", b"/subject:contrato from:ana", b"\r", b"\r", b"x", b"\r", b"t\r", b"R", b"y\r", b"x", b"2\r",
            b"n\r", b"q", b"q", b"q", b"q"]
    for k in keys:
        os.write(fd, k)
        end = time.time() + 0.5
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
    import re
    plain = re.sub(r"\x1b(\[[0-9;?]*[A-Za-z]|[()][0-9A-B]|[=>])", "", txt)
    assert "attachment(s)" in plain and "restored 2" in plain
    a = Archive(path)
    try:
        rows = a.con.execute("SELECT filename, replace FROM removals").fetchall()
        assert rows == [("contrato.docx", "note")]
    finally:
        a.close()
