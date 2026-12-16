"""Outlook Express .dbx folders and Outlook .msg items (ADR 0010). Synthetic files only (outlookgen.py)."""

import io
import json
import os
import sqlite3

import outlookgen as og
import pytest
from conftest import snapshot
from test_handoff import MAIL_SOURCES, blake, m, w

from bitacora import analyze, cfb, cli, detach, handoff, importer, message, ops, outlook, readers
from bitacora.store import Archive

T0 = 1046685600          # Mon, 3 Mar 2003 10:00:00 UTC


def raw(n, body="Texto"):
    return m(n).replace("\n", "\r\n").replace("Texto %d" % n, "%s %d" % (body, n)).encode()


def oe_folder():
    big = raw(2, "Largo " + "x" * 1500)            # three blocks
    return og.dbx([(raw(1), T0 + 60, 0x81), (None, T0 + 120, 0), (big, T0 + 180, 0), (raw(3), T0 + 240, 0)])


def sample_msg(**kw):
    inner = og.item("Reenviado", sender=("Luis Gil", "luis@example.org"), recipients=[(1, "Ana", "ana@example.org")],
                    body="El mensaje de dentro", sent=T0 - 3600)
    args = dict(sender=("Ana Pérez", "ana@example.org"),
                recipients=[(1, "Isaac", "isaac@example.net"), (2, "Luis Gil", "luis@example.org"),
                            (3, "Oculto", "bcc@example.net")],
                body="Hola,\r\nadjunto el informe de marzo.\r\n", html="<p>Hola, adjunto el <b>informe</b>.</p>",
                sent=T0, received=T0 + 60, message_id="<informe@example.org>",
                attachments=[("informe.pdf", "application/pdf", b"%PDF-1.4 synthetic\n" * 300),
                             ("notas.txt", "text/plain", b"pocas notas"), ("Reenviado", inner), ("ole", None)])
    args.update(kw)
    return og.msg("Informe de marzo ñ", **args)


# ---------------------------------------------------------------- the compound file reader
def test_compound_file_streams_big_and_small():
    small, big = b"abc" * 10, bytes(range(256)) * 30          # mini stream and regular sectors
    data = og.compound({"uno": small, "sub": {"dos": big, "vacio": b""}})
    cf = cfb.CompoundFile(data)
    kids = cf.children()
    assert set(kids) == {"uno", "sub"}
    assert cf.read(kids["uno"]) == small
    sub = cf.children(kids["sub"])
    assert cf.read(sub["dos"]) == big and cf.read(sub["vacio"]) == b""
    with pytest.raises(cfb.CFBError):
        cfb.CompoundFile(b"not a compound file" * 40)
    broken = bytearray(data)
    broken[0x30:0x34] = (10 ** 6).to_bytes(4, "little")      # directory sector far outside the file
    with pytest.raises(cfb.CFBError):
        cfb.CompoundFile(bytes(broken))


def test_compressed_rtf():
    # The example of MS-OXRTFCP 3.1.1
    comp = bytes.fromhex("2d0000002b0000004c5a4675f1c5c7a703000a007263706731323542320af32068656c0900206277"
                         "05b06c647d0a800fa0")
    assert outlook.decompress_rtf(comp) == b"{\\rtf1\\ansi\\ansicpg1252\\pard hello world}\r\n"
    plain = b"{\\rtf1 plano}"
    assert outlook.decompress_rtf(len(plain).to_bytes(4, "little") * 2 + b"MELA" + b"\0" * 4 + plain) == plain


# ---------------------------------------------------------------- .msg to RFC 822
def test_msg_becomes_a_message_with_everything_in_it():
    data = sample_msg()
    c = outlook.convert(data)
    assert outlook.convert(data).data == c.data          # always the same bytes
    assert c.data.startswith(b"X-Bitacora-Converted: msg; v=1\r\n")
    assert b"X-Bitacora-Not-Converted: 1 embedded OLE object kept only in the .msg" in c.data
    assert c.envelope == T0 + 60 and c.flags == "msg:1"
    rec = message.parse(c.data, {})
    assert rec["sender"] == "ana@example.org" and rec["sender_name"] == "Ana Pérez"
    assert rec["subject"] == "Informe de marzo ñ" and rec["message_id"] == "informe@example.org"
    assert set(rec["recipients"].split(",")) == {"isaac@example.net", "luis@example.org"}
    assert b"\r\nBcc: Oculto <bcc@example.net>\r\n" in c.data
    assert message.ts(rec["date"]) == "2003-03-03 10:00:00"
    names = sorted(a["filename"] for a in rec["attachments"])
    assert names == ["Reenviado.eml", "informe.pdf", "notas.txt"]
    pdf = [a for a in rec["attachments"] if a["filename"] == "informe.pdf"][0]
    assert pdf["hash"] == message.blake(b"%PDF-1.4 synthetic\n" * 300)
    assert len(rec["embedded"]) == 1
    inner = message.parse(rec["embedded"][0], {})
    assert inner["sender"] == "luis@example.org" and inner["subject"] == "Reenviado"


