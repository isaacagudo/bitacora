"""The archive: one folder with bitacora.db (SQLite) and blobs/ (attachments, one file per content).

Layout:
    <archive>/bitacora.db
    <archive>/blobs/ab/cd/<blake2b-160 hex>     decoded attachment content, raw or zlib (see blobs.codec)
    <archive>/trash/<blake2b-160 hex>           a removed attachment, until it is purged (ADR 0008)

Nothing outside the archive folder is ever written.
"""

import os
import sqlite3
import sys
import tempfile
import zlib

SCHEMA_VERSION = 6   # 2: search index, people, lists; 3: vectors and topics; 4: removed attachments;
#                      5: where archivero found each source, backups, receipts (ADR 0009);
#                      6: copies.original, the file a converted copy was made from (.msg, ADR 0010)
DB_NAME = "bitacora.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

-- What was read: an mbox file, or a folder of one-file-per-message mail (emlx, maildir, eml),
-- on disk (inner_path '') or inside a zip (path = the zip). A source whose files changed since the last import
-- is read again as a new row: the old row and its copies stay, so nothing a source lost is lost here.
--   status: reading | ok | error
CREATE TABLE IF NOT EXISTS sources (
    id          INTEGER PRIMARY KEY,
    path        TEXT NOT NULL,
    inner_path  TEXT NOT NULL DEFAULT '',
    format      TEXT,              -- mbox | emlx | maildir | eml
    folder      TEXT,              -- mail folder name (Inbox, Sent…), from the file or folder name
    size        INTEGER,
    mtime       REAL,              -- newest modification time of its files: an upper bound for its dates
    fingerprint TEXT,              -- what was read, to skip unchanged sources on the next import
    n_copies    INTEGER,           -- messages stored in it, deleted ones included
    n_deleted   INTEGER,           -- marked deleted but still stored (Thunderbird before compaction…)
    n_unique    INTEGER,           -- distinct messages after merging duplicates
    n_elsewhere INTEGER,           -- of those, how many also exist in another source
    n_doubtful  INTEGER,           -- messages whose date is doubtful
    date_min    TEXT,
    date_max    TEXT,
    status      TEXT,
    note        TEXT,
    imported_at REAL,
    origin_container TEXT,         -- where the mailbox is in the backup, as archivero names it (ADR 0009):
    origin_path      TEXT,         --   '' and the path on disk, or the archive and the path inside it
    origin_inbox     TEXT,         -- the archivero inbox folder it was read from, if any
    content_hash     TEXT,         -- BLAKE2b of a one-file mailbox, when known: the same bytes are not read twice
    UNIQUE (path, inner_path, fingerprint)
);

