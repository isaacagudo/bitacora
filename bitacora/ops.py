"""Commands that read the archive: check, export, verify, backup and the numbers-only stats.

Each one writes only to the place it is given (an export file or folder, a backup folder) and
never over a file that is already there.
"""

import os
import shutil
import sqlite3
import sys
import tempfile
import time
from collections import defaultdict

from . import handoff, importer, message, readers
from .store import DB_NAME, Archive


# ---------------------------------------------------------------- check
def check(archive, paths, show=20, cfg=None):
    """Is every message under paths in the archive? Returns (total, found, missing list).

    For use before deleting mail anywhere else: export the mail from the server or the mail
    program, then check the export. A message counts as archived when an identical copy is stored
    (same bytes once the headers mail programs add on saving are set aside) or the same message is
    (same sender, recipients, subject, date, Message-ID, text and attachments).
    """
    con = archive.con
    specs = importer.find_sources(paths)
    total = found = 0
    missing = []
    for spec, raw in importer.read_specs(specs):
        total += 1
        ok, rec = handoff.held(con, raw, cfg)
        if ok:
            found += 1
            continue
        where = spec.path + ("!" + spec.inner if spec.inner else "")
        missing.append((where, raw.locator, rec and message.ts(rec["date"]), rec and rec["sender"],
                        rec and rec["subject"]))
    print("Messages checked: %d; in the archive: %d; NOT in the archive: %d" % (total, found, len(missing)))
    for where, loc, date, sender, subject in missing[:show]:
        print("  missing: %s %s | %s | %s | %s" % (where, loc, date or "-", sender or "-", (subject or "")[:80]))
    if len(missing) > show:
        print("  ... and %d more (--show N to list more)" % (len(missing) - show))
    if missing:
        print("Import them first: bitacora import %s" % " ".join(paths))
    return total, found, missing


# ---------------------------------------------------------------- export
def _selection(con, source=None, folder=None, with_hidden=False, with_deleted=False, query=None):
    if query:
        from . import search
        wanted = {r["hash"] for r in search.search(con, query, limit=100_000_000)}
        return [r for r in _selection(con, source, folder, with_hidden, with_deleted) if r[0] in wanted]
    return list(_selection_rows(con, source, folder, with_hidden, with_deleted))


def _selection_rows(con, source=None, folder=None, with_hidden=False, with_deleted=False):
    where = ["m.embedded_in IS NULL"]
    args = []
    if not with_hidden:
        where.append("m.hidden=0")
    if not with_deleted:
        where.append("m.all_deleted=0")
    if source is not None:
        where.append("m.hash IN (SELECT hash FROM copies WHERE source=?)")
        args.append(source)
    if folder is not None:
        where.append("m.hash IN (SELECT c.hash FROM copies c JOIN sources s ON s.id=c.source WHERE s.folder=?)")
        args.append(folder)
    return con.execute(
        "SELECT m.hash, m.date, m.sender, (SELECT c.skeleton FROM copies c JOIN sources s ON s.id=c.source "
        "WHERE c.hash=m.hash ORDER BY c.deleted, coalesce(c.damage,'')<>'', s.imported_at DESC LIMIT 1) "
        "FROM messages m WHERE " + " AND ".join(where) + " ORDER BY m.date IS NULL, m.date, m.hash", args)


def _from_line(sender, date):
    t = time.gmtime(message_epoch(date)) if date else time.gmtime(0)
    return b"From %s %s\n" % ((sender or "MAILER-DAEMON").encode("ascii", "replace"),
                              time.strftime("%a %b %d %H:%M:%S %Y", t).encode())


def message_epoch(s):
    import calendar
    return calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M:%S"))


def _quote(data):
    """mbox quoting as Thunderbird writes it: a line starting with "From " gets a ">"."""
    if not (data.startswith(b"From ") or b"\nFrom " in data):
        return data
    lines = data.split(b"\n")
    return b"\n".join(b">" + ln if ln.startswith(b"From ") else ln for ln in lines)


def _new_file(path):
    if os.path.exists(path):
        sys.exit("%s already exists: bitacora never writes over a file." % path)
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".bitacora-")
    return os.fdopen(fd, "wb"), tmp


