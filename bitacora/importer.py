"""`bitacora import`: find mailboxes under the given paths (or in an archivero inventory), read every
message in place and store it in the archive (ADR 0001, 0002).

Sources are only ever opened for reading. A source whose files did not change since the last import
is skipped. A source that changed (Thunderbird compacted it, a copy grew) is read again as a new
source: what the archive already holds is never dropped because a source lost it.
"""

import io
import os
import posixpath
import sqlite3
import struct
import sys
import time
import urllib.parse
import zipfile
from dataclasses import dataclass, field

from . import message, outlook, readers, skeleton

FOLDER_FORMATS = ("emlx", "maildir", "eml", "mh", "msg")
SINGLE_FORMATS = ("mbox", "dbx")
SKIP_EXT = {"msf", "dat", "sqlite", "db", "plist", "summary", "index", "toc"}
# Outlook Express keeps its folder tree and bookkeeping in .dbx files that hold no messages.
DBX_NOT_MAILBOXES = {"folders.dbx", "offline.dbx", "pop3uidl.dbx", "cleanup.dbx"}


@dataclass
class Spec:
    """One source to read: an mbox or .dbx file, or a folder of one-file-per-message mail."""
    path: str                  # on disk: the mbox file or the folder; inside a zip: the zip
    inner: str                 # '' on disk; the mbox or folder path inside the zip
    format: str
    items: list = field(default_factory=list)   # (locator, file path or member name, size, mtime)
    origin: tuple = None       # (container, path) where an archivero inventory found it (ADR 0009)
    inbox: str = None          # the archivero inbox folder it was copied to, if any
    content_hash: str = None   # BLAKE2b of a one-file mailbox, when the inventory knows it and it is unchanged

    def where(self):
        """(container, path) of the mailbox in the backup: what archivero calls it."""
        if self.origin:
            return self.origin
        return (self.path, self.inner) if self.inner else ("", self.path)

    def fingerprint(self):
        return "%d:%d:%.0f" % (len(self.items), sum(i[2] or 0 for i in self.items),
                               max([i[3] or 0 for i in self.items] or [0]))

    def folder(self):
        """The folder label (ADR 0007), with its parents: Thunderbird "Inbox.sbd/Trabajo" -> "Inbox/Trabajo",
        Apple Mail "Trabajo.mbox/Proyecto.mbox" -> "Trabajo/Proyecto", maildir++ ".Trabajo.Proyecto" ->
        "Trabajo/Proyecto" (the maildir root is "Inbox")."""
        parts = [p for p in (self.inner or self.path).replace(os.sep, "/").split("/") if p]
        if not parts:
            return "(root)"
        if self.format == "maildir":
            base = parts[-1]
            return "/".join(x for x in base.split(".") if x) if base.startswith(".") else "Inbox"
        name = _strip_suffix(parts[-1])
        chain = [name]
        for p in reversed(parts[:-1]):
            low = p.lower()
            if low.endswith(".sbd") or low.endswith(".mbox"):
                chain.insert(0, _strip_suffix(p))
            else:
                break
        return "/".join(chain) or "(root)"


def _strip_suffix(name):
    for suffix in (".mbox", ".sbd", ".mbx", ".dbx"):
        if name.lower().endswith(suffix):
            return name[:-len(suffix)]
    return name


# ---------------------------------------------------------------- finding mailboxes
def _ext(name):
    base = name.rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[-1].lower() if "." in base.lstrip(".") else ""


def _kind(name, ext, subtype, dirname, sep):
    """Mailbox format of one file, or None."""
    low = name.lower()
    base = dirname.rsplit(sep, 1)[-1]
    if base in ("cur", "new") and readers.is_maildir_name(name):
        return "maildir"     # "1073728800.M1P1.host:2,S": the dots are not an extension
    if ext in ("mbox", "mbx") or subtype == "mbox" or (low == "mbox" and dirname.lower().endswith(".mbox")):
        return "mbox"
    if ext == "emlx":
        return "emlx"
    if ext == "eml":
        return "eml"
    if ext == "dbx" and low not in DBX_NOT_MAILBOXES:
        return "dbx"
    if ext == "msg" and subtype != "not-msg":
        return "msg"
    return None


def _group(kind, dirname, sep):
    """Folder that stands for a one-file-per-message mailbox."""
    if kind == "maildir":
        return dirname.rsplit(sep, 1)[0]
    if kind == "emlx":
        d = dirname
        while d and sep in d:
            if d.lower().endswith(".mbox"):
                return d
            d = d.rsplit(sep, 1)[0]
    return dirname


