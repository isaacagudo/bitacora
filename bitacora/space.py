"""Where the space goes (ADR 0007): by label, sender, year and kind of attachment, and the largest attachments and
messages, to audit and organise. Sizes are of the messages as they were read; "attachments" counts each
attachment once per message, "distinct" once per content (what the archive stores)."""

import os

VISIBLE = "m.hidden=0 AND m.embedded_in IS NULL"


def human(n):
    n = float(n or 0)
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024


def report(archive, top=25):
    from . import detach, labels
    con = archive.con
    one = lambda sql, *a: con.execute(sql, a).fetchone()[0] or 0  # noqa: E731
    att = "(SELECT message, sum(size) AS att, count(*) AS n FROM attachments GROUP BY message)"
    r = {}
    r["totals"] = {
        "copies": one("SELECT count(*) FROM copies"),
        "copies_size": one("SELECT sum(size) FROM copies"),
        "messages": one("SELECT count(*) FROM messages m WHERE " + VISIBLE),
        "messages_size": one("SELECT sum(size) FROM messages m WHERE " + VISIBLE),
        "attachments": one("SELECT count(*) FROM attachments a JOIN messages m ON m.hash=a.message WHERE " + VISIBLE),
        "attachments_size": one("SELECT sum(a.size) FROM attachments a JOIN messages m ON m.hash=a.message WHERE "
                                + VISIBLE),
        "distinct_attachments": one("SELECT count(DISTINCT hash) FROM attachments"),
        "distinct_attachments_size": one("SELECT sum(size) FROM (SELECT DISTINCT hash, size FROM attachments)"),
        "stored": one("SELECT sum(stored) FROM blobs") + one("SELECT sum(length(data)) FROM skeletons"),
        "database_file": os.path.getsize(archive.db_path) if os.path.exists(archive.db_path) else 0,
    }
    r["totals"].update(detach.totals(con))
    r["totals"]["stored"] -= r["totals"]["in_trash_stored"]
    keep = " AND a.hash NOT IN (SELECT blob FROM removals)"
    r["labels"] = labels.all_labels(con)
    r["senders"] = [dict(zip(("address", "name", "n", "size", "attachments"), x)) for x in con.execute(
        "SELECT m.sender, max(m.sender_name), count(*), sum(m.size), coalesce(sum(a.att), 0) FROM messages m "
        "LEFT JOIN " + att + " a ON a.message=m.hash WHERE " + VISIBLE + " AND m.sender<>'' GROUP BY m.sender "
        "ORDER BY 4 DESC LIMIT ?", (top,))]
    r["years"] = [dict(zip(("year", "n", "size", "attachments"), x)) for x in con.execute(
        "SELECT coalesce(substr(m.date,1,4), 'undated'), count(*), sum(m.size), coalesce(sum(a.att), 0) "
        "FROM messages m LEFT JOIN " + att + " a ON a.message=m.hash WHERE " + VISIBLE + " GROUP BY 1 ORDER BY 1")]
    r["kinds"] = [dict(zip(("kind", "n", "size", "distinct", "distinct_size"), x)) for x in con.execute(
        "SELECT coalesce(a.kind, 'other'), count(*), sum(a.size), count(DISTINCT a.hash), "
        "(SELECT sum(size) FROM (SELECT DISTINCT hash, size FROM attachments b WHERE coalesce(b.kind,'other')="
        "coalesce(a.kind,'other'))) FROM attachments a JOIN messages m ON m.hash=a.message WHERE " + VISIBLE +
        " GROUP BY 1 ORDER BY 3 DESC")]
    r["largest_attachments"] = [dict(zip(("hash", "filename", "kind", "size", "messages", "message"), x))
                                for x in con.execute(
        "SELECT a.hash, max(a.filename), max(a.kind), max(a.size), count(DISTINCT a.message), min(a.message) "
        "FROM attachments a JOIN messages m ON m.hash=a.message WHERE " + VISIBLE + keep + " AND a.stored='blob' "
        "GROUP BY a.hash ORDER BY 4 DESC LIMIT ?", (top,))]
    r["largest_messages"] = [dict(zip(("hash", "date", "sender", "sender_name", "subject", "size", "n_attachments"),
                                      x)) for x in con.execute(
        "SELECT m.hash, m.date, m.sender, m.sender_name, m.subject, m.size, m.n_attachments FROM messages m WHERE "
        + VISIBLE + " ORDER BY m.size DESC LIMIT ?", (top,))]
    r["repeated_attachments"] = [dict(zip(("hash", "filename", "size", "messages", "saved"), x)) for x in con.execute(
        "SELECT a.hash, max(a.filename), max(a.size), count(DISTINCT a.message), max(a.size) * "
        "(count(DISTINCT a.message) - 1) FROM attachments a JOIN messages m ON m.hash=a.message WHERE " + VISIBLE +
        keep + " GROUP BY a.hash HAVING count(DISTINCT a.message) > 1 ORDER BY 5 DESC LIMIT ?", (top,))]
    r["trash"] = detach.trash(con)[:top]
    return r