-- One row per distinct message, keyed by a hash of its content (sender, recipients, subject, Date,
-- Message-ID, decoded text and attachment hashes; ADR 0003). Dates are UTC 'YYYY-MM-DD HH:MM:SS'.
CREATE TABLE IF NOT EXISTS messages (
    hash           TEXT PRIMARY KEY,
    canon          TEXT,           -- the message it is the same as (a damaged copy merged into a better one)
    message_id     TEXT,
    in_reply_to    TEXT,
    refs           TEXT,           -- References, space separated
    subject        TEXT,
    subject_key    TEXT,           -- without Re:/Fwd:/list tags, lower case
    sender         TEXT,           -- address
    sender_name    TEXT,
    recipients     TEXT,           -- To and Cc addresses, comma separated
    list_id        TEXT,
    date           TEXT,           -- the date shown on the timeline
    date_source    TEXT,           -- date | received | envelope | NULL
    date_header    TEXT,           -- the Date header as written
    date_offset    INTEGER,        -- sender's zone in minutes, when the Date header has one
    date_skew      REAL,           -- Date minus the first Received, in seconds (a sender's clock error)
    received_first TEXT,
    received_last  TEXT,
    date_flags     TEXT,           -- why the date is doubtful, comma separated (empty = consistent)
    fields         INTEGER,        -- how many of sender, recipients, subject, date, Message-ID it has
    size           INTEGER,
    body_hash      TEXT,           -- decoded text and attachment hashes only
    body_len       INTEGER,
    n_attachments  INTEGER,
    embedded_in    TEXT,           -- a forwarded message: the message that carries it
    copies         INTEGER,        -- stored copies across all sources
    all_deleted    INTEGER,        -- every copy is marked deleted
    hidden         INTEGER DEFAULT 0, -- a duplicate merged into canon: left out of normal views
    id_conflict    INTEGER DEFAULT 0, -- its Message-ID is shared by a different message
    parent         TEXT,           -- the message it answers, after the checks of ADR 0003
    parent_why     TEXT,           -- in-reply-to | references
    thread         TEXT,           -- hash of the first message of its thread
    thread_note    TEXT,           -- links refused and why
    imported_at    REAL
);
CREATE INDEX IF NOT EXISTS idx_messages_mid ON messages(message_id);
CREATE INDEX IF NOT EXISTS idx_messages_body ON messages(body_hash);
CREATE INDEX IF NOT EXISTS idx_messages_date ON messages(date);
CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread);
CREATE INDEX IF NOT EXISTS idx_messages_sender ON messages(sender);

-- Every stored copy of every message, rebuilt byte for byte from its skeleton and the blobs.
CREATE TABLE IF NOT EXISTS copies (
    source     INTEGER NOT NULL,   -- sources.id
    locator    TEXT NOT NULL,      -- '@<byte offset>' in an mbox, or the file inside a folder source
    hash       TEXT NOT NULL,      -- messages.hash
    raw_hash   TEXT NOT NULL,      -- BLAKE2b-160 of the bytes as stored in the source
    skeleton   TEXT NOT NULL,      -- skeletons.hash
    copy_hash  TEXT,               -- the bytes minus what mail programs add when saving: identical copies share it
    size       INTEGER,
    deleted    INTEGER DEFAULT 0,
    flags      TEXT,
    envelope   TEXT,               -- date written by the program that stored it
    damage     TEXT,               -- why this copy looks damaged, comma separated
    original   TEXT,               -- blob of the file this copy was converted from (an Outlook .msg), else NULL
    PRIMARY KEY (source, locator)
);
CREATE INDEX IF NOT EXISTS idx_copies_hash ON copies(hash);
CREATE INDEX IF NOT EXISTS idx_copies_raw ON copies(raw_hash);

-- The message bytes with each base64 attachment replaced by a marker (ADR 0002), zlib-compressed.
CREATE TABLE IF NOT EXISTS skeletons (
    hash  TEXT PRIMARY KEY,        -- BLAKE2b-160 of the skeleton bytes
    size  INTEGER,                 -- uncompressed
    split INTEGER NOT NULL,        -- 1: has markers to fill from blobs; 0: the message as it was
    data  BLOB NOT NULL
);

-- Attachment contents, one file each under blobs/. refs counts the skeletons that point to it.
CREATE TABLE IF NOT EXISTS blobs (
    hash    TEXT PRIMARY KEY,      -- BLAKE2b-160 of the decoded content: the same as archivero's files.full_hash
    size    INTEGER,
    stored  INTEGER,               -- bytes on disk
    codec   TEXT,                  -- raw | zlib
    kind    TEXT                   -- from the first bytes: zip, pdf, jpeg…
);

-- Attachments of each message, decoded in memory. blob is set when the content is in blobs/.
CREATE TABLE IF NOT EXISTS attachments (
    message    TEXT NOT NULL,      -- messages.hash
    part       TEXT NOT NULL,      -- leaf number in the message
    filename   TEXT,
    mime       TEXT,               -- declared type
    kind       TEXT,               -- detected from the first bytes ('message' = forwarded mail)
    ext        TEXT,
    category   TEXT,
    size       INTEGER,
    hash       TEXT,               -- BLAKE2b-160 of the decoded content
    stored     TEXT,               -- blob | inline (kept inside the skeleton: not base64, small, or not re-encodable)
    truncated  INTEGER DEFAULT 0,
    note       TEXT,
    PRIMARY KEY (message, part)
);
CREATE INDEX IF NOT EXISTS idx_attachments_hash ON attachments(hash);