def _build(rows, sep, container=None):
    """Specs from (path, dir, name, ext, size, mtime, subtype) rows."""
    specs = {}
    for path, dirname, name, ext, size, mtime, subtype in rows:
        kind = _kind(name, (ext or "").lower(), subtype, dirname, sep)
        if kind is None or not size:
            continue
        if kind in SINGLE_FORMATS:
            key, loc = path, ""
        else:
            key = _group(kind, dirname, sep)
            loc = path[len(key):].lstrip(sep)
        if container is None:
            sp = specs.setdefault((key, kind), Spec(key, "", kind))
        else:
            sp = specs.setdefault((key, kind), Spec(container, key, kind))
        sp.items.append((loc, path, size, mtime))
    return sorted(specs.values(), key=lambda s: (s.path, s.inner))


def _looks_mbox(head):
    return head.startswith(b"From ")


def _peek(path, n=5):
    try:
        with open(path, "rb") as f:
            return f.read(n)
    except OSError:
        return b""


def _zip_specs(path):
    """Mailboxes inside a zip file (one level: zips inside zips are not opened yet)."""
    rows = []
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            if info.is_dir() or info.flag_bits & 0x1:
                continue
            inner = info.filename
            name = posixpath.basename(inner)
            ext = _ext(name)
            if ext in SKIP_EXT or name.startswith("._"):
                continue
            dirname = posixpath.dirname(inner)
            subtype = None
            if not ext and posixpath.basename(dirname) not in ("cur", "new") and info.file_size:
                with zf.open(info) as f:
                    subtype = "mbox" if _looks_mbox(f.read(5)) else None
            elif ext == "msg" and info.file_size:
                with zf.open(info) as f:
                    subtype = None if outlook.is_msg(f.read(8)) else "not-msg"
            mtime = time.mktime(info.date_time + (0, 0, -1)) if info.date_time[0] >= 1980 else None
            rows.append((inner, dirname, name, ext, info.file_size, mtime, subtype))
    return _build(rows, "/", container=path)


def find_sources(paths):
    """Specs on disk and inside zip files under the given files or folders."""
    rows, zips = [], []

    def consider(full, name, dirname):
        ext = _ext(name)
        if ext in SKIP_EXT or name.startswith("._"):
            return
        try:
            st = os.stat(full, follow_symlinks=False)
        except OSError:
            return
        if not st.st_size:
            return
        if ext == "zip":
            zips.append(full)
            return
        subtype = None
        if not ext and os.path.basename(dirname) not in ("cur", "new"):
            subtype = "mbox" if _looks_mbox(_peek(full)) else None
        elif ext == "msg" and not outlook.is_msg(_peek(full, 8)):
            subtype = "not-msg"      # other programs use .msg too (message catalogs, logs)
        rows.append((full, dirname, name, ext, st.st_size, st.st_mtime, subtype))

    for p in paths:
        p = os.path.abspath(os.path.expanduser(p))
        if os.path.isfile(p):
            consider(p, os.path.basename(p), os.path.dirname(p))
            continue
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames.sort()
            for name in sorted(filenames):
                consider(os.path.join(dirpath, name), name, dirpath)
    specs = _build(rows, os.sep)
    for z in sorted(zips):
        try:
            specs.extend(_zip_specs(z))
        except (zipfile.BadZipFile, OSError) as err:
            print("Cannot read %s: %s" % (z, err), file=sys.stderr)
    return specs