def print_report(r):
    t = r["totals"]
    print("Messages: %d, %s as read (%d copies, %s); attachments %d, %s (%d distinct, %s)" % (
        t["messages"], human(t["messages_size"]), t["copies"], human(t["copies_size"]), t["attachments"],
        human(t["attachments_size"]), t["distinct_attachments"], human(t["distinct_attachments_size"])))
    print("Stored by bitácora: %s (database file %s)" % (human(t["stored"]), human(t["database_file"])))
    if t["removed"]:
        print("Removed attachments: %d, %s (in the trash: %d, %s; already deleted: %s)" % (
            t["removed"], human(t["removed_size"]), t["in_trash"], human(t["in_trash_stored"]),
            human(t["purged_stored"])))
    print("\nLabels (own, then folders where the copies were found):")
    for e in r["labels"]:
        depth = e["label"].count("/")
        print("  %-6s %-44.44s %7d messages %10s  attachments %10s" % (
            e["kind"], "  " * depth + e["label"].rsplit("/", 1)[-1], e["n"], human(e["size"]),
            human(e["attachments"])))
    print("\nSenders taking most space:")
    for e in r["senders"]:
        print("  %-40.40s %-24.24s %6d %10s  attachments %10s" % (e["address"], e["name"] or "", e["n"],
                                                                 human(e["size"]), human(e["attachments"])))
    print("\nBy year:")
    for e in r["years"]:
        print("  %-8s %7d messages %10s  attachments %10s" % (e["year"], e["n"], human(e["size"]),
                                                              human(e["attachments"])))
    print("\nAttachments by kind (all / distinct):")
    for e in r["kinds"]:
        print("  %-12s %7d %10s   %7d %10s" % (e["kind"], e["n"], human(e["size"]), e["distinct"],
                                              human(e["distinct_size"])))
    print("\nLargest attachments (bitacora remove --blob HASH to take one out, keeping the mail):")
    for e in r["largest_attachments"]:
        print("  %10s  %-50.50s %-8s in %d message(s)  %s" % (human(e["size"]), e["filename"] or "-", e["kind"] or "",
                                                             e["messages"], e["hash"][:12]))
    print("\nAttachments sent more than once (stored once here):")
    for e in r["repeated_attachments"]:
        print("  %10s x %-3d %-50.50s" % (human(e["size"]), e["messages"], e["filename"] or "-"))
    print("\nLargest messages:")
    for e in r["largest_messages"]:
        print("  %10s  %s  %-24.24s %s  %s" % (human(e["size"]), (e["date"] or "undated")[:10],
                                              e["sender_name"] or e["sender"] or "-", e["hash"][:10],
                                              e["subject"] or ""))
