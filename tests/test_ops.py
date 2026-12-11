import os

import pytest
from conftest import make_archive

from bitacora import importer, ops
from bitacora.store import Archive


def test_export_mbox_then_check(tmp_path, archive, tree):
    out = str(tmp_path / "all.mbox")
    n = ops.export_mbox(archive, out)
    assert n == archive.con.execute("SELECT count(*) FROM messages WHERE hidden=0 AND all_deleted=0 AND "
                                    "embedded_in IS NULL").fetchone()[0]
    total, found, missing = ops.check(archive, [out])
    assert total == n and not missing
    with pytest.raises(SystemExit):
        ops.export_mbox(archive, out)


def test_exported_mbox_imports_as_the_same_messages(tmp_path, archive):
    out = str(tmp_path / "all.mbox")
    ops.export_mbox(archive, out, with_deleted=True)
    b = make_archive(tmp_path / "b", out)
    mine = {r[0] for r in archive.con.execute(
        "SELECT copy_hash FROM copies c JOIN messages m ON m.hash=c.hash WHERE m.hidden=0")}
    theirs = {r[0] for r in b.con.execute("SELECT copy_hash FROM copies")}
    assert theirs <= mine
    assert ops.verify(b) == 0
    b.close()


def test_export_eml(tmp_path, archive):
    d = str(tmp_path / "eml")
    n = ops.export_eml(archive, d, folder="Inbox")
    assert n == len(os.listdir(d)) and n > 5
    total, found, missing = ops.check(archive, [d])
    assert not missing


def test_check_reports_missing(tmp_path, archive):
    p = tmp_path / "new.mbox"
    p.write_bytes(b"From - Mon Jan 12 10:00:00 2004\nMessage-ID: <zz@example.org>\nFrom: z@example.org\n"
                  b"Subject: nuevo\n\nhola\n")
    total, found, missing = ops.check(archive, [str(p)])
    assert (total, found, len(missing)) == (1, 0, 1)


def test_backup_is_incremental_and_verified(tmp_path, archive):
    dest = str(tmp_path / "backup")
    assert ops.backup(archive, dest) == 0
    assert ops.backup(archive, dest) == 0
    b = Archive(dest)
    assert b.con.execute("SELECT count(*) FROM copies").fetchone()[0] == \
        archive.con.execute("SELECT count(*) FROM copies").fetchone()[0]
    b.close()


def test_verify_finds_a_damaged_blob(tmp_path, tree):
    a = make_archive(tmp_path / "a", tree + "/big")
    (h,) = a.con.execute("SELECT hash FROM blobs").fetchone()
    with open(a.blob_path(h), "r+b") as f:
        f.seek(100)
        f.write(b"XX")
    assert ops.verify(a) > 0
    a.close()


def test_stats_have_no_names(capsys, archive):
    ops.stats(archive)
    out = capsys.readouterr().out
    for word in ("example", "Cena", "Ana", "Inbox", "/"):
        assert word not in out.replace("MB/", "")


def test_import_again_reads_nothing(archive, tree):
    ix = importer.import_sources(archive, importer.find_sources([tree]), quiet=True)
    assert ix.n == 0
