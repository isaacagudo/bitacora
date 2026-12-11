"""Search (ADR 0004): a full-text index over subject, people, text and attachment names, Gmail-like filters,
and the people and mailing lists of the archive. One query layer for the command line, the text interface and
the web interface.

Query syntax (terms are ANDed; accents and case are ignored; words of 4 letters or more also match longer
words, so "reunion" finds "reuniones"):

    word  "exact phrase"  -word          text anywhere: subject, people, text, attachment names
    from:ana   to:pedro   with:ana       sender / recipients / either (address or name, part of it)
    subject:cena   file:informe          only in the subject / in attachment names (also inside attached zips)
    list:ofertas                         mailing list (List-Id)
    has:attachment  has:pdf  has:zip     with attachments, of a kind
    has:removed                          with an attachment removed from the archive (ADR 0008)
    after:2003-03  before:2004  year:2003   dates (inclusive, partial dates allowed)
    label:Trabajo                        a label or any label inside it (Trabajo/Proyecto): own labels and
                                         the mail folders the copies were found in
    in:Inbox  folder:Inbox               only the mail folder of any copy
    size:>5M  larger:5M  smaller:100k    message size (k, M, G)
    attachment:>1M                       with an attachment of that size (still stored)
    topic:3                              messages of a topic (see `bitacora topics`)
    is:deleted  is:duplicate  is:doubtful-date  is:reply  is:undated
    is:seen                              messages you opened (text or web interface)
    thread:<hash>                        every message of the thread of a message

Messages you opened recently rank higher among equally good matches; order "seen" lists them first.
"""

import re
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS search_ids (id INTEGER PRIMARY KEY, hash TEXT UNIQUE NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
    subject, people, body, files, tokenize = 'unicode61 remove_diacritics 2');