def export_mbox(archive, out, **sel):
    """One mbox file with one copy of each selected message, oldest first; read back and compared."""
    f, tmp = _new_file(out)
    expected = []
    with f:
        for h, date, sender, skel in _selection(archive.con, **sel):
            data = archive.message_bytes(skel)[0]
            eol = b"\r\n" if data.endswith(b"\r\n") else b"\n"
            f.write(_from_line(sender, date))
            f.write(_quote(data))
            if not data.endswith(b"\n"):
                f.write(eol)
            f.write(eol)
            expected.append(message.blake(message.normalized_bytes(data)))
        f.flush()
        os.fsync(f.fileno())
    with open(tmp, "rb") as f:
        got = [message.blake(message.normalized_bytes(r.data)) for r in readers.read_mbox(f, 1 << 62)]
    if got != expected:
        os.unlink(tmp)
        sys.exit("Export read back differently (%d messages written, %d read): nothing was written." % (
            len(expected), len(got)))
    os.replace(tmp, out)
    print("Exported %d messages to %s (read back and checked)." % (len(expected), out))
    return len(expected)


def _write_checked(path, data):
    f, tmp = _new_file(path)
    with f:
        f.write(data)
    with open(tmp, "rb") as g:
        if message.blake(g.read()) != message.blake(data):
            os.unlink(tmp)
            sys.exit("%s read back differently: stopped." % path)
    os.replace(tmp, path)


def export_eml(archive, out_dir, **sel):
    """One .eml file per selected message, named by date and hash. A message read from an Outlook .msg file also
    gets that file back, byte for byte, next to it (ADR 0010)."""
    os.makedirs(out_dir, exist_ok=True)
    n = originals = 0
    for h, date, sender, skel in _selection(archive.con, **sel):
        stamp = date.replace("-", "").replace(":", "").replace(" ", "_") if date else "undated"
        path = os.path.join(out_dir, "%s_%s.eml" % (stamp, h[:12]))
        _write_checked(path, archive.message_bytes(skel)[0])
        n += 1
        row = archive.con.execute("SELECT original FROM copies WHERE hash=? AND original IS NOT NULL "
                                  "ORDER BY source LIMIT 1", (h,)).fetchone()
        data = archive.get_blob(row[0]) if row else None
        if data is not None:
            _write_checked(path[:-4] + ".msg", data)
            originals += 1
    print("Exported %d messages to %s%s." % (n, out_dir, " (and %d original .msg files)" % originals
                                             if originals else ""))
    return n


# ---------------------------------------------------------------- verify
def verify(archive, quiet=False):
    """Rebuild every stored copy and read every blob; returns the number of problems.

    A copy whose attachments were removed (ADR 0008) is still rebuilt byte for byte while they are in the trash;
    once they are purged, the rest of the copy (its skeleton) is checked against its hash instead."""
    from .skeleton import blake as _blake
    con = archive.con
    bad_blobs = []
    removed = dict(con.execute("SELECT blob, purged_at FROM removals").fetchall())
    rows = con.execute("SELECT hash FROM blobs").fetchall()
    for i, (h,) in enumerate(rows, 1):
        data = archive.get_blob(h, trash=h in removed)
        if data is None or message.blake(data) != h:
            bad_blobs.append(h)
    bad = set(bad_blobs)
    bad_copies = trimmed = 0
    n = 0
    for skel, raw_hash, count in con.execute(
            "SELECT skeleton, raw_hash, count(*) FROM copies GROUP BY skeleton, raw_hash").fetchall():
        n += 1
        try:
            data = archive.original_copy(skel)
        except KeyError:            # an attachment was purged: check what is left
            row = con.execute("SELECT data FROM skeletons WHERE hash=?", (skel,)).fetchone()
            import zlib
            if row is not None and _blake(zlib.decompress(row[0])) == skel:
                trimmed += count
                continue
            data = None
        except Exception:
            data = None
        if data is None or message.blake(data) != raw_hash:
            bad_copies += count
    copies = con.execute("SELECT count(*) FROM copies").fetchone()[0]
    originals = con.execute("SELECT count(DISTINCT original) FROM copies WHERE original IS NOT NULL").fetchone()[0]
    lost = con.execute("SELECT count(DISTINCT c.original) FROM copies c LEFT JOIN blobs b ON b.hash=c.original "
                       "WHERE c.original IS NOT NULL AND b.hash IS NULL").fetchone()[0]
    in_trash = sum(1 for v in removed.values() if not v)
    print("Attachments stored: %d (in the trash: %d), unreadable or changed: %d" % (len(rows), in_trash, len(bad)))
    print("Copies: %d (%d distinct), not rebuilt byte for byte: %d" % (copies, n, bad_copies))
    if trimmed:
        print("Copies with removed attachments: %d (the rest of each message checked)" % trimmed)
    if originals:
        print("Original .msg files kept: %d, missing: %d" % (originals, lost))
    problems = len(bad) + bad_copies + lost
    print("Archive OK." if not problems else "PROBLEMS FOUND: restore the archive from a backup.")
    return problems