-- Files inside attached archives, nested ones included ('a.zip/b.zip/c.jpg'), keyed by the archive's hash.
CREATE TABLE IF NOT EXISTS attachment_members (
    archive    TEXT NOT NULL,
    inner_path TEXT NOT NULL,
    depth      INTEGER,
    size       INTEGER,
    mtime      REAL,
    encrypted  INTEGER DEFAULT 0,
    ext        TEXT,
    category   TEXT,
    hash       TEXT,
    note       TEXT,
    PRIMARY KEY (archive, inner_path)
);
CREATE INDEX IF NOT EXISTS idx_attachment_members_hash ON attachment_members(hash);

CREATE TABLE IF NOT EXISTS errors (path TEXT, error TEXT, at REAL);
"""

# Already-compressed contents are stored as they are; anything else is tried with zlib.
COMPRESSED_KINDS = {"zip", "rar", "7z", "gzip", "bzip2", "xz", "jpeg", "png", "gif", "mp3", "iso-bmff?"}


class Archive:
    def __init__(self, path, create=False):
        self.path = os.path.abspath(os.path.expanduser(path))
        self.db_path = os.path.join(self.path, DB_NAME)
        if not os.path.exists(self.db_path):
            if not create:
                sys.exit("No archive at %s. Create it with: bitacora --archive %s init" % (self.path, path))
            os.makedirs(os.path.join(self.path, "blobs"), exist_ok=True)
        self.con = sqlite3.connect(self.db_path)
        self.con.executescript(SCHEMA)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        v = self.get_meta("schema_version")
        if v is not None and int(v) > SCHEMA_VERSION:
            sys.exit("Archive %s was created by a newer bitacora (schema %s)." % (self.path, v))
        from . import detach, handoff, history, meaning, search
        if "original" not in {r[1] for r in self.con.execute("PRAGMA table_info(copies)")}:
            self.con.execute("ALTER TABLE copies ADD COLUMN original TEXT")     # schema 6
        self.con.execute("CREATE INDEX IF NOT EXISTS idx_copies_original ON copies(original) WHERE original IS NOT NULL")
        handoff.setup(self.con)             # schema 5 columns and tables
        search.setup(self.con)              # schema 2, 3 and 4 tables: an older archive just gains them
        meaning.setup(self.con)
        detach.setup(self.con)
        history.attach(self.con, self.path)
        if v is None or int(v) < SCHEMA_VERSION:
            self.set_meta("schema_version", SCHEMA_VERSION)
            self.con.commit()

    @classmethod
    def read_only(cls, path):
        """The archive opened for reading only (the web interface opens one per thread)."""
        import urllib.parse
        a = cls.__new__(cls)
        a.path = os.path.abspath(os.path.expanduser(path))
        a.db_path = os.path.join(a.path, DB_NAME)
        a.con = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(a.db_path), uri=True)
        from . import history
        history.attach(a.con, a.path)       # the one file it writes: what was opened (ADR 0005)
        return a

    # ---------------------------------------------------------------- meta
    def get_meta(self, key, default=None):
        row = self.con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key, value):
        self.con.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (key, str(value)))

    # ---------------------------------------------------------------- blobs
    def blob_path(self, h):
        return os.path.join(self.path, "blobs", h[:2], h[2:4], h)

    def has_blob(self, h):
        return self.con.execute("SELECT 1 FROM blobs WHERE hash=?", (h,)).fetchone() is not None

    def trash_path(self, h):
        return os.path.join(self.path, "trash", h)

    def put_blob(self, h, data, kind=None):
        """Store decoded content once. Returns the bytes written (0 if it was already there, or if it was removed:
        a removed attachment found again in another mailbox stays removed; ADR 0008)."""
        if self.con.execute("SELECT 1 FROM removals WHERE blob=?", (h,)).fetchone():
            self.removed_seen = getattr(self, "removed_seen", 0) + 1
            return 0
        if self.has_blob(h) and os.path.exists(self.blob_path(h)):
            return 0
        codec, payload = "raw", data
        if kind not in COMPRESSED_KINDS and len(data) > 256:
            z = zlib.compress(data, 6)
            if len(z) < 0.9 * len(data):
                codec, payload = "zlib", z
        path = self.blob_path(h)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        self.con.execute("INSERT OR REPLACE INTO blobs(hash, size, stored, codec, kind) VALUES(?,?,?,?,?)",
                         (h, len(data), len(payload), codec, kind))
        return len(payload)

    def get_blob(self, h, trash=False):
        """The decoded content, or None if it is not stored (or removed; with trash=True, read from the trash too)."""
        row = self.con.execute("SELECT codec FROM blobs WHERE hash=?", (h,)).fetchone()
        if row is None:
            return None
        path = self.blob_path(h)
        if trash and not os.path.exists(path):
            path = self.trash_path(h)
        try:
            with open(path, "rb") as f:
                payload = f.read()
        except FileNotFoundError:
            return None
        return zlib.decompress(payload) if row[0] == "zlib" else payload

    # ---------------------------------------------------------------- skeletons
    def put_skeleton(self, h, data, split):
        if self.con.execute("SELECT 1 FROM skeletons WHERE hash=?", (h,)).fetchone():
            return 0
        z = zlib.compress(data, 6)
        self.con.execute("INSERT INTO skeletons(hash, size, split, data) VALUES(?,?,?,?)",
                         (h, len(data), int(split), z))
        return len(z)

    def rebuild_copy(self, skeleton_hash, missing=None):
        """The original bytes of a stored copy, or None if the skeleton is not there.

        missing(hash) is called for a blob that cannot be read; without it a missing blob raises KeyError.
        """
        from .skeleton import rebuild
        row = self.con.execute("SELECT split, data FROM skeletons WHERE hash=?", (skeleton_hash,)).fetchone()
        if row is None:
            return None
        data = zlib.decompress(row[1])
        return rebuild(data, self.get_blob, missing) if row[0] else data

    def original_copy(self, skeleton_hash):
        """The bytes as they were read, also for a copy whose attachments are in the trash (ADR 0008).
        None if the skeleton is not there; KeyError if an attachment was purged."""
        from .skeleton import rebuild
        row = self.con.execute("SELECT split, data FROM skeletons WHERE hash=?", (skeleton_hash,)).fetchone()
        if row is None:
            return None
        data = zlib.decompress(row[1])
        return rebuild(data, lambda h: self.get_blob(h, trash=True)) if row[0] else data

    def message_bytes(self, skeleton_hash):
        """(bytes, edited) of a stored copy as the interfaces and exports give it: byte for byte as it was read,
        or, when some of its attachments were removed, with each one replaced by a short text attachment that says
        what it was and holds its extract or summary (ADR 0008). None if the skeleton is not there."""
        from . import detach
        from .skeleton import blob_refs, rebuild, rebuild_edited
        row = self.con.execute("SELECT split, data FROM skeletons WHERE hash=?", (skeleton_hash,)).fetchone()
        if row is None:
            return None, False
        data = zlib.decompress(row[1])
        if not row[0]:
            return data, False
        repl = detach.replacements(self.con, blob_refs(data))
        if not repl:
            return rebuild(data, self.get_blob, lambda h: b""), False
        return rebuild_edited(data, self.get_blob, repl), True

    def close(self):
        try:
            self.con.commit()
        except sqlite3.ProgrammingError:     # already closed
            return
        self.con.close()