def inventory_sources(db_path, under=None):
    """Mailboxes an archivero inventory found: on disk, and inside zip files it listed.

    The inventory is opened read-only; only paths and sizes are taken from it. Mailboxes inside other
    archive formats are counted and left for a later milestone.
    """
    uri = "file:%s?mode=ro" % urllib.parse.quote(os.path.abspath(os.path.expanduser(db_path)))
    con = sqlite3.connect(uri, uri=True)
    try:
        rows = con.execute(
            "SELECT path, dir, name, ext, size, mtime, subtype FROM files WHERE "
            "(category='email' AND subtype IN ('mbox','eml')) OR ext IN ('mbox','mbx','emlx','eml','dbx','msg') "
            "OR dir LIKE '%/cur' OR dir LIKE '%/new' OR dir LIKE '%\\cur' OR dir LIKE '%\\new' "
            "OR (name='mbox' AND dir LIKE '%.mbox') ORDER BY path").fetchall()
        members = con.execute(
            "SELECT m.container, c.format, count(*) FROM members m JOIN containers c ON c.path=m.container "
            "WHERE m.is_dir=0 AND ((m.category='email' AND m.subtype IN ('mbox','eml')) "
            "OR m.ext IN ('mbox','mbx','emlx','eml','dbx','msg') OR m.inner_path LIKE '%/cur/%' "
            "OR m.inner_path LIKE '%/new/%' OR m.name='mbox') GROUP BY 1, 2 ORDER BY 1").fetchall()
    finally:
        con.close()
    if under:
        under = [os.path.abspath(u) for u in under]
        ok = lambda p: any(p == u or p.startswith(u.rstrip(os.sep) + os.sep) for u in under)  # noqa: E731
        rows = [r for r in rows if ok(r[0])]
        members = [m for m in members if ok(m[0])]
    specs = _build(rows, os.sep)
    later = {}
    for cont, fmt, n in members:
        if fmt == "zip" and os.path.isfile(cont):
            try:
                specs.extend(_zip_specs(cont))
                continue
            except (zipfile.BadZipFile, OSError) as err:
                print("Cannot read %s: %s" % (cont, err), file=sys.stderr)
        later[fmt] = later.get(fmt, 0) + n
    return specs, later


