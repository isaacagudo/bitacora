"""Remove attachments and keep the mail (ADR 0008).

An attachment is stored once (ADR 0002), so removing it removes it from every message that carries it, and only then
frees space. Removing never deletes at once:

1. what will be removed is shown first (the plan): size freed, and every message that carries it;
2. if asked, the attachment is saved to a folder outside the archive, read back and checked (`detach`), and its text
   is extracted, or summarised by the local model, to stay in its place (`--replace extract|summary`);
3. the removal is recorded and the file moves to <archive>/trash/; from then on every view, export and search shows
   the message with a short text attachment in its place that says what it was, where it went and what it said;
4. after the trash period (30 days unless changed) `purge` deletes the file. Until then `restore` puts it back as it
   was; after, `restore --from` puts it back from the saved copy, a backup or any file with the same content.

The skeleton of each copy is never changed, so `verify` still checks every copy byte for byte while its attachments
are in the trash, and checks the rest of the message (the skeleton) after they are purged.
"""

import os
import tempfile
import time

from . import extract
from .message import blake

SCHEMA = """
-- Attachments removed from the archive, by content (ADR 0008). The file is in trash/ until purged_at is set.
CREATE TABLE IF NOT EXISTS removals (
    blob        TEXT PRIMARY KEY,  -- blobs.hash
    filename    TEXT,
    mime        TEXT,
    kind        TEXT,
    size        INTEGER,           -- decoded bytes
    stored      INTEGER,           -- bytes it took on disk
    action      TEXT,              -- delete | detach (saved to a folder first)
    saved_to    TEXT,              -- the file it was saved to
    replace     TEXT,              -- note | extract | summary: what stands in its place
    removed_at  REAL,
    purge_after REAL,
    purged_at   REAL
);

-- Text of an attachment: extracted from it, or a summary by the local model. Searched with its messages.
CREATE TABLE IF NOT EXISTS attachment_text (
    blob    TEXT NOT NULL,
    kind    TEXT NOT NULL,         -- extract | summary
    text    TEXT,
    method  TEXT,                  -- how: pdftotext, docx, text… or model:<name>
    made_at REAL,
    PRIMARY KEY (blob, kind)
);
"""

TRASH_DAYS = 30
REPLACE = ("note", "extract", "summary")


class DetachError(Exception):
    pass


def setup(con):
    con.executescript(SCHEMA)


def trash_days(con):
    row = con.execute("SELECT value FROM meta WHERE key='trash_days'").fetchone()
    return int(row[0]) if row else TRASH_DAYS


def _date(t):
    return time.strftime("%Y-%m-%d", time.localtime(t)) if t else "-"


# ---------------------------------------------------------------- what carries an attachment
UP = ("WITH RECURSIVE up(h) AS (SELECT message FROM attachments WHERE hash=? UNION "
      "SELECT m.embedded_in FROM messages m JOIN up ON m.hash=up.h WHERE m.embedded_in IS NOT NULL) ")


def messages_of(con, blob):
    """The messages (as listed: duplicates merged, forwarded ones counted in the message that carries them) that
    have this attachment."""
    return [r[0] for r in con.execute(
        UP + "SELECT DISTINCT CASE WHEN m.hidden=1 AND m.canon IS NOT NULL THEN m.canon ELSE m.hash END "
        "FROM up JOIN messages m ON m.hash=up.h WHERE m.embedded_in IS NULL", (blob,))]


def blobs_of_messages(con, hashes, larger=0, kind=None):
    """Attachments stored in blobs/ of these messages and of the messages forwarded inside them, largest first;
    kind limits them to one kind as in has: (pdf, image, office, zip…, or an extension)."""
    from .search import KIND_WORDS
    hashes = list(hashes)
    kinds = set(KIND_WORDS.get(kind.lower(), (kind.lower(),))) if kind else None
    out = {}
    for i in range(0, len(hashes), 500):
        chunk = hashes[i:i + 500]
        q = ("WITH RECURSIVE down(h) AS (SELECT hash FROM messages WHERE hash IN (%s) UNION "
             "SELECT m.hash FROM messages m JOIN down ON m.embedded_in=down.h) "
             "SELECT a.hash, max(a.size), max(a.kind), max(lower(a.ext)) FROM attachments a JOIN down "
             "ON a.message=down.h WHERE a.stored='blob' AND a.size >= ? GROUP BY a.hash") % ",".join("?" * len(chunk))
        for h, size, k, ext in con.execute(q, chunk + [larger or 0]):
            if kinds is None or k in kinds or ext == kind.lower():
                out[h] = size
    return [h for h, _ in sorted(out.items(), key=lambda x: -x[1])]


