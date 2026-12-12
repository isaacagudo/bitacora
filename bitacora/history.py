"""What the owner opened, and when (ADR 0005): kept in <archive>/state.db, apart from the archive itself, so the
web interface can record it while it reads the archive read-only. Search ranks recently opened messages
higher, and order "seen" lists them first."""

import os
import time

STATE_NAME = "state.db"


def attach(con, archive_path):
    path = os.path.join(archive_path, STATE_NAME)
    con.execute("ATTACH DATABASE ? AS st", (path,))
    con.execute("CREATE TABLE IF NOT EXISTS st.views (hash TEXT NOT NULL, at REAL NOT NULL, via TEXT)")
    con.execute("CREATE INDEX IF NOT EXISTS st.idx_views_hash ON views(hash)")
    from . import labels
    labels.setup(con)
    con.commit()


def record(con, h, via):
    """Note that a message was opened; repeated opens within a minute count once."""
    last = con.execute("SELECT max(at) FROM st.views WHERE hash=?", (h,)).fetchone()[0]
    now = time.time()
    if last is None or now - last > 60:
        con.execute("INSERT INTO st.views(hash, at, via) VALUES(?,?,?)", (h, now, via))
        con.commit()


def clear(con, before=None):
    """Forget what was opened (all, or before an epoch time)."""
    if before is None:
        n = con.execute("DELETE FROM st.views").rowcount
    else:
        n = con.execute("DELETE FROM st.views WHERE at < ?", (before,)).rowcount
    con.commit()
    return n