# ---------------------------------------------------------------- storing
class Importer:
    def __init__(self, archive, cfg=None):
        self.a = archive
        self.con = archive.con
        self.cfg = cfg or {}
        self.max_bytes = int(float(self.cfg.get("max_message_mb", 200)) * 1024 * 1024)
        self.n = self.bytes = self.new = self.blob_bytes = self.skel_bytes = self.same = 0

    def start(self, spec, size, mtime):
        fp = spec.fingerprint()
        row = self.con.execute("SELECT id, status FROM sources WHERE path=? AND inner_path=? AND fingerprint=?",
                               (spec.path, spec.inner, fp)).fetchone()
        if row:
            sid = row[0]
            self.con.execute("DELETE FROM copies WHERE source=?", (sid,))   # an import that did not finish
            self.con.execute("UPDATE sources SET status='reading', note=NULL, imported_at=? WHERE id=?",
                             (time.time(), sid))
            return sid
        oc, op = spec.where()
        cur = self.con.execute(
            "INSERT INTO sources(path, inner_path, format, folder, size, mtime, fingerprint, status, imported_at, "
            "origin_container, origin_path, origin_inbox, content_hash) VALUES(?,?,?,?,?,?,?,'reading',?,?,?,?,?)",
            (spec.path, spec.inner, spec.format, spec.folder(), size, mtime, fp, time.time(), oc, op, spec.inbox,
             spec.content_hash))
        return cur.lastrowid

    def same_bytes(self, spec, size, mtime):
        """A one-file mailbox with the same content as one read before: its copies are recorded again for this
        place without reading it (the bytes are the same, so the messages are). Returns the source id or None."""
        if not spec.content_hash:
            return None
        row = self.con.execute("SELECT id FROM sources WHERE content_hash=? AND status='ok' ORDER BY id LIMIT 1",
                               (spec.content_hash,)).fetchone()
        if not row:
            return None
        sid = self.start(spec, size, mtime)
        self.con.execute("DELETE FROM copies WHERE source=?", (sid,))
        self.con.execute(
            "INSERT INTO copies(source, locator, hash, raw_hash, skeleton, copy_hash, size, deleted, flags, envelope, "
            "damage, original) SELECT ?, locator, hash, raw_hash, skeleton, copy_hash, size, deleted, flags, "
            "envelope, damage, original FROM copies WHERE source=?", (sid, row[0]))
        self.finish(sid, "ok", "same bytes as source %d, not read again" % row[0])
        self.same += 1
        return sid

    def finish(self, sid, status="ok", note=None):
        self.con.execute("UPDATE sources SET status=?, note=? WHERE id=?", (status, note, sid))
        self.con.commit()

    def _store_message(self, rec, embedded_in=None, depth=0):
        h = rec["hash"]
        if self.con.execute("SELECT 1 FROM messages WHERE hash=?", (h,)).fetchone():
            return h
        self.new += 1
        ts = message.ts
        self.con.execute(
            "INSERT INTO messages(hash, canon, message_id, in_reply_to, refs, subject, subject_key, sender, "
            "sender_name, recipients, list_id, date, date_source, date_header, date_offset, date_skew, "
            "received_first, received_last, date_flags, fields, size, body_hash, body_len, n_attachments, "
            "embedded_in, copies, all_deleted, imported_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,?)",
            (h, h, rec["message_id"], rec["in_reply_to"], rec["refs"], rec["subject"], rec["subject_key"],
             rec["sender"], rec["sender_name"], rec["recipients"], rec["list_id"], ts(rec["date"]),
             rec["date_source"], rec["date_header"], rec["date_offset"], rec["date_skew"],
             ts(rec["received_first"]), ts(rec["received_last"]), ",".join(rec["date_flags"]), rec["fields"],
             rec["size"], rec["body_hash"], rec["body_len"], len(rec["attachments"]), embedded_in, time.time()))
        for a in rec["attachments"]:
            self.con.execute(
                "INSERT OR REPLACE INTO attachments(message, part, filename, mime, kind, ext, category, size, hash, "
                "truncated, note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (h, a["part"], a["filename"][:500], a["mime"], a["kind"], a["ext"], a["category"], a["size"],
                 a["hash"], a["truncated"], a["note"]))
            for m in a["members"]:
                self.con.execute(
                    "INSERT OR IGNORE INTO attachment_members(archive, inner_path, depth, size, mtime, encrypted, "
                    "ext, category, hash, note) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (a["hash"], m["inner_path"][:1000], m["depth"], m["size"], m["mtime"], m["encrypted"],
                     m["ext"], m["category"], m["hash"], m["note"]))
        for raw in rec["embedded"]:
            try:
                sub = message.parse(raw, self.cfg, depth + 1)
            except Exception:
                continue
            self._store_message(sub, embedded_in=h, depth=depth + 1)
        return h

    def add(self, sid, raw):
        data = raw.data
        try:
            rec = message.parse(data, self.cfg)
        except Exception as err:   # never stop a whole source for one message: keep its bytes
            rec = message.parse(b"X-Bitacora-Unparsable: %s\n\n" % type(err).__name__.encode(), self.cfg)
            rec["copy_hash"] = message.blake(message.normalized_bytes(data))
            rec["hash"] = message.blake(b"unparsable\x1f" + data)
            rec["size"] = len(data)
            rec["damage"] = ["unparsable: %s" % type(err).__name__]
        h = self._store_message(rec)

        skel, blobs = skeleton.split(data)
        kinds = {a["hash"]: a["kind"] for a in rec["attachments"]}
        for bh, content in blobs.items():
            self.blob_bytes += self.a.put_blob(bh, content, kinds.get(bh) or message.sniff(content))
        sh = message.blake(skel)
        self.skel_bytes += self.a.put_skeleton(sh, skel, bool(blobs))

        original = None
        if raw.original is not None:      # data is a conversion (.msg): the file itself is kept too (ADR 0010)
            original = message.blake(raw.original)
            self.blob_bytes += self.a.put_blob(original, raw.original, "msg")
        damage = list(rec["damage"]) + ([raw.truncated] if raw.truncated else [])
        self.con.execute(
            "INSERT OR REPLACE INTO copies(source, locator, hash, raw_hash, skeleton, copy_hash, size, deleted, "
            "flags, envelope, damage, original) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, raw.locator, h, message.blake(data), sh, rec["copy_hash"], len(data),
             int(raw.deleted or rec["deleted"]), raw.flags, message.ts(raw.envelope), ",".join(damage), original))
        self.n += 1
        self.bytes += len(data)
        if self.n % 1000 == 0:
            self.con.commit()


def _messages_of(spec, opener, max_bytes):
    """RawMessages of a source; opener(path_or_member) returns a binary file object."""
    if spec.format == "mbox":
        with opener(spec.items[0][1]) as f:
            yield from readers.read_mbox(f, max_bytes)
        return
    if spec.format == "dbx":
        with opener(spec.items[0][1]) as f:
            try:
                f.fileno()
            except (OSError, AttributeError, io.UnsupportedOperation):
                f = io.BytesIO(f.read())    # inside a zip: seeking back would inflate it again each time
            yield from readers.read_dbx(f, max_bytes)
        return
    for loc, src, size, mtime in spec.items:
        with opener(src) as f:
            data = f.read()
        if spec.format == "msg":
            yield read_msg(loc, data)
        elif spec.format == "emlx":
            yield readers.read_emlx(loc, data)
        elif spec.format == "maildir":
            yield readers.read_maildir_file(loc, data, mtime)
        else:
            yield readers.read_eml(loc, data)