def describe(con, blob):
    """Name, type and sizes of an attachment."""
    row = con.execute("SELECT max(a.filename), max(a.mime), max(a.kind), max(a.size) FROM attachments a "
                      "WHERE a.hash=?", (blob,)).fetchone()
    stored = con.execute("SELECT stored FROM blobs WHERE hash=?", (blob,)).fetchone()
    return {"blob": blob, "filename": row[0], "mime": row[1], "kind": row[2], "size": row[3] or 0,
            "stored": stored[0] if stored else 0}


def plan(con, blobs, selected=None, everywhere=False):
    """What removing these attachments does. With selected (the messages a search chose), an attachment that is
    also in other messages is left out unless everywhere is set: removing it would change those too."""
    sel = set(selected) if selected is not None else None
    items = []
    for b in dict.fromkeys(blobs):
        d = describe(con, b)
        msgs = messages_of(con, b)
        d["messages"] = len(msgs)
        d["message"] = msgs[0] if msgs else None
        d["outside"] = len([m for m in msgs if m not in sel]) if sel is not None else 0
        removed = con.execute("SELECT purged_at FROM removals WHERE blob=?", (b,)).fetchone()
        if removed:
            d["state"] = "removed"
        elif con.execute("SELECT 1 FROM copies WHERE original=? LIMIT 1", (b,)).fetchone():
            d["state"] = "original"     # also the .msg file a message was read from (ADR 0010): kept
        elif d["filename"] is None and d["size"] == 0:
            d["state"] = "unknown"
        elif not d["stored"]:
            d["state"] = "inline"       # kept inside the message text: nothing to free
        elif d["outside"] and not everywhere:
            d["state"] = "shared"
        else:
            d["state"] = "ok"
        items.append(d)
    todo = [d for d in items if d["state"] == "ok"]
    return {"items": items, "count": len(todo), "frees": sum(d["stored"] for d in todo),
            "size": sum(d["size"] for d in todo),
            "messages": len({m for d in todo for m in messages_of(con, d["blob"])})}


def print_plan(p, limit=40):
    from .space import human
    why = {"removed": "already removed", "inline": "inside the message text, nothing to free",
           "shared": "also in messages outside the search (--everywhere to include them)",
           "unknown": "no such attachment", "original": "also the .msg file a message was read from, kept"}
    for d in p["items"][:limit]:
        mark = "-" if d["state"] == "ok" else " "
        print(" %s %10s  %-48.48s %-6s in %d message(s)%s" % (
            mark, human(d["size"]), d["filename"] or "-", d["kind"] or "", d["messages"],
            "" if d["state"] == "ok" else "  [%s]" % why[d["state"]]))
    if len(p["items"]) > limit:
        print("   ... and %d more" % (len(p["items"]) - limit))
    print("To remove: %d attachments, %s (%s on disk), from %d messages." % (
        p["count"], human(p["size"]), human(p["frees"]), p["messages"]))


# ---------------------------------------------------------------- saving outside the archive
def _safe_name(name):
    name = os.path.basename((name or "").replace("\\", "/")) or "attachment"
    name = "".join(c if c.isprintable() and c not in '<>:"/\\|?*' else "_" for c in name).strip(" .")
    return name[:180] or "attachment"


