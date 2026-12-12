import os
import sqlite3

from conftest import by_subject, make_archive, snapshot

from bitacora import importer, ops


def test_sources_are_never_changed(tmp_path, tree):
    before = snapshot(tree)
    a = make_archive(tmp_path / "a", tree)
    ops.export_mbox(a, str(tmp_path / "out.mbox"))
    ops.check(a, [tree])
    a.close()
    assert snapshot(tree) == before


def test_every_format_is_found(archive):
    fmts = dict(archive.con.execute("SELECT format, count(*) FROM sources GROUP BY 1"))
    assert fmts == {"mbox": 5, "emlx": 1, "maildir": 1, "eml": 1}
    zipped = archive.con.execute("SELECT folder, n_copies FROM sources WHERE inner_path<>''").fetchall()
    assert zipped == [("Archivo", 2)]
    assert archive.con.execute("SELECT count(*) FROM sources WHERE path LIKE '%.msf'").fetchone()[0] == 0


def test_every_copy_rebuilds_byte_for_byte(archive):
    assert ops.verify(archive) == 0
    for skel, raw_hash in archive.con.execute("SELECT skeleton, raw_hash FROM copies"):
        assert importer.message.blake(archive.rebuild_copy(skel)) == raw_hash


def test_attachments_stored_once(archive):
    assert archive.con.execute("SELECT count(*) FROM blobs").fetchone()[0] == 3
    pdf = archive.con.execute("SELECT size, stored FROM blobs WHERE kind='pdf'").fetchone()
    assert pdf[0] > 1024 * 1024 and pdf[1] <= pdf[0]
    copies_bytes = archive.con.execute("SELECT sum(size) FROM copies").fetchone()[0]
    stored = (archive.con.execute("SELECT sum(stored) FROM blobs").fetchone()[0] +
              archive.con.execute("SELECT sum(length(data)) FROM skeletons").fetchone()[0])
    assert stored < copies_bytes / 3


def test_dates(archive):
    assert by_subject(archive, "Feliz 2000")["date"].startswith("1999-12-31 23:10")
    g = by_subject(archive, "Reloj mal")
    assert g["date"].startswith("2004-01-05") and g["date_source"] == "received" and "future" in g["date_flags"]
    h = by_subject(archive, "Sin fecha")
    assert h["date_source"] == "received" and "missing_date" in h["date_flags"]


def test_duplicates(archive):
    a = by_subject(archive, "Cena del viernes")
    assert a["copies"] == 3                        # copy1 Inbox, copy2 Inbox (other storage headers), Apple Mail
    damaged = by_subject(archive, "Cena del viernes", hidden=1)
    assert damaged["canon"] == a["hash"]
    assert by_subject(archive, "Aviso borrado")["all_deleted"] == 1
    assert by_subject(archive, "Factura de abril")["id_conflict"] == 1


def test_threads_are_checked(archive):
    a = by_subject(archive, "Cena del viernes")
    c = by_subject(archive, "Re: Cena del viernes")
    assert c["parent"] == a["hash"] and c["thread"] == a["hash"]
    d = by_subject(archive, "Ofertas de verano")
    assert d["parent"] is None and "subject and people differ" in d["thread_note"]
    assert by_subject(archive, "Factura de abril")["parent"] is None


def test_zip_in_zip_attachment_listed(archive):
    members = dict(archive.con.execute("SELECT inner_path, depth FROM attachment_members"))
    assert members["viaje/fotos.zip/fotos/playa.jpg"] == 2
    photo = archive.con.execute("SELECT hash FROM attachment_members WHERE inner_path LIKE '%playa.jpg'").fetchone()
    k = archive.con.execute("SELECT a.hash FROM attachments a JOIN messages m ON m.hash=a.message "
                            "WHERE m.subject='La foto de la playa'").fetchone()
    assert photo == k


def test_encoded_words(archive):
    m = by_subject(archive, "Reunión de mañana")
    assert m["sender_name"] == "José Muñoz"


def test_unchanged_sources_are_skipped_and_changed_ones_kept(tmp_path, tree):
    import shutil
    src = tmp_path / "src"
    shutil.copytree(tree + "/copy1", src)
    a = make_archive(tmp_path / "a", src)
    n = a.con.execute("SELECT count(*) FROM copies").fetchone()[0]
    ix = importer.import_sources(a, importer.find_sources([str(src)]), quiet=True)
    assert ix.n == 0
    inbox = src / "Mail" / "Local Folders" / "Inbox"
    data = inbox.read_bytes()
    cut = data.index(b"From - ", 10)
    inbox.write_bytes(data[cut:])                     # as if Thunderbird compacted the folder
    ix = importer.import_sources(a, importer.find_sources([str(src)]), quiet=True)
    assert ix.n == 11 and ix.new == 0
    assert a.con.execute("SELECT count(*) FROM copies").fetchone()[0] == n + 11
    assert a.con.execute("SELECT count(*) FROM sources").fetchone()[0] == 2
    a.close()


def test_inventory_is_read_only(tmp_path, tree):
    db = tmp_path / "inventory.db"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE files (path TEXT, dir TEXT, name TEXT, ext TEXT, size INTEGER, mtime REAL, subtype TEXT,
                            category TEXT);
        CREATE TABLE containers (path TEXT, format TEXT, status TEXT);
        CREATE TABLE members (container TEXT, inner_path TEXT, name TEXT, ext TEXT, size INTEGER, mtime REAL,
                              subtype TEXT, category TEXT, is_dir INTEGER, encrypted INTEGER);
    """)
    for root, _, files in os.walk(tree):
        for f in files:
            p = os.path.join(root, f)
            ext = f.rsplit(".", 1)[-1].lower() if "." in f else ""
            sub = "mbox" if f in ("Inbox", "Damaged") else None
            con.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?,?)", (p, root, f, ext, os.path.getsize(p),
                        os.path.getmtime(p), sub, "email" if sub else None))
    con.execute("INSERT INTO containers VALUES(?, 'zip', 'listed')", (tree + "/zipped.zip",))
    con.execute("INSERT INTO members VALUES(?, 'backup/Mail/Archivo', 'Archivo', '', 10, 0, 'mbox', 'email', 0, 0)",
                (tree + "/zipped.zip",))
    con.execute("INSERT INTO containers VALUES('/x/old.7z', '7z', 'listed')")
    con.execute("INSERT INTO members VALUES('/x/old.7z', 'a/Inbox', 'Inbox', '', 10, 0, 'mbox', 'email', 0, 0)")
    con.commit()
    con.close()
    before = snapshot(str(tmp_path))
    specs, later = importer.inventory_sources(str(db))
    assert snapshot(str(tmp_path)) == before
    assert later == {"7z": 1}
    kinds = sorted(s.format for s in specs)
    assert kinds == ["eml", "emlx", "maildir", "mbox", "mbox", "mbox", "mbox", "mbox"]