def read_msg(name, data):
    """One Outlook .msg item as a RawMessage: the message made from it, with the file kept as the original."""
    try:
        c = outlook.convert(data)
    except (outlook.MsgError, ValueError, struct.error, IndexError, KeyError) as err:
        # Kept all the same: a stand-in message that names the file, with the file itself as the original.
        h = message.blake(data)
        stand_in = ("X-Bitacora-Unreadable-Msg: %s\r\nSubject: (unreadable .msg file %s)\r\n"
                    "Message-ID: <%s@msg.bitacora.invalid>\r\n\r\n" % (type(err).__name__, name, h))
        return readers.RawMessage(name, stand_in.encode("utf-8", "replace"),
                                  truncated="unreadable .msg: %s" % str(err)[:80], original=data)
    return readers.RawMessage(name, c.data, c.envelope, False, False, c.flags,
                              "; ".join(c.notes), original=data)


def _disk_open(path):
    return open(path, "rb")


def read_specs(specs, max_bytes=200 * 1024 * 1024):
    """(spec, RawMessage) for every message of the specs; zip files opened once each."""
    by_zip = {}
    for s in specs:
        if s.inner:
            by_zip.setdefault(s.path, []).append(s)
    for s in specs:
        if not s.inner:
            for raw in _messages_of(s, _disk_open, max_bytes):
                yield s, raw
    for z, zspecs in by_zip.items():
        with zipfile.ZipFile(z) as zf:
            for s in zspecs:
                for raw in _messages_of(s, zf.open, max_bytes):
                    yield s, raw


def pending(archive, specs, force=False):
    """The specs not read before (same place, same fingerprint, status ok)."""
    done = {(p, i, fp) for p, i, fp in archive.con.execute(
        "SELECT path, inner_path, fingerprint FROM sources WHERE status='ok'")}
    return [s for s in specs if force or (s.path, s.inner, s.fingerprint()) not in done]


def import_sources(archive, specs, cfg=None, force=False, quiet=False, max_sources=None, max_gb=None):
    """Read the specs not read before (same fingerprint and status ok); returns the Importer. max_sources and
    max_gb stop after that many sources or bytes, so a long list is read in batches (the next run goes on)."""
    ix = Importer(archive, cfg)
    todo = pending(archive, specs, force)
    left = 0
    if max_sources is not None or max_gb is not None:
        keep, total = [], 0
        for s in todo:
            size = sum(it[2] or 0 for it in s.items)
            if keep and ((max_sources is not None and len(keep) >= max_sources) or
                         (max_gb is not None and total + size > max_gb * 1024 ** 3)):
                break
            keep.append(s)
            total += size
        left = len(todo) - len(keep)
        todo = keep
    if not quiet:
        print("Sources found: %d (%d to read now%s)" % (len(specs), len(todo),
                                                        ", %d left for the next run" % left if left else ""))
    t0 = time.time()
    last = 0.0
    for i, spec in enumerate(todo, 1):
        size = sum(it[2] or 0 for it in spec.items)
        mtime = max([it[3] or 0 for it in spec.items] or [0]) or None
        if not force and ix.same_bytes(spec, size, mtime):
            continue
        sid = ix.start(spec, size, mtime)
        try:
            for _, raw in read_specs([spec], ix.max_bytes):
                ix.add(sid, raw)
                if not quiet and time.time() - last > 1:
                    last = time.time()
                    print("\r  %d/%d sources, %d messages, %.1f MB read" % (i, len(todo), ix.n, ix.bytes / 1e6),
                          end="", file=sys.stderr)
            ix.finish(sid)
        except Exception as err:
            ix.finish(sid, "error", "%s: %s" % (type(err).__name__, str(err)[:200]))
            archive.con.execute("INSERT INTO errors(path, error, at) VALUES(?,?,?)",
                                (spec.path + ("!" + spec.inner if spec.inner else ""), str(err)[:300], time.time()))
            archive.con.commit()
    if not quiet:
        if todo:
            print("\r" + " " * 72 + "\r", end="", file=sys.stderr)
        print("Read %d messages (%.1f MB) in %.0f s: %d new; attachments stored %.1f MB, message text %.1f MB." % (
            ix.n, ix.bytes / 1e6, time.time() - t0, ix.new, ix.blob_bytes / 1e6, ix.skel_bytes / 1e6))
        if ix.same:
            print("%d mailboxes had the same bytes as one already read: recorded without reading them again."
                  % ix.same)
        if getattr(archive, "removed_seen", 0):
            print("%d attachments you removed were found again and stay removed (bitacora restore to bring one back)."
                  % archive.removed_seen)
    return ix
