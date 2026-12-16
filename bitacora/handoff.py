"""Mail handed over by archivero, and the receipt handed back (ADR 0009).

archivero finds every mailbox of a backup and lists it in its inventory (`mail_sources`); the mailboxes inside
archives and disk images it copies to an inbox folder with a manifest (`archivero-inbox.jsonl`). bitácora reads
that list read-only, reads the mailboxes in batches, and remembers where each one was found. Once it holds a
mailbox in full and the archive has a verified backup, `bitacora receipt` writes a receipt: for each such mailbox,
every file it read with its size and BLAKE2b. archivero uses it to mark the mailbox and to offer deleting its
files, asking for each one. bitácora itself never writes to a source, to the inventory or to the inbox.
"""

import hashlib
import json
import os
import sqlite3
import time
import urllib.parse

from . import importer, message

READABLE = ("mbox", "maildir", "emlx", "eml", "mh", "dbx", "msg")
MANIFEST = "archivero-inbox.jsonl"
RECEIPT_VERSION = 1


def setup(con):
    """Schema 5: where each source was found in the backup, and the verified backups (an older archive gains
    them)."""
    have = {r[1] for r in con.execute("PRAGMA table_info(sources)")}
    for col in ("origin_container", "origin_path", "origin_inbox", "content_hash"):
        if col not in have:
            con.execute("ALTER TABLE sources ADD COLUMN %s TEXT" % col)
    con.execute("CREATE INDEX IF NOT EXISTS idx_sources_content ON sources(content_hash)")
    con.execute("CREATE TABLE IF NOT EXISTS backups (path TEXT, at REAL, problems INTEGER)")


def record_backup(con, dest, problems):
    con.execute("INSERT INTO backups(path, at, problems) VALUES(?,?,?)", (dest, time.time(), problems))
    con.commit()


# ---------------------------------------------------------------- reading the list
def _ro(db_path):
    uri = "file:%s?mode=ro" % urllib.parse.quote(os.path.abspath(os.path.expanduser(db_path)))
    return sqlite3.connect(uri, uri=True)


def has_mail_sources(db_path):
    con = _ro(db_path)
    try:
        return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mail_sources'").fetchone() \
            is not None
    finally:
        con.close()


def _stat(path):
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    return st if st.st_size else None


def disk_spec(path, fmt):
    """The spec of one mailbox on disk, listed now (so its fingerprint is what is there today)."""
    path = os.path.abspath(path)
    if fmt in importer.SINGLE_FORMATS:
        st = _stat(path)
        return importer.Spec(path, "", fmt, [("", path, st.st_size, st.st_mtime)]) if st else None
    items = []
    if fmt == "maildir":
        for sub in ("cur", "new"):
            d = os.path.join(path, sub)
            for name in sorted(os.listdir(d)) if os.path.isdir(d) else ():
                st = _stat(os.path.join(d, name))
                if st and importer.readers.is_maildir_name(name):
                    items.append((sub + "/" + name, os.path.join(d, name), st.st_size, st.st_mtime))
    elif fmt == "emlx":
        for d, dirs, files in os.walk(path):
            dirs[:] = sorted(x for x in dirs if not x.lower().endswith(".mbox"))
            for name in sorted(files):
                if name.lower().endswith(".emlx"):
                    full = os.path.join(d, name)
                    st = _stat(full)
                    if st:
                        items.append((os.path.relpath(full, path).replace(os.sep, "/"), full, st.st_size, st.st_mtime))
    elif fmt in ("eml", "mh", "msg"):
        for name in sorted(os.listdir(path)) if os.path.isdir(path) else ():
            full = os.path.join(path, name)
            if name.lower().endswith("." + fmt) if fmt != "mh" else name.isdigit():
                st = _stat(full)
                if st and os.path.isfile(full):
                    items.append((name, full, st.st_size, st.st_mtime))
    return importer.Spec(path, "", fmt, items) if items else None


def read_manifest(inbox):
    """{(container, path): entry} of an archivero inbox folder."""
    out = {}
    p = os.path.join(inbox, MANIFEST)
    if not os.path.exists(p):
        return out
    with open(p, encoding="utf-8") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            out[(e.get("container") or "", e.get("path"))] = e
    return out