# ---------------------------------------------------------------- backup
def backup(archive, dest):
    """Copy the archive to dest: the database through SQLite's backup, then the blobs not there yet.

    Blob files are named by their content, so one already in dest with the same size is the same
    file. Nothing in dest is ever deleted; the copy is then verified by rebuilding every message.
    """
    dest = os.path.abspath(os.path.expanduser(dest))
    if dest == archive.path:
        sys.exit("The backup must go to another folder.")
    os.makedirs(os.path.join(dest, "blobs"), exist_ok=True)
    archive.con.commit()
    fd, tmp = tempfile.mkstemp(dir=dest, prefix=".bitacora-db-")
    os.close(fd)
    out = sqlite3.connect(tmp)
    with out:
        archive.con.backup(out)
    out.close()
    state = sqlite3.connect(os.path.join(dest, ".state-tmp"))
    with state:
        archive.con.backup(state, name="st")
    state.close()
    os.replace(os.path.join(dest, ".state-tmp"), os.path.join(dest, "state.db"))
    copied = skipped = 0
    removed = dict(archive.con.execute("SELECT blob, purged_at FROM removals").fetchall())
    for h, stored in archive.con.execute("SELECT hash, stored FROM blobs").fetchall():
        src = archive.blob_path(h)
        dst = os.path.join(dest, "blobs", h[:2], h[2:4], h)
        if h in removed:            # in the trash here: in the trash there too (moved, never deleted)
            src, dst = archive.trash_path(h), os.path.join(dest, "trash", h)
            old = os.path.join(dest, "blobs", h[:2], h[2:4], h)
            if os.path.exists(old) and not os.path.exists(dst):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                os.replace(old, dst)
            if not os.path.exists(src):
                src = archive.blob_path(h)
        if os.path.exists(dst) and os.path.getsize(dst) == stored:
            skipped += 1
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        part = dst + ".part"
        shutil.copyfile(src, part)
        os.replace(part, dst)
        copied += 1
    final = os.path.join(dest, DB_NAME)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(final + suffix):
            os.unlink(final + suffix)
    os.replace(tmp, final)
    print("Backup in %s: database copied, attachments copied %d, already there %d." % (dest, copied, skipped))
    held = lambda h: os.path.exists(os.path.join(dest, "trash", h)) or \
        os.path.exists(os.path.join(dest, "blobs", h[:2], h[2:4], h))  # noqa: E731
    stale = [h for h, purged in removed.items() if purged and held(h)]
    if stale:
        print("The backup still holds %d attachments purged here; they stay until you delete %s/trash and the "
              "matching files yourself (bitacora never deletes in a backup)." % (len(stale), dest))
    b = Archive(dest)
    try:
        problems = verify(b)
    finally:
        b.close()
    handoff.record_backup(archive.con, dest, problems)   # a receipt needs a verified backup (ADR 0009)
    return problems