-- One row per address seen in From, To or Cc (ADR 0004). A person with several addresses is merged later.
CREATE TABLE IF NOT EXISTS people (
    address  TEXT PRIMARY KEY,
    name     TEXT,            -- the name most often written with it in From
    n_from   INTEGER,         -- messages they sent
    n_to     INTEGER,         -- messages they received (To or Cc)
    first    TEXT,            -- first and last message from or to them
    last     TEXT,
    is_owner INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS lists (
    list_id   TEXT PRIMARY KEY,
    n         INTEGER,
    senders   INTEGER,
    first     TEXT,
    last      TEXT
);
"""

TOKEN_RE = re.compile(r'(-?)(?:(\w[\w-]*):)?("([^"]*)"|\S+)')
WORD_RE = re.compile(r"\w+", re.UNICODE)
DATE_RE = re.compile(r"^(\d{4})(?:[-/](\d{1,2}))?(?:[-/](\d{1,2}))?$")
KIND_WORDS = {"pdf": ("pdf",), "zip": ("zip", "rar", "7z", "tar", "gzip"), "image": ("jpeg", "png", "gif", "tiff",
              "bmp", "heic", "webp"), "photo": ("jpeg", "png", "heic"), "office": ("ole2", "zip-office", "docx",
              "xlsx", "pptx", "odf"), "message": ("message",)}


REMOVED = ("m.hash IN (WITH RECURSIVE up(h) AS (SELECT a.message FROM attachments a JOIN removals r ON r.blob=a.hash "
           "UNION SELECT x.embedded_in FROM messages x JOIN up ON x.hash=up.h WHERE x.embedded_in IS NOT NULL) "
           "SELECT h FROM up)")


def setup(con):
    con.executescript(SCHEMA)


# ---------------------------------------------------------------- index
def index(archive, quiet=True):
    """Add to the index the messages not in it yet; returns how many were added."""
    from . import view
    con = archive.con
    setup(con)
    con.execute("DELETE FROM search_fts WHERE rowid IN (SELECT id FROM search_ids WHERE hash NOT IN "
                "(SELECT hash FROM messages WHERE hidden=0 AND embedded_in IS NULL))")
    con.execute("DELETE FROM search_ids WHERE hash NOT IN (SELECT hash FROM messages WHERE hidden=0 AND "
                "embedded_in IS NULL)")
    todo = con.execute("SELECT m.hash, m.subject, m.sender, m.sender_name, m.recipients FROM messages m "
                       "WHERE m.hidden=0 AND m.embedded_in IS NULL AND m.hash NOT IN (SELECT hash FROM search_ids)"
                       ).fetchall()
    t0 = time.time()
    for n, (h, subject, sender, sender_name, recipients) in enumerate(todo, 1):
        sk = con.execute("SELECT skeleton FROM copies WHERE hash=? ORDER BY deleted, coalesce(damage,'')<>'' "
                         "LIMIT 1", (h,)).fetchone()
        people = " ".join(filter(None, [sender_name, sender, (recipients or "").replace(",", " ")]))
        body = ""
        if sk:
            try:
                msg = view.parse_raw(archive.message_bytes(sk[0])[0])
                body = view.body_text(msg)
                people += " " + view.header_people(msg)
            except Exception:
                pass
        files = " ".join(f for (f,) in con.execute(
            "SELECT filename FROM attachments WHERE message=? UNION ALL SELECT m.inner_path FROM attachments a "
            "JOIN attachment_members m ON m.archive=a.hash WHERE a.message=?", (h, h)) if f)
        extra = [t for (t,) in con.execute(
            "WITH RECURSIVE down(h) AS (SELECT ? UNION SELECT m.hash FROM messages m JOIN down "
            "ON m.embedded_in=down.h) "
            "SELECT DISTINCT t.text FROM attachments a JOIN down ON a.message=down.h JOIN attachment_text t "
            "ON t.blob=a.hash WHERE coalesce(t.text,'')<>''", (h,))]
        if extra:            # text extracted from attachments, or their summary (ADR 0008)
            body = body + "\n\n" + "\n\n".join(extra)
        cur = con.execute("INSERT INTO search_ids(hash) VALUES(?)", (h,))
        con.execute("INSERT INTO search_fts(rowid, subject, people, body, files) VALUES(?,?,?,?,?)",
                    (cur.lastrowid, subject or "", people, body[:2_000_000], files))
        if n % 500 == 0:
            con.commit()
            if not quiet:
                print("\r  search index: %d/%d" % (n, len(todo)), end="", flush=True)
    con.commit()
    if not quiet and todo:
        print("\rSearch index: %d messages added in %.0f s." % (len(todo), time.time() - t0))
    return len(todo)


def reindex(archive, hashes):
    """Index these messages again (their attachments were removed or restored)."""
    con = archive.con
    hashes = list(hashes)
    for i in range(0, len(hashes), 500):
        chunk = hashes[i:i + 500]
        marks = ",".join("?" * len(chunk))
        con.execute("DELETE FROM search_fts WHERE rowid IN (SELECT id FROM search_ids WHERE hash IN (%s))" % marks,
                    chunk)
        con.execute("DELETE FROM search_ids WHERE hash IN (%s)" % marks, chunk)
    if hashes:
        index(archive)
    con.commit()


# ---------------------------------------------------------------- people and lists
def refresh_people(con):
    """Rebuild the people and lists tables from the messages (cheap; run after every analysis)."""
    setup(con)
    con.execute("DELETE FROM people")
    con.execute("DELETE FROM lists")
    stats = {}
    names = {}
    for sender, name, rcpt, date in con.execute(
            "SELECT sender, sender_name, recipients, date FROM messages WHERE hidden=0 AND embedded_in IS NULL"):
        if sender:
            s = stats.setdefault(sender, [0, 0, None, None])
            s[0] += 1
            if name:
                names.setdefault(sender, {}).setdefault(name, 0)
                names[sender][name] += 1
            _span(s, date)
        for addr in set(filter(None, (rcpt or "").split(","))):
            s = stats.setdefault(addr, [0, 0, None, None])
            s[1] += 1
            _span(s, date)
    owners = set(owner_addresses(con, stats))
    con.executemany("INSERT INTO people(address, name, n_from, n_to, first, last, is_owner) VALUES(?,?,?,?,?,?,?)",
                    [(a, max(names[a].items(), key=lambda x: x[1])[0] if a in names else "", s[0], s[1], s[2],
                      s[3], int(a in owners)) for a, s in stats.items()])
    con.execute("INSERT INTO lists(list_id, n, senders, first, last) SELECT list_id, count(*), "
                "count(DISTINCT sender), min(date), max(date) FROM messages WHERE hidden=0 AND embedded_in IS NULL "
                "AND coalesce(list_id,'')<>'' GROUP BY list_id")


def _span(s, date):
    if date:
        s[2] = date if s[2] is None or date < s[2] else s[2]
        s[3] = date if s[3] is None or date > s[3] else s[3]


def owner_addresses(con, stats=None):
    """The archive owner's addresses: set with `bitacora owner`, or else the address in the most messages
    when it is in at least a third of them."""
    v = con.execute("SELECT value FROM meta WHERE key='owner'").fetchone()
    if v and v[0]:
        return [a.strip().lower() for a in v[0].split(",") if a.strip()]
    if stats is None:
        return [a for (a,) in con.execute("SELECT address FROM people WHERE is_owner=1")]
    total = con.execute("SELECT count(*) FROM messages WHERE hidden=0 AND embedded_in IS NULL").fetchone()[0]
    if not stats or not total:
        return []
    best, s = max(stats.items(), key=lambda x: x[1][0] + x[1][1])
    return [best] if s[0] + s[1] >= total / 3 else []


def people(con, q="", limit=100, order="messages"):
    """People, most messages first (or by first contact with order='first')."""
    where, args = "is_owner=0", []
    if q:
        where += " AND (address LIKE ? OR name LIKE ?)"
        args += ["%" + q + "%", "%" + q + "%"]
    by = {"messages": "n_from + n_to DESC", "first": "first", "last": "last DESC", "name": "coalesce(name, address)"
          }.get(order, "n_from + n_to DESC")
    return [dict(zip(("address", "name", "n_from", "n_to", "first", "last"), r)) for r in con.execute(
        "SELECT address, name, n_from, n_to, first, last FROM people WHERE " + where + " ORDER BY " + by +
        " LIMIT ?", args + [limit])]


def lists(con, limit=200):
    return [dict(zip(("list_id", "n", "senders", "first", "last"), r)) for r in con.execute(
        "SELECT list_id, n, senders, first, last FROM lists ORDER BY n DESC LIMIT ?", (limit,))]


# ---------------------------------------------------------------- queries
def _fts_term(word, column=None):
    words = WORD_RE.findall(word)
    if not words:
        return None
    if len(words) == 1:
        w = words[0]
        t = '"%s"%s' % (w, "*" if len(w) >= 4 else "")
    else:
        t = '"%s"' % " ".join(words)       # a phrase, or a word with dots or dashes
    return "%s : %s" % (column, t) if column else t


def _date_bound(s, end):
    m = DATE_RE.match(s)
    if not m:
        raise ValueError("date as YYYY, YYYY-MM or YYYY-MM-DD: %s" % s)
    y, mo, d = int(m.group(1)), m.group(2), m.group(3)
    if not end:
        return "%04d-%02d-%02d" % (y, int(mo or 1), int(d or 1))
    if d:
        return "%04d-%02d-%02d 23:59:59" % (y, int(mo), int(d))
    if mo:
        return "%04d-%02d-31 23:59:59" % (y, int(mo))
    return "%04d-12-31 23:59:59" % y


SIZE_RE = re.compile(r"^(<=|>=|<|>)?\s*(\d+(?:[.,]\d+)?)\s*([kmgKMG]?)[bB]?$")


def _size_bound(value, default_op):
    """('>', bytes) from '>5M', '500k', '<=1.5G'."""
    m = SIZE_RE.match(value.strip())
    if not m:
        raise ValueError("size as 500k, 5M, >1G or <100k: %s" % value)
    n = float(m.group(2).replace(",", "."))
    n *= {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}[m.group(3).lower()]
    return m.group(1) or default_op, int(n)


def parse_query(q):
    """(fts expression or None, negative fts expression or None, SQL conditions, SQL arguments)."""
    pos, neg, conds, args = [], [], [], []
    for m in TOKEN_RE.finditer(q or ""):
        minus, key, value = m.group(1), (m.group(2) or "").lower(), m.group(4) if m.group(4) is not None \
            else m.group(3)
        if not key:
            t = _fts_term(value)
            if t:
                (neg if minus else pos).append(t)
            continue
        like = "%" + value.lower() + "%"
        c, a = None, []
        if key == "from":
            c, a = "(lower(m.sender) LIKE ? OR lower(m.sender_name) LIKE ?)", [like, like]
        elif key in ("to", "cc"):
            c, a = "(lower(m.recipients) LIKE ? OR m.hash IN (SELECT i.hash FROM search_ids i JOIN search_fts f ON " \
                   "f.rowid=i.id WHERE search_fts MATCH ?))", [like, _fts_term(value, "people") or '""']
        elif key == "with":
            c, a = "(lower(m.sender) LIKE ? OR lower(m.sender_name) LIKE ? OR lower(m.recipients) LIKE ?)", \
                [like, like, like]
        elif key == "list":
            c, a = "lower(m.list_id) LIKE ?", [like]
        elif key == "subject":
            t = _fts_term(value, "subject")
            if t:
                (neg if minus else pos).append(t)
            continue
        elif key in ("file", "filename"):
            t = _fts_term(value, "files")
            if t:
                (neg if minus else pos).append(t)
            continue
        elif key == "has":
            v = value.lower()
            if v in ("attachment", "attachments", "adjunto"):
                c = "m.n_attachments > 0"
            elif v in ("removed", "quitado"):
                c = REMOVED
            else:
                kinds = KIND_WORDS.get(v, (v,))
                c = "m.hash IN (SELECT message FROM attachments WHERE kind IN (%s) OR lower(ext)=?)" % \
                    ",".join("?" * len(kinds))
                a = list(kinds) + [v]
        elif key == "after":
            c, a = "m.date >= ?", [_date_bound(value, False)]
        elif key == "before":
            c, a = "m.date <= ?", [_date_bound(value, True)]
        elif key == "year":
            c, a = "m.date BETWEEN ? AND ?", [_date_bound(value, False), _date_bound(value, True)]
        elif key == "label":
            from . import labels
            c, a = labels.condition(value)
        elif key in ("size", "larger", "smaller", "attachment"):
            op, n = _size_bound(value, {"larger": ">=", "smaller": "<"}.get(key, ">="))
            c = ("m.size %s ?" % op) if key != "attachment" else \
                "m.hash IN (SELECT message FROM attachments WHERE size %s ? AND " \
                "hash NOT IN (SELECT blob FROM removals))" % op
            a = [n]
        elif key in ("in", "folder"):
            c, a = "m.hash IN (SELECT c.hash FROM copies c JOIN sources s ON s.id=c.source WHERE lower(s.folder)=?)",\
                [value.lower()]
        elif key == "is":
            v = value.lower()
            c = {"deleted": "m.all_deleted=1", "duplicate": "m.copies>1", "doubtful-date":
                 "coalesce(m.date_flags,'')<>''", "reply": "m.parent IS NOT NULL", "undated": "m.date IS NULL",
                 "seen": "v.last_seen IS NOT NULL"
                 }.get(v)
            if c is None:
                raise ValueError("unknown is:%s" % value)
        elif key == "topic":
            c, a = "m.hash IN (SELECT hash FROM topic_members WHERE topic=?)", [int(value)]
        elif key == "thread":
            c, a = "m.thread = (SELECT thread FROM messages WHERE hash LIKE ? LIMIT 1)", [value.lower() + "%"]
        else:
            t = _fts_term(m.group(0).lstrip("-"))     # "word:word" that is not a filter: plain text
            if t:
                (neg if minus else pos).append(t)
            continue
        if c:
            conds.append(("NOT " if minus else "") + c)
            args += a
    return pos, (" OR ".join(neg) or None), conds, args


SEEN = ("LEFT JOIN (SELECT hash, max(at) AS last_seen, count(*) AS n_seen FROM st.views GROUP BY hash) v "
        "ON v.hash=m.hash")
# Recently opened messages come first among equally good matches (ADR 0005): a boost that fades over weeks.
BOOST = ("coalesce(4.0 / (1.0 + (julianday('now') - julianday(v.last_seen, 'unixepoch')) / 7.0) "
         "+ 0.5 * min(v.n_seen, 6), 0)")
ORDERS = ("relevance", "newest", "oldest", "seen", "largest")


def _build(q, relax=False):
    """(from, where, args, has_text) for a query; relax joins the words with OR instead of AND."""
    pos, neg, conds, args = parse_query(q)
    where = ["m.hidden=0", "m.embedded_in IS NULL"]
    a = []
    frm = "messages m " + SEEN
    if pos:
        frm += " JOIN search_ids i ON i.hash=m.hash JOIN search_fts f ON f.rowid=i.id"
        where.insert(0, "search_fts MATCH ?")
        a.append((" OR " if relax else " AND ").join(pos))
    where += conds
    a += args
    if neg:
        where.append("m.hash NOT IN (SELECT i2.hash FROM search_ids i2 JOIN search_fts f2 ON f2.rowid=i2.id "
                     "WHERE search_fts MATCH ?)")
        a.append(neg)
    return frm, " AND ".join(where), a, bool(pos)


def search(con, q, limit=50, offset=0, order=None, relax=False):
    """Messages matching q: list of dicts. order: 'relevance' (default with words: best match, recently
    opened ones first among equals), 'newest' (default without words), 'oldest' ("who first wrote to me
    about..."), 'seen' (most recently opened first)."""
    frm, where, args, text = _build(q, relax)
    order = order or ("relevance" if text else "newest")
    if order not in ORDERS:
        raise ValueError("order: one of %s" % ", ".join(ORDERS))
    if text:
        rank = "bm25(search_fts, 4.0, 2.0, 1.0, 2.0) - " + BOOST
        snippet = "snippet(search_fts, 2, '[', ']', ' … ', 12)"
    else:
        rank = "-" + BOOST
        snippet = "NULL"
    by = {"relevance": rank + ", m.date DESC", "newest": "m.date IS NULL, m.date DESC",
          "oldest": "m.date IS NULL, m.date", "seen": "v.last_seen IS NULL, v.last_seen DESC, m.date DESC",
          "largest": "m.size DESC, m.date DESC"}[order]
    sql = ("SELECT m.hash, m.date, m.sender, m.sender_name, m.recipients, m.subject, m.n_attachments, m.thread, "
           "m.all_deleted, m.date_flags, m.list_id, %s, v.last_seen, v.n_seen, m.size FROM %s WHERE %s ORDER BY %s "
           "LIMIT ? OFFSET ?" % (snippet, frm, where, by))
    keys = ("hash", "date", "sender", "sender_name", "recipients", "subject", "n_attachments", "thread",
            "deleted", "date_flags", "list_id", "snippet", "last_seen", "n_seen", "size")
    return [dict(zip(keys, r)) for r in con.execute(sql, args + [limit, offset])]


def rows_for(con, hashes):
    """Rows like search() for these messages, in this order."""
    keys = ("hash", "date", "sender", "sender_name", "recipients", "subject", "n_attachments", "thread",
            "deleted", "date_flags", "list_id", "snippet", "last_seen", "n_seen", "size")
    found = {}
    for i in range(0, len(hashes), 500):
        part = hashes[i:i + 500]
        for r in con.execute(
                "SELECT m.hash, m.date, m.sender, m.sender_name, m.recipients, m.subject, m.n_attachments, "
                "m.thread, m.all_deleted, m.date_flags, m.list_id, NULL, v.last_seen, v.n_seen, m.size FROM messages m "
                + SEEN + " WHERE m.hash IN (%s)" % ",".join("?" * len(part)), part):
            found[r[0]] = dict(zip(keys, r))
    return [found[h] for h in hashes if h in found]


def count(con, q, relax=False):
    frm, where, args, _ = _build(q, relax)
    return con.execute("SELECT count(*) FROM %s WHERE %s" % (frm, where), args).fetchone()[0]


def find(con, q, limit=50, offset=0, order=None):
    """What the interfaces show: {rows, total, relaxed}. When no message has all the words, the messages with
    some of them are shown instead, and relaxed says so."""
    relaxed = False
    total = count(con, q)
    if total == 0 and len(parse_query(q)[0]) > 1:
        relaxed = True
        total = count(con, q, relax=True)
    return {"rows": search(con, q, limit, offset, order, relax=relaxed), "total": total, "relaxed": relaxed}


FILTER_KEYS = {"from", "to", "cc", "with", "list", "has", "after", "before", "year", "in", "is", "thread", "topic",
               "subject", "file", "filename", "label", "folder", "size", "larger", "smaller", "attachment"}


def split_filters(q):
    """(free text, filters) of a query: for search by meaning, the words are the meaning and the filters
    (from:, after:...) narrow the messages."""
    text, filters = [], []
    for m in TOKEN_RE.finditer(q or ""):
        key = (m.group(2) or "").lower()
        (filters if key in FILTER_KEYS else text).append(m.group(0))
    return " ".join(text).replace('"', ""), " ".join(filters)


def has_words(q):
    return bool(parse_query(q)[0])