def inbox_spec(inbox, e):
    """The spec of one mailbox copied to the inbox, read from the copies; None if a copy is missing."""
    inbox = os.path.abspath(inbox)
    files = e.get("files") or []
    items = []
    for fe in files:
        full = os.path.join(inbox, fe["staged"])
        st = _stat(full)
        if not st or st.st_size != fe.get("size"):
            return None
        items.append((fe, full, st.st_size, st.st_mtime))
    if not items:
        return None
    fmt = e.get("format")
    base = os.path.join(inbox, e["inbox"])
    if fmt in importer.SINGLE_FORMATS:
        spec = importer.Spec(items[0][1], "", fmt, [("", items[0][1], items[0][2], items[0][3])])
        spec.content_hash = files[0].get("blake2b")
    else:
        spec = importer.Spec(base, "", fmt, [(os.path.relpath(full, base).replace(os.sep, "/"), full, size, mtime)
                                             for fe, full, size, mtime in items])
    spec.origin = (e.get("container") or "", e.get("path"))
    spec.inbox = inbox
    return spec


def inventory_mail(db_path, under=None, inbox=None):
    """Specs of the mailboxes an archivero inventory lists in mail_sources (read-only), and what is left for
    later: {reason: count}. Mailboxes inside archives are read from the inbox when it has them."""
    con = _ro(db_path)
    try:
        rows = con.execute("SELECT container, path, format, n_files, full_hash, newest FROM mail_sources "
                           "ORDER BY container, path").fetchall()
    finally:
        con.close()
    if under:
        under = [os.path.abspath(u) for u in under]
        ok = lambda p: any(p == u or p.startswith(u.rstrip(os.sep) + os.sep) for u in under)  # noqa: E731
        rows = [r for r in rows if ok(r[0] or r[1])]
    staged = read_manifest(inbox) if inbox else {}
    specs, later = [], {}
    for c, p, fmt, n, h, newest in rows:
        if fmt not in READABLE:
            later["%s (format not read yet)" % fmt] = later.get("%s (format not read yet)" % fmt, 0) + 1
            continue
        if c:
            e = staged.get((c, p))
            spec = inbox_spec(inbox, e) if e else None
            if spec is None:
                later["inside archives (not in the inbox yet: archivero mail stage)"] = \
                    later.get("inside archives (not in the inbox yet: archivero mail stage)", 0) + 1
                continue
        else:
            spec = disk_spec(p, fmt)
            if spec is None:
                later["gone or empty since the inventory"] = later.get("gone or empty since the inventory", 0) + 1
                continue
            spec.origin = ("", p)
            if fmt in importer.SINGLE_FORMATS and h and n == 1 and newest and abs(spec.items[0][3] - newest) < 1:
                spec.content_hash = h      # unchanged since archivero hashed it
        specs.append(spec)
    return specs, later


def inbox_mail(inbox):
    """Specs of every mailbox in an archivero inbox folder, and how many copies are missing."""
    specs, missing = [], 0
    for e in read_manifest(inbox).values():
        spec = inbox_spec(inbox, e)
        if spec is None:
            missing += 1
        else:
            specs.append(spec)
    return specs, missing


# ---------------------------------------------------------------- the receipt
def held(con, raw, cfg=None):
    """Is this message in the archive? (True/False, parsed record or None). A message counts as held when an
    identical copy is stored (same bytes once the headers mail programs add on saving are set aside) or the
    same message is (same sender, recipients, subject, date, Message-ID, text and attachments)."""
    ch = message.blake(message.normalized_bytes(raw.data))
    if con.execute("SELECT 1 FROM copies WHERE copy_hash=? LIMIT 1", (ch,)).fetchone():
        return True, None
    try:
        rec = message.parse(raw.data, cfg)
    except Exception:
        rec = None
    if rec and con.execute("SELECT 1 FROM messages WHERE hash=?", (rec["hash"],)).fetchone():
        return True, rec
    return False, rec


def _hash_file(path):
    bl = hashlib.blake2b(digest_size=20)
    n = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            bl.update(chunk)
            n += len(chunk)
    return n, bl.hexdigest()


