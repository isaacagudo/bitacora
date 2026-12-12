"""Labels as in Gmail (ADR 0007): a message can have any number of them, and a label can sit inside another
("Trabajo/Proyecto X"). Two kinds, shown together:

- folder labels, automatic: the mail folder each copy was found in, with its parent folders
  ("Inbox/Trabajo" for Thunderbird's Inbox.sbd/Trabajo); they record where the mail was and cannot be changed;
- own labels, the owner's: added and removed freely, kept in <archive>/state.db with what was opened (ADR 0005),
  so the archive itself is never changed by organising it.

`label:Trabajo` finds messages with that label or any label inside it, of either kind.
"""

import re
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS st.labels (hash TEXT NOT NULL, label TEXT NOT NULL, at REAL, PRIMARY KEY (hash, label));
CREATE INDEX IF NOT EXISTS st.idx_labels_label ON labels(label);
"""


def setup(con):
    con.executescript(SCHEMA)


def clean(label):
    """'  Trabajo // Proyecto ' -> 'Trabajo/Proyecto'."""
    parts = [re.sub(r"\s+", " ", p).strip() for p in (label or "").split("/")]
    label = "/".join(p for p in parts if p)
    if not label:
        raise ValueError("empty label")
    if len(label) > 200:
        raise ValueError("label too long")
    return label


def _existing_case(con, label):
    """Reuse the spelling of labels that already exist, parents included ('viajes/playa' -> 'Viajes/playa' when
    'Viajes' exists)."""
    known = {}
    for (lab,) in con.execute("SELECT DISTINCT label FROM st.labels"):
        parts = lab.split("/")
        for i in range(1, len(parts) + 1):
            known.setdefault("/".join(parts[:i]).lower(), parts[i - 1])
    parts = label.split("/")
    return "/".join(known.get("/".join(parts[:i + 1]).lower(), parts[i]) for i in range(len(parts)))


def spelled(con, label):
    """How a label is written in the archive."""
    return _existing_case(con, clean(label))


def add(con, label, hashes):
    label = _existing_case(con, clean(label))
    now = time.time()
    n = 0
    for h in hashes:
        n += con.execute("INSERT OR IGNORE INTO st.labels(hash, label, at) VALUES(?,?,?)", (h, label, now)).rowcount
    con.commit()
    return n


def remove(con, label, hashes):
    label = clean(label)
    n = 0
    for h in hashes:
        n += con.execute("DELETE FROM st.labels WHERE hash=? AND lower(label)=lower(?)", (h, label)).rowcount
    con.commit()
    return n


def rename(con, old, new):
    """Rename an own label and the labels inside it."""
    old, new = clean(old), clean(new)
    n = 0
    for h, lab in con.execute("SELECT hash, label FROM st.labels WHERE lower(label)=lower(?) OR lower(label) LIKE "
                              "lower(?) ESCAPE '\\'", (old, _like_prefix(old))).fetchall():
        to = new + lab[len(old):]
        con.execute("DELETE FROM st.labels WHERE hash=? AND label=?", (h, lab))
        con.execute("INSERT OR IGNORE INTO st.labels(hash, label, at) VALUES(?,?,?)", (h, to, time.time()))
        n += 1
    con.commit()
    return n


def _like_prefix(label):
    return label.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"


def condition(label):
    """SQL condition (on messages m) and arguments for label:<label>, folder labels included."""
    label = clean(label)
    like = _like_prefix(label)
    return ("(m.hash IN (SELECT hash FROM st.labels WHERE lower(label)=lower(?) OR lower(label) LIKE lower(?) "
            "ESCAPE '\\') OR m.hash IN (SELECT x.canon FROM copies c JOIN messages x ON x.hash=c.hash "
            "JOIN sources s ON s.id=c.source WHERE lower(s.folder)=lower(?) OR lower(s.folder) LIKE lower(?) "
            "ESCAPE '\\'))", [label, like, label, like])


def of_message(con, h):
    """{'own': [...], 'folders': [...]} labels of one message."""
    own = [r[0] for r in con.execute("SELECT label FROM st.labels WHERE hash=? ORDER BY label", (h,))]
    folders = [r[0] for r in con.execute("SELECT DISTINCT s.folder FROM copies c JOIN messages x ON x.hash=c.hash "
                                         "JOIN sources s ON s.id=c.source WHERE x.canon=? ORDER BY s.folder", (h,))
               if r[0]]
    seen = {}
    for f in folders:                # INBOX (Apple Mail) and Inbox (Thunderbird) are one label, as in all_labels
        seen.setdefault(f.lower(), f)
    return {"own": own, "folders": list(seen.values())}


def all_labels(con):
    """Every label with its messages and their total size, parents included, as a sorted list of dicts
    {label, kind ('own' | 'folder'), n, size, attachments (bytes)}."""
    out = {}
    visible = "m.hidden=0 AND m.embedded_in IS NULL"
    pairs = con.execute("SELECT DISTINCT l.label, m.hash, m.size, coalesce(a.att, 0) FROM st.labels l "
                        "JOIN messages m ON m.hash=l.hash LEFT JOIN (SELECT message, sum(size) AS att FROM attachments "
                        "GROUP BY message) a ON a.message=m.hash WHERE " + visible).fetchall()
    folder_pairs = con.execute("SELECT DISTINCT s.folder, m.hash, m.size, coalesce(a.att, 0) FROM copies c "
                               "JOIN sources s ON s.id=c.source JOIN messages x ON x.hash=c.hash "
                               "JOIN messages m ON m.hash=x.canon LEFT JOIN "
                               "(SELECT message, sum(size) AS att FROM attachments GROUP BY message) a "
                               "ON a.message=m.hash WHERE s.folder IS NOT NULL AND " + visible).fetchall()
    for kind, rows in (("own", pairs), ("folder", folder_pairs)):
        seen = {}
        for label, h, size, att in rows:
            parts = label.split("/")
            for i in range(1, len(parts) + 1):        # a message counts once in each parent label
                key = (kind, "/".join(parts[:i]).lower())
                if h in seen.setdefault(key, set()):
                    continue
                seen[key].add(h)
                e = out.setdefault(key, {"label": "/".join(parts[:i]), "kind": kind, "n": 0, "size": 0,
                                         "attachments": 0})
                e["n"] += 1
                e["size"] += size or 0
                e["attachments"] += att or 0
    return sorted(out.values(), key=lambda e: (e["kind"] != "own", e["label"].lower()))