# ---------------------------------------------------------------- numbers only
def stats(archive):
    """Aggregate numbers, with no names, addresses, subjects or paths: safe to share."""
    con = archive.con
    q = lambda sql, *a: con.execute(sql, a).fetchall()  # noqa: E731
    one = lambda sql, *a: con.execute(sql, a).fetchone()[0]  # noqa: E731
    print("Sources (format, status, count, copies stored, MB):")
    for r in q("SELECT format, status, count(*), sum(n_copies), round(sum(size)/1e6,1) FROM sources "
               "GROUP BY 1,2 ORDER BY 3 DESC"):
        print("  ", r)
    print("Inside zip files: %d sources; read more than once (changed between imports): %d paths" % (
        one("SELECT count(*) FROM sources WHERE inner_path<>''"),
        one("SELECT count(*) FROM (SELECT 1 FROM sources GROUP BY path, inner_path HAVING count(*)>1)")))
    copies = one("SELECT count(*) FROM copies")
    print("Stored copies: %d (marked deleted but still stored: %d, damaged: %d)" % (
        copies, one("SELECT count(*) FROM copies WHERE deleted=1"),
        one("SELECT count(*) FROM copies WHERE coalesce(damage,'')<>''")))
    print("Identical copies: %d distinct (same bytes once storage headers are set aside)" %
          one("SELECT count(DISTINCT copy_hash) FROM copies"))
    top = "embedded_in IS NULL"
    print("Distinct messages: %d by content; %d after merging damaged copies; forwarded inside others: %d" % (
        one("SELECT count(*) FROM messages WHERE " + top),
        one("SELECT count(*) FROM messages WHERE hidden=0 AND " + top),
        one("SELECT count(*) FROM messages WHERE embedded_in IS NOT NULL")))
    print("Messages in more than one source: %d; every copy marked deleted: %d" % (
        one("SELECT count(*) FROM (SELECT m.canon FROM copies c JOIN messages m ON m.hash=c.hash "
            "GROUP BY m.canon HAVING count(DISTINCT c.source)>1)"),
        one("SELECT count(*) FROM messages WHERE all_deleted=1 AND " + top)))
    reasons = defaultdict(int)
    for d, n in q("SELECT damage, count(*) FROM copies WHERE coalesce(damage,'')<>'' GROUP BY 1"):
        for r in d.split(","):
            reasons[r.split(":")[0]] += n
    if reasons:
        print("Damage reasons (copies):")
        for r, n in sorted(reasons.items(), key=lambda x: -x[1]):
            print("   %-40s %d" % (r, n))
    print("Message-ID shared by different messages: %d messages; no Message-ID: %d" % (
        one("SELECT count(*) FROM messages WHERE id_conflict=1"),
        one("SELECT count(*) FROM messages WHERE hidden=0 AND message_id='' AND " + top)))
    print("Threads with more than one message: %d; links accepted %s; messages with a refused link: %d" % (
        one("SELECT count(*) FROM (SELECT thread FROM messages WHERE hidden=0 AND " + top +
            " GROUP BY thread HAVING count(*)>1)"),
        dict(q("SELECT parent_why, count(*) FROM messages WHERE parent IS NOT NULL GROUP BY 1")),
        one("SELECT count(*) FROM messages WHERE thread_note IS NOT NULL")))
    refused = defaultdict(int)
    for (note,) in q("SELECT thread_note FROM messages WHERE thread_note IS NOT NULL"):
        for part in note.split("; "):
            refused[part.split(": ", 1)[-1]] += 1
    for r, n in sorted(refused.items(), key=lambda x: -x[1]):
        print("   refused, %-45s %d" % (r, n))
    print("Date source: %s" % dict(q("SELECT coalesce(date_source,'none'), count(*) FROM messages "
                                     "WHERE hidden=0 AND " + top + " GROUP BY 1")))
    flags = defaultdict(int)
    for f, n in q("SELECT date_flags, count(*) FROM messages WHERE hidden=0 AND " + top +
                  " AND coalesce(date_flags,'')<>'' GROUP BY 1"):
        for x in f.split(","):
            flags[x] += n
    print("Doubtful dates: %s" % dict(sorted(flags.items(), key=lambda x: -x[1])))
    print("Messages per year: %s" % dict(q("SELECT substr(date,1,4), count(*) FROM messages WHERE hidden=0 AND "
                                           + top + " AND date IS NOT NULL GROUP BY 1 ORDER BY 1")))
    print("Attachments: %d (%d distinct, %.1f MB distinct), cut short: %d, kept inside the message text: %d" % (
        one("SELECT count(*) FROM attachments"), one("SELECT count(DISTINCT hash) FROM attachments"),
        (one("SELECT sum(size) FROM (SELECT DISTINCT hash, size FROM attachments)") or 0) / 1e6,
        one("SELECT count(*) FROM attachments WHERE truncated=1"),
        one("SELECT count(*) FROM attachments WHERE stored='inline'")))
    print("Attachment kinds: %s" % dict(q("SELECT coalesce(kind,'other'), count(DISTINCT hash) FROM attachments "
                                          "GROUP BY 1 ORDER BY 2 DESC LIMIT 15")))
    print("Attached archives: %d; files inside: %d (deepest level %s, encrypted %d)" % (
        one("SELECT count(DISTINCT archive) FROM attachment_members"),
        one("SELECT count(*) FROM attachment_members WHERE hash IS NOT NULL"),
        one("SELECT max(depth) FROM attachment_members"),
        one("SELECT count(*) FROM attachment_members WHERE encrypted=1")))
    raw = one("SELECT coalesce(sum(size),0) FROM copies")
    distinct = one("SELECT coalesce(sum(size),0) FROM (SELECT DISTINCT raw_hash, size FROM copies)")
    skel = one("SELECT coalesce(sum(length(data)),0) FROM skeletons")
    blobs = one("SELECT coalesce(sum(stored),0) FROM blobs")
    db = os.path.getsize(archive.db_path)
    print("Space: copies as read %.1f MB (%.1f MB distinct); stored %.1f MB (message text %.1f MB, "
          "attachments %.1f MB); database file %.1f MB" % (raw / 1e6, distinct / 1e6, (skel + blobs) / 1e6,
                                                           skel / 1e6, blobs / 1e6, db / 1e6))