def _live_spec(row):
    """The spec of a source as it is now, to check it again."""
    path, inner, fmt, oc, op, inbox = row
    if inbox:
        e = read_manifest(inbox).get((oc or "", op))
        return inbox_spec(inbox, e) if e else None
    if inner:
        import zipfile
        try:
            specs = importer._zip_specs(path)
        except (zipfile.BadZipFile, OSError):
            return None
        return next((s for s in specs if s.inner == inner and s.format == fmt), None)
    return disk_spec(path, fmt) if fmt in READABLE else None


def make_receipt(archive, out, cfg=None, quiet=False):
    """Write the receipt: the mailboxes held in full, each file with its size and BLAKE2b, after a verified
    backup that is newer than their import. Returns the receipt (a dict)."""
    con = archive.con
    row = con.execute("SELECT max(at) FROM backups WHERE problems=0").fetchone()
    last_backup = row[0] if row else None
    if not last_backup:
        raise SystemExit("No verified backup yet: run 'bitacora backup DIR' first, so the mail is in two places "
                         "before anything is deleted elsewhere.")
    rows = con.execute(
        "SELECT id, path, inner_path, format, fingerprint, imported_at, COALESCE(origin_container, "
        "CASE WHEN inner_path != '' THEN path ELSE '' END), COALESCE(origin_path, CASE WHEN inner_path != '' "
        "THEN inner_path ELSE path END), origin_inbox FROM sources WHERE status='ok' ORDER BY id").fetchall()
    latest = {}
    for r in rows:
        latest[(r[6], r[7])] = r            # a source read again after it changed: the newest reading counts
    boxes, skipped = [], {}

    def skip(why):
        skipped[why] = skipped.get(why, 0) + 1

    for (oc, op), (sid, path, inner, fmt, fp, imported, _, _, inbox) in sorted(latest.items()):
        if imported > last_backup:
            skip("read after the last verified backup")
            continue
        spec = _live_spec((path, inner, fmt, oc, op, inbox))
        if spec is None:
            skip("gone")
            continue
        if spec.fingerprint() != fp:
            skip("changed since it was read")
            continue
        n = missing = 0
        for _, raw in importer.read_specs([spec]):
            n += 1
            if not held(con, raw, cfg)[0]:
                missing += 1
        if missing:
            skip("messages not in the archive")
            continue
        files = []
        manifest = read_manifest(inbox).get((oc, op)) if inbox else None
        by_staged = {os.path.join(inbox, fe["staged"]): fe for fe in manifest["files"]} if manifest else {}
        for loc, src, size, mtime in spec.items:
            if spec.inner:
                import zipfile
                with zipfile.ZipFile(spec.path) as z:
                    data = z.read(src)
                got = (len(data), message.blake(data))
                files.append({"path": src, "inner": src, "size": got[0], "blake2b": got[1]})
                continue
            got = _hash_file(src)
            if by_staged:
                fe = by_staged.get(src)
                if fe is None or fe.get("blake2b") != got[1]:
                    files = None
                    break
                files.append({"path": fe["inner"], "inner": fe["inner"], "size": got[0], "blake2b": got[1]})
            else:
                files.append({"path": src, "size": got[0], "blake2b": got[1]})
        if not files:
            skip("inbox copy differs from what archivero copied")
            continue
        if fmt == "msg" and any(not con.execute("SELECT 1 FROM copies c JOIN blobs b ON b.hash=c.original "
                                                "WHERE c.original=? LIMIT 1", (fe["blake2b"],)).fetchone()
                                for fe in files):
            skip(".msg files not kept as they are")      # the message alone is not the whole .msg (ADR 0010)
            continue
        boxes.append({"container": oc, "path": op, "format": fmt, "messages": n, "source": sid, "files": files})
    data = {"bitacora_receipt": RECEIPT_VERSION, "archive": archive.path,
            "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "backup": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(last_backup)), "mailboxes": boxes}
    out = os.path.abspath(os.path.expanduser(out))
    if os.path.exists(out):
        raise SystemExit("%s already exists: give a new file name." % out)
    tmp = out + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, out)
    if not quiet:
        print("Receipt %s: %d mailboxes held in full (%d messages, %d files)." % (
            out, len(boxes), sum(b["messages"] for b in boxes), sum(len(b["files"]) for b in boxes)))
        for why, k in sorted(skipped.items()):
            print("  left out: %d %s" % (k, why))
        if boxes:
            print("Next, on the inventory: archivero mail release %s, then archivero mail prune %s" % (out, out))
    return data