def save(folder, filename, data, blob, date=None):
    """Write the attachment into folder as '<date> <name>', never over another file; read back and checked."""
    folder = os.path.abspath(os.path.expanduser(folder))
    os.makedirs(folder, exist_ok=True)
    base = _safe_name(filename)
    if date:
        base = "%s %s" % (date[:10], base)
    stem, ext = os.path.splitext(base)
    path = os.path.join(folder, base)
    if os.path.exists(path):
        with open(path, "rb") as f:
            if blake(f.read()) == blob:
                return path
        path = os.path.join(folder, "%s (%s)%s" % (stem, blob[:8], ext))
        if os.path.exists(path):
            with open(path, "rb") as f:
                if blake(f.read()) == blob:
                    return path
            raise DetachError("%s already exists with other content" % path)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".bitacora-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        with open(tmp, "rb") as f:
            if blake(f.read()) != blob:
                raise DetachError("%s read back differently" % path)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path


# ---------------------------------------------------------------- texts
def put_text(con, blob, kind, text, method):
    con.execute("INSERT OR REPLACE INTO attachment_text(blob, kind, text, method, made_at) VALUES(?,?,?,?,?)",
                (blob, kind, text, method, time.time()))


def texts(con, blob):
    return {k: {"text": t, "method": m} for k, t, m in con.execute(
        "SELECT kind, text, method FROM attachment_text WHERE blob=?", (blob,))}


def make_texts(archive, blob, data, replace, client=None):
    """Extract (and summarise) an attachment before it is removed. Raises model.ModelError if the model fails."""
    con = archive.con
    if replace not in ("extract", "summary"):
        return
    d = describe(con, blob)
    members = [r[0] for r in con.execute("SELECT inner_path FROM attachment_members WHERE archive=? "
                                         "ORDER BY inner_path LIMIT 2000", (blob,))]
    have = texts(con, blob)
    if "extract" not in have:
        text, method = extract.text_of(data, d["kind"], d["filename"], d["mime"], members)
        put_text(con, blob, "extract", text, method)
        have["extract"] = {"text": text, "method": method}
    if replace == "summary" and "summary" not in have and have["extract"]["text"].strip():
        if client is None:
            from . import model
            client = model.client(con)
        msgs = messages_of(con, blob)
        subject = con.execute("SELECT subject FROM messages WHERE hash=?", (msgs[0],)).fetchone()[0] if msgs else None
        summary = extract.summarize(client, have["extract"]["text"], d["filename"], subject)
        put_text(con, blob, "summary", summary, "model:%s" % client.cfg.get("chat"))


# ---------------------------------------------------------------- remove, restore, purge
def remove(archive, blobs, action="delete", to=None, replace="note", client=None, quiet=True):
    """Remove these attachments (already planned). Returns {"removed": n, "frees": bytes, "errors": [...]}."""
    from . import search
    con = archive.con
    if action not in ("delete", "detach"):
        raise ValueError("action is delete or detach")
    if replace not in REPLACE:
        raise ValueError("replace is one of %s" % ", ".join(REPLACE))
    if action == "detach" and not to:
        raise ValueError("detach needs a folder to save the attachments to")
    days = trash_days(con)
    out = {"removed": 0, "frees": 0, "errors": [], "saved": []}
    touched = set()
    for blob in blobs:
        d = describe(con, blob)
        if con.execute("SELECT 1 FROM removals WHERE blob=?", (blob,)).fetchone():
            continue
        data = archive.get_blob(blob)
        if data is None or blake(data) != blob:
            out["errors"].append((blob, "not stored or damaged: left as it is"))
            continue
        msgs = messages_of(con, blob)
        try:
            make_texts(archive, blob, data, replace, client)
            saved = None
            if action == "detach":
                first = con.execute("SELECT min(date) FROM messages WHERE hash IN (%s)" % ",".join("?" * len(msgs)),
                                    msgs).fetchone()[0] if msgs else None
                saved = save(to, d["filename"], data, blob, first)
                out["saved"].append(saved)
        except Exception as err:     # nothing is removed when saving or summarising fails
            con.rollback()
            out["errors"].append((blob, "%s: %s" % (type(err).__name__, err)))
            continue
        now = time.time()
        con.execute("INSERT INTO removals(blob, filename, mime, kind, size, stored, action, saved_to, replace, "
                    "removed_at, purge_after) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (blob, d["filename"], d["mime"], d["kind"], d["size"], d["stored"], action, saved, replace, now,
                     now + days * 86400))
        con.commit()
        src, dst = archive.blob_path(blob), archive.trash_path(blob)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(src):
            os.replace(src, dst)
        out["removed"] += 1
        out["frees"] += d["stored"]
        touched.update(msgs)
        if not quiet:
            print("  removed %s%s" % (d["filename"] or blob[:12], " -> %s" % saved if saved else ""))
    search.reindex(archive, touched)
    return out