def test_msg_with_internet_headers_keeps_them():
    headers = ("Received: from mx.example.org by mail.example.net; Mon, 3 Mar 2003 10:00:30 +0100\r\n"
               "From: Ana <ana@example.org>\r\nTo: isaac@example.net\r\nSubject: Con cabeceras\r\n"
               "Date: Mon, 3 Mar 2003 11:00:00 +0100\r\nMessage-ID: <cab@example.org>\r\nMIME-Version: 1.0\r\n"
               "Content-Type: multipart/mixed;\r\n\tboundary=\"viejo\"\r\n\r\n")
    c = outlook.convert(og.msg("Con cabeceras", headers=headers, body="cuerpo", sent=T0))
    head = c.data.split(b"\r\n\r\n", 1)[0]
    assert b"Received: from mx.example.org" in head and b"Date: Mon, 3 Mar 2003 11:00:00 +0100" in head
    assert b"viejo" not in head and head.count(b"MIME-Version") == 1 and head.count(b"Subject:") == 1
    assert message.parse(c.data, {})["message_id"] == "cab@example.org"


def test_unreadable_msg_is_kept_with_a_stand_in():
    r = importer.read_msg("roto.msg", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100)
    assert r.original.startswith(b"\xd0\xcf") and r.truncated.startswith("unreadable .msg")
    assert b"roto.msg" in r.data
    other = importer.read_msg("otro.msg", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\1" * 100)
    assert message.parse(r.data, {})["hash"] != message.parse(other.data, {})["hash"]


# ---------------------------------------------------------------- Outlook Express
def test_dbx_messages_as_they_came_in():
    got = list(readers.read_dbx(io.BytesIO(oe_folder())))
    assert [g.data for g in got] == [raw(1), raw(2, "Largo " + "x" * 1500), raw(3)]   # the one never downloaded: out
    assert got[0].envelope == T0 + 60 and got[0].flags == "dbx:81"
    assert all(g.locator.startswith("@") and not g.truncated for g in got)
    assert list(readers.read_dbx(io.BytesIO(og.dbx([(raw(1), T0, 0)], folders=True)))) == []
    with pytest.raises(readers.DbxError):
        list(readers.read_dbx(io.BytesIO(b"\0" * 0x300)))
    # A broken chain gives what was read and says so
    data = bytearray(oe_folder())
    first = int(got[1].locator[1:])
    data[first + 12:first + 16] = (first + 3).to_bytes(4, "little")
    broken = [g for g in readers.read_dbx(io.BytesIO(bytes(data))) if g.locator == got[1].locator][0]
    assert broken.truncated == "damaged block chain" and len(broken.data) == 0x200


# ---------------------------------------------------------------- import, verify, export
@pytest.fixture
def outlook_tree(tmp_path):
    r = tmp_path / "copia"
    oe = r / "Outlook Express" / "Identities"
    w(oe / "Bandeja de entrada.dbx", oe_folder())
    w(oe / "Folders.dbx", og.dbx([], folders=True))
    w(r / "Exportado" / "informe.msg", sample_msg())
    w(r / "Exportado" / "corto.msg", og.msg("Corto", sender=("Luis Gil", "luis@example.org"),
                                            recipients=[(1, "Isaac", "isaac@example.net")], body="Vale", sent=T0))
    w(r / "Exportado" / "roto.msg", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600)
    w(r / "Traducciones" / "es.msg", b"msgid \"hola\"\nmsgstr \"hola\"\n")     # not Outlook: left alone
    return r


def test_import_verify_export(tmp_path, outlook_tree, capsys):
    before = snapshot(str(outlook_tree))
    specs = importer.find_sources([str(outlook_tree)])
    assert sorted((s.format, s.folder(), len(s.items)) for s in specs) == [
        ("dbx", "Bandeja de entrada", 1), ("msg", "Exportado", 3)]
    a = Archive(str(tmp_path / "arch"), create=True)
    importer.import_sources(a, specs, quiet=True)
    analyze.analyze(a.con)
    assert snapshot(str(outlook_tree)) == before
    subjects = {s for (s,) in a.con.execute("SELECT subject FROM messages")}
    assert {"Nota 1", "Nota 2", "Nota 3", "Informe de marzo ñ", "Corto", "Reenviado"} <= subjects
    assert "(unreadable .msg file roto.msg)" in subjects
    originals = dict(a.con.execute("SELECT locator, original FROM copies WHERE original IS NOT NULL"))
    assert set(originals) == {"informe.msg", "corto.msg", "roto.msg"}
    assert a.get_blob(originals["informe.msg"]) == sample_msg()
    assert ops.verify(a) == 0
    assert "Original .msg files kept: 3, missing: 0" in capsys.readouterr().out
    # The original is never offered for removal, even when a message carries the same file as an attachment
    p = detach.plan(a.con, [originals["corto.msg"]])
    assert p["count"] == 0
    # Read again: nothing changed, nothing read
    ix = importer.import_sources(a, importer.find_sources([str(outlook_tree)]), quiet=True)
    assert ix.n == 0
    out = tmp_path / "eml"
    ops.export_eml(a, str(out))
    files = sorted(os.listdir(str(out)))
    msgs = [f for f in files if f.endswith(".msg")]
    assert len(msgs) == 3
    assert sorted(open(str(out / f), "rb").read() for f in msgs) == sorted(
        open(str(outlook_tree / "Exportado" / n), "rb").read() for n in ("informe.msg", "corto.msg", "roto.msg"))
    a.close()


def test_archivero_list_and_receipt(tmp_path, outlook_tree, capsys):
    db = tmp_path / "inventory.db"
    con = sqlite3.connect(str(db))
    con.executescript(MAIL_SOURCES)
    dbx = str(outlook_tree / "Outlook Express" / "Identities" / "Bandeja de entrada.dbx")
    con.execute("INSERT INTO mail_sources(container, path, format, n_files, full_hash, newest) VALUES('',?,?,1,?,?)",
                (dbx, "dbx", blake(oe_folder()), os.path.getmtime(dbx)))
    con.execute("INSERT INTO mail_sources(container, path, format, n_files) VALUES('',?,?,3)",
                (str(outlook_tree / "Exportado"), "msg"))
    # a .dbx inside an archive, copied to the inbox by archivero
    inbox = tmp_path / "inbox"
    slot = "viejo.zip-0123456789ab"
    staged = slot + "/OE/Enviados.dbx"
    sent = og.dbx([(raw(7), T0, 0)])
    w(inbox / staged, sent)
    w(inbox / handoff.MANIFEST, json.dumps({
        "container": "/nas/viejo.zip", "path": "OE/Enviados.dbx", "format": "dbx", "inbox": staged,
        "files": [{"inner": "OE/Enviados.dbx", "staged": staged, "size": len(sent), "blake2b": blake(sent)}]}) + "\n")
    con.execute("INSERT INTO mail_sources(container, path, format, n_files) VALUES(?,?,?,1)",
                ("/nas/viejo.zip", "OE/Enviados.dbx", "dbx"))
    con.commit()
    con.close()

    arch = str(tmp_path / "arch")
    cli.main(["--archive", arch, "import", "--inventory", str(db), "--inbox", str(inbox)])
    out = capsys.readouterr().out
    assert "format not read yet" not in out
    a = Archive(arch)
    assert a.con.execute("SELECT content_hash FROM sources WHERE format='dbx' AND origin_container=''").fetchone()[0] \
        == blake(oe_folder())
    assert ops.backup(a, str(tmp_path / "copia-archivo")) == 0
    data = handoff.make_receipt(a, str(tmp_path / "recibo.json"), quiet=True)
    boxes = {(b["container"], os.path.basename(b["path"]), b["format"]): b for b in data["mailboxes"]}
    assert set(boxes) == {("", "Bandeja de entrada.dbx", "dbx"), ("", "Exportado", "msg"),
                          ("/nas/viejo.zip", "Enviados.dbx", "dbx")}
    assert boxes[("", "Bandeja de entrada.dbx", "dbx")]["messages"] == 3
    assert boxes[("/nas/viejo.zip", "Enviados.dbx", "dbx")]["files"][0]["path"] == "OE/Enviados.dbx"
    msg_files = boxes[("", "Exportado", "msg")]["files"]
    assert sorted(os.path.basename(f["path"]) for f in msg_files) == ["corto.msg", "informe.msg", "roto.msg"]
    assert all(f["blake2b"] == blake(open(f["path"], "rb").read()) for f in msg_files)
    a.close()


def test_old_archive_gains_the_originals_column(tmp_path):
    a = Archive(str(tmp_path / "old"), create=True)
    a.con.execute("DROP INDEX idx_copies_original")
    a.con.execute("ALTER TABLE copies DROP COLUMN original")
    a.set_meta("schema_version", 5)
    a.con.commit()
    a.close()
    b = Archive(str(tmp_path / "old"))
    assert "original" in {r[1] for r in b.con.execute("PRAGMA table_info(copies)")}
    assert b.get_meta("schema_version") == "6"
    b.close()
