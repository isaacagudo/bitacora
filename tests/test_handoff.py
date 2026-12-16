"""Mail handed over by archivero (its mail_sources list and inbox folder) and the receipt handed back
(ADR 0009). The inventory and the inbox are built here as archivero writes them; synthetic mail only."""

import hashlib
import json
import os
import sqlite3

import mailgen
import pytest
from conftest import snapshot

from bitacora import analyze, cli, handoff, importer, ops
from bitacora.store import SCHEMA_VERSION, Archive


def m(n, subj=None):
    return mailgen.msg("h%d@example.org" % n, "Ana <ana@example.org>", "isaac@example.net", subj or "Nota %d" % n,
                       "Mon, 3 Mar 2003 10:%02d:00 +0100" % n, "Texto %d" % n)


def mbox_bytes(*ns):
    return "".join("From - Mon Mar  3 10:00:00 2003\n%s\n" % m(n) for n in ns).encode()


def blake(data):
    return hashlib.blake2b(data, digest_size=20).hexdigest()


def w(path, data):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(str(path), "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())


MAIL_SOURCES = """
CREATE TABLE mail_sources (container TEXT NOT NULL DEFAULT '', path TEXT NOT NULL, format TEXT NOT NULL,
    found_by TEXT, profile TEXT, n_files INTEGER, bytes INTEGER, newest REAL, oldest REAL, full_hash TEXT,
    fingerprint TEXT, note TEXT, found_at REAL, PRIMARY KEY (container, path));
"""


@pytest.fixture
def backup_tree(tmp_path):
    """A backup with mailboxes on disk, an archive with two more (already copied to an inbox by archivero),
    and the inventory archivero would write for it."""
    r = tmp_path / "nas"
    w(r / "Varios" / "correo_viejo", mbox_bytes(1, 2, 3))          # mbox without extension
    w(r / "Copia" / "correo_viejo", mbox_bytes(1, 2, 3))           # the same bytes elsewhere
    w(r / "Maildir" / "cur" / "1046685600.M1P1.host:2,S", m(4))
    w(r / "mh" / "inbox" / "1", m(5))
    w(r / "mh" / "inbox" / "2", m(6))
    w(r / "Outlook" / "archive.pst", b"!BDN" + b"\0" * 600)
    inbox = tmp_path / "inbox"
    slot = "old.tar.gz-0123456789ab"
    w(inbox / slot / "home" / "Mail" / "Enviados", mbox_bytes(7, 8))
    w(inbox / slot / "home" / "Maildir" / "cur" / "1046685601.M2P1.host:2,S", m(9))
    manifest = [
        {"container": "/nas/Backups/old.tar.gz", "path": "home/Mail/Enviados", "format": "mbox",
         "inbox": slot + "/home/Mail/Enviados",
         "files": [{"inner": "home/Mail/Enviados", "staged": slot + "/home/Mail/Enviados",
                    "size": len(mbox_bytes(7, 8)), "blake2b": blake(mbox_bytes(7, 8)), "mtime": None}]},
        {"container": "/nas/Backups/old.tar.gz", "path": "home/Maildir", "format": "maildir",
         "inbox": slot + "/home/Maildir",
         "files": [{"inner": "home/Maildir/cur/1046685601.M2P1.host:2,S",
                    "staged": slot + "/home/Maildir/cur/1046685601.M2P1.host:2,S", "size": len(m(9)),
                    "blake2b": blake(m(9).encode()), "mtime": None}]},
    ]
    w(inbox / handoff.MANIFEST, "".join(json.dumps(e) + "\n" for e in manifest))
    db = tmp_path / "inventory.db"
    con = sqlite3.connect(str(db))
    con.executescript(MAIL_SOURCES)
    rows = [("", str(r / "Varios" / "correo_viejo"), "mbox", 1, blake(mbox_bytes(1, 2, 3))),
            ("", str(r / "Copia" / "correo_viejo"), "mbox", 1, blake(mbox_bytes(1, 2, 3))),
            ("", str(r / "Maildir"), "maildir", 1, None),
            ("", str(r / "mh" / "inbox"), "mh", 2, None),
            ("", str(r / "Outlook" / "archive.pst"), "pst", 1, None),
            ("/nas/Backups/old.tar.gz", "home/Mail/Enviados", "mbox", 1, None),
            ("/nas/Backups/old.tar.gz", "home/Maildir", "maildir", 1, None),
            ("/nas/Backups/old.tar.gz", "home/Mail/Papelera", "mbox", 1, None)]   # not in the inbox yet
    for c, p, fmt, n, h in rows:
        newest = os.path.getmtime(p) if not c and fmt == "mbox" else None
        con.execute("INSERT INTO mail_sources(container, path, format, n_files, full_hash, newest) "
                    "VALUES(?,?,?,?,?,?)", (c, p, fmt, n, h, newest))
    con.commit()
    con.close()
    return r, str(db), str(inbox)


def test_inventory_and_inbox_are_read_in_batches(tmp_path, backup_tree, capsys):
    r, db, inbox = backup_tree
    before = snapshot(str(tmp_path))
    arch = str(tmp_path / "archive")
    cli.main(["--archive", arch, "import", "--inventory", db, "--inbox", inbox, "--max-sources", "2"])
    out = capsys.readouterr().out
    assert "1 mailboxes pst (format not read yet)" in out
    assert "1 mailboxes inside archives (not in the inbox yet" in out
    assert "6 to read now, " not in out and "2 to read now, 4 left for the next run" in out
    cli.main(["--archive", arch, "sources", "--pending", "--inventory", db, "--inbox", inbox])
    assert "Mailboxes not read yet: 4" in capsys.readouterr().out
    cli.main(["--archive", arch, "import", "--inventory", db, "--inbox", inbox])
    out = capsys.readouterr().out
    assert "1 mailboxes had the same bytes" in out
    # Nothing in the backup, the inventory or the inbox changed (except what this test created inside tmp_path)
    after = snapshot(str(tmp_path))
    assert {k: v for k, v in after.items() if not k.startswith(arch)} == before

    a = Archive(arch)
    rows = a.con.execute("SELECT format, origin_container, origin_path, origin_inbox, note FROM sources "
                         "ORDER BY id").fetchall()
    assert len(rows) == 6
    tar = [x for x in rows if x[1]]
    assert {(x[0], x[2]) for x in tar} == {("mbox", "home/Mail/Enviados"), ("maildir", "home/Maildir")}
    assert all(x[3] == os.path.abspath(inbox) for x in tar)
    assert [x[4] for x in rows if x[4]] == ["same bytes as source 1, not read again"]
    subjects = {s for (s,) in a.con.execute("SELECT subject FROM messages")}
    assert subjects == {"Nota %d" % i for i in range(1, 10)}
    # The copy recorded without reading has its own copies, so both places are known
    n = a.con.execute("SELECT count(*) FROM copies c JOIN sources s ON s.id=c.source "
                      "WHERE s.origin_path LIKE '%correo_viejo'").fetchone()[0]
    assert n == 6
    folders = {f for (f,) in a.con.execute("SELECT folder FROM sources")}
    assert "Enviados" in folders and "inbox" in folders
    a.close()


def test_receipt_needs_a_verified_backup_and_leaves_out_changed_mailboxes(tmp_path, backup_tree, capsys):
    r, db, inbox = backup_tree
    a = Archive(str(tmp_path / "archive"), create=True)
    specs, _ = handoff.inventory_mail(db, inbox=inbox)
    importer.import_sources(a, specs, quiet=True)
    analyze.analyze(a.con)
    with pytest.raises(SystemExit):
        handoff.make_receipt(a, str(tmp_path / "r0.json"), quiet=True)
    assert ops.backup(a, str(tmp_path / "copy")) == 0
    # A mailbox that received mail after it was read is left out
    with open(str(r / "Maildir" / "cur" / "1046685600.M1P1.host:2,S"), "ab") as f:
        f.write(b"\nmore\n")
    data = handoff.make_receipt(a, str(tmp_path / "r1.json"))
    out = capsys.readouterr().out
    assert "left out: 1 changed since it was read" in out
    boxes = {(b["container"], b["path"]): b for b in data["mailboxes"]}
    assert len(boxes) == 5
    v = boxes[("", str(r / "Varios" / "correo_viejo"))]
    assert v["messages"] == 3 and v["format"] == "mbox"
    assert v["files"] == [{"path": str(r / "Varios" / "correo_viejo"), "size": len(mbox_bytes(1, 2, 3)),
                           "blake2b": blake(mbox_bytes(1, 2, 3))}]
    mh = boxes[("", str(r / "mh" / "inbox"))]
    assert mh["messages"] == 2 and len(mh["files"]) == 2
    md = boxes[("/nas/Backups/old.tar.gz", "home/Maildir")]
    assert md["files"] == [{"path": "home/Maildir/cur/1046685601.M2P1.host:2,S",
                            "inner": "home/Maildir/cur/1046685601.M2P1.host:2,S", "size": len(m(9)),
                            "blake2b": blake(m(9).encode())}]
    with open(str(tmp_path / "r1.json"), encoding="utf-8") as f:
        assert json.load(f)["bitacora_receipt"] == 1
    with pytest.raises(SystemExit):                 # never over an existing file
        handoff.make_receipt(a, str(tmp_path / "r1.json"), quiet=True)
    # Mail read after the last backup is left out until the next one
    w(r / "Nuevo" / "1", m(10))
    importer.import_sources(a, [handoff.disk_spec(str(r / "Nuevo"), "mh")], quiet=True)
    data = handoff.make_receipt(a, str(tmp_path / "r2.json"), quiet=True)
    assert ("", str(r / "Nuevo")) not in {(b["container"], b["path"]) for b in data["mailboxes"]}
    a.close()


def test_receipt_leaves_out_messages_not_in_the_archive(tmp_path, backup_tree):
    r, db, inbox = backup_tree
    a = Archive(str(tmp_path / "archive"), create=True)
    spec = handoff.disk_spec(str(r / "mh" / "inbox"), "mh")
    importer.import_sources(a, [spec], quiet=True)
    ops.backup(a, str(tmp_path / "copy"))
    a.con.execute("DELETE FROM copies WHERE locator='2'")
    a.con.execute("DELETE FROM messages WHERE subject='Nota 6'")
    a.con.commit()
    data = handoff.make_receipt(a, str(tmp_path / "r.json"), quiet=True)
    assert data["mailboxes"] == []
    a.close()


def test_old_archive_gains_the_columns(tmp_path, backup_tree):
    r, db, inbox = backup_tree
    a = Archive(str(tmp_path / "old"), create=True)
    a.con.execute("DROP TABLE backups")
    a.con.execute("DROP INDEX idx_sources_content")
    a.con.executescript("""
        CREATE TABLE s2 AS SELECT id, path, inner_path, format, folder, size, mtime, fingerprint, n_copies,
            n_deleted, n_unique, n_elsewhere, n_doubtful, date_min, date_max, status, note, imported_at FROM sources;
        DROP TABLE sources; ALTER TABLE s2 RENAME TO sources;""")
    a.set_meta("schema_version", 4)
    a.con.commit()
    a.close()
    b = Archive(str(tmp_path / "old"))
    assert b.get_meta("schema_version") == str(SCHEMA_VERSION)
    importer.import_sources(b, [handoff.disk_spec(str(r / "mh" / "inbox"), "mh")], quiet=True)
    assert b.con.execute("SELECT origin_path FROM sources").fetchone()[0] == str(r / "mh" / "inbox")
    b.close()