def _find_file(where, blob, size):
    """A file under where (a file or a folder) whose content is this attachment."""
    paths = [where] if os.path.isfile(where) else (
        os.path.join(d, f) for d, _, files in os.walk(where) for f in files)
    for p in paths:
        try:
            if size and os.path.getsize(p) != size:
                continue
            with open(p, "rb") as f:
                data = f.read()
        except OSError:
            continue
        if blake(data) == blob:
            return data
    return None


def restore(archive, blobs, source=None):
    """Put removed attachments back. From the trash; once purged, from source (a file or folder holding a file with
    the same content: the saved copy, a backup's blobs/ folder, the original attachment). Returns (done, problems)."""
    from . import search
    con = archive.con
    done, problems, touched = 0, [], set()
    for blob in blobs:
        row = con.execute("SELECT purged_at, kind, size, filename FROM removals WHERE blob=?", (blob,)).fetchone()
        if row is None:
            problems.append((blob, "not removed"))
            continue
        purged, kind, size, filename = row
        if not purged:
            src, dst = archive.trash_path(blob), archive.blob_path(blob)
            if os.path.exists(src):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                os.replace(src, dst)
            if archive.get_blob(blob) is None:
                problems.append((blob, "not in the trash"))
                continue
            con.execute("DELETE FROM removals WHERE blob=?", (blob,))
        else:
            data = _find_file(os.path.abspath(os.path.expanduser(source)), blob, size) if source else None
            if data is None and source:
                data = _find_backup_blob(source, blob)
            if data is None:
                problems.append((blob, "purged: give --from with a folder or file that has it"))
                continue
            con.execute("DELETE FROM removals WHERE blob=?", (blob,))
            archive.put_blob(blob, data, kind)
        con.commit()
        done += 1
        touched.update(messages_of(con, blob))
    search.reindex(archive, touched)
    return done, problems


def _find_backup_blob(folder, blob):
    """The attachment from another archive or backup folder (blobs/ab/cd/<hash>, raw or zlib)."""
    import zlib
    base = os.path.abspath(os.path.expanduser(folder))
    for p in (os.path.join(base, "blobs", blob[:2], blob[2:4], blob), os.path.join(base, "trash", blob)):
        if os.path.isfile(p):
            with open(p, "rb") as f:
                payload = f.read()
            for data in (payload, _try(zlib.decompress, payload)):
                if data is not None and blake(data) == blob:
                    return data
    return None


def _try(fn, x):
    try:
        return fn(x)
    except Exception:
        return None


def purge(archive, now=False, blobs=None):
    """Delete from the trash the attachments whose trash period is over (all of them with now). (count, bytes)."""
    con = archive.con
    q = "SELECT blob, stored FROM removals WHERE purged_at IS NULL"
    args = []
    if not now:
        q += " AND purge_after <= ?"
        args.append(time.time())
    rows = con.execute(q, args).fetchall()
    if blobs is not None:
        rows = [r for r in rows if r[0] in set(blobs)]
    n = freed = 0
    for blob, stored in rows:
        for p in (archive.trash_path(blob), archive.blob_path(blob)):
            if os.path.exists(p):
                os.unlink(p)
        con.execute("DELETE FROM blobs WHERE hash=?", (blob,))
        con.execute("UPDATE removals SET purged_at=? WHERE blob=?", (time.time(), blob))
        con.commit()
        n += 1
        freed += stored or 0
    return n, freed


def trash(con):
    """Removed attachments, newest first, with where they are."""
    keys = ("blob", "filename", "kind", "size", "stored", "action", "saved_to", "replace", "removed_at",
            "purge_after", "purged_at")
    out = []
    for r in con.execute("SELECT %s FROM removals ORDER BY removed_at DESC" % ", ".join(keys)):
        d = dict(zip(keys, r))
        d["messages"] = len(messages_of(con, d["blob"]))
        d["message"] = (messages_of(con, d["blob"]) or [None])[0]
        out.append(d)
    return out


def totals(con):
    one = lambda sql, *a: con.execute(sql, a).fetchone()[0] or 0  # noqa: E731
    return {"removed": one("SELECT count(*) FROM removals"),
            "removed_size": one("SELECT sum(size) FROM removals"),
            "in_trash": one("SELECT count(*) FROM removals WHERE purged_at IS NULL"),
            "in_trash_stored": one("SELECT sum(stored) FROM removals WHERE purged_at IS NULL"),
            "purged_stored": one("SELECT sum(stored) FROM removals WHERE purged_at IS NOT NULL")}


# ---------------------------------------------------------------- what stands in place of a removed attachment
def info(con, blob):
    """The removal of one attachment with its texts, or None if it was not removed."""
    row = con.execute("SELECT filename, mime, kind, size, action, saved_to, replace, removed_at, purge_after, "
                      "purged_at FROM removals WHERE blob=?", (blob,)).fetchone()
    if row is None:
        return None
    d = dict(zip(("filename", "mime", "kind", "size", "action", "saved_to", "replace", "removed_at", "purge_after",
                  "purged_at"), row))
    d["blob"] = blob
    t = texts(con, blob)
    d["summary"] = t.get("summary", {}).get("text") if d["replace"] == "summary" else None
    d["summary_method"] = t.get("summary", {}).get("method")
    d["extract"] = t.get("extract", {}).get("text") if d["replace"] in ("extract", "summary") else None
    d["extract_method"] = t.get("extract", {}).get("method")
    return d


def note(d):
    """The text of the attachment that stands in place of a removed one."""
    from .space import human
    lines = ["bitacora removed this attachment from the archive on %s." % _date(d["removed_at"]), "",
             "Name:     %s" % (d["filename"] or "-"),
             "Type:     %s%s" % (d["mime"] or "-", " (%s)" % d["kind"] if d["kind"] else ""),
             "Size:     %s (%d bytes)" % (human(d["size"]), d["size"] or 0),
             "BLAKE2b:  %s" % d["blob"]]
    if d["saved_to"]:
        lines.append("Saved to: %s" % d["saved_to"])
    if d["purged_at"]:
        lines.append("State:    deleted on %s" % _date(d["purged_at"]))
    else:
        lines.append("State:    in the trash until %s (bitacora restore %s)" % (_date(d["purge_after"]),
                                                                           d["blob"][:12]))
    if d.get("summary"):
        lines += ["", "Summary (%s):" % (d["summary_method"] or "model"), d["summary"]]
    if d.get("extract"):
        lines += ["", "Text of the attachment (%s):" % d["extract_method"], d["extract"]]
    elif d["replace"] in ("extract", "summary"):
        lines += ["", "(no text could be read from it)"]
    return "\n".join(lines) + "\n"


def _param(name):
    import urllib.parse
    try:
        name.encode("ascii")
        if '"' not in name and "\\" not in name:
            return 'filename="%s"' % name
    except UnicodeEncodeError:
        pass
    safe = "".join(c if c.isascii() and c.isprintable() and c not in '"\\' else "_" for c in name)
    return "filename=\"%s\";\n filename*=utf-8''%s" % (safe, urllib.parse.quote(name, safe=""))


def replacements(con, refs):
    """{blob: (header lines, text)} for the removed attachments among refs (see skeleton.rebuild_edited)."""
    out = {}
    for blob in set(refs):
        d = info(con, blob)
        if d is None:
            continue
        name = _safe_name(d["filename"] or "attachment") + ".txt"
        param = _param(name)
        headers = [b"Content-Type: text/plain; charset=utf-8",
                   ("Content-Disposition: attachment; %s" % param).encode("utf-8"),
                   b"Content-Transfer-Encoding: base64",
                   ("X-Bitacora-Removed: %s; size=%d" % (blob, d["size"] or 0)).encode("ascii")]
        out[blob] = ([h for line in headers for h in line.split(b"\n")], note(d).encode("utf-8"))
    return out
