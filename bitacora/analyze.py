"""The analysis pass, on the database only (ADR 0003): dates checked against the files that hold each
message, damaged copies merged into the best copy, reused Message-IDs marked, threads rebuilt with
every link checked, and per-source counts. Run after every import; cheap, and it never touches blobs.
"""

import calendar
import time
from collections import defaultdict


def _epoch(s):
    if not s:
        return None
    try:
        return float(calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M:%S")))
    except ValueError:
        return None


def _compatible(a, b):
    """Two messages with the same text: one a damaged copy of the other? (ADR 0003)"""
    same = 0
    for k in ("sender", "subject", "date_header", "message_id", "recipients"):
        x, y = a[k] or "", b[k] or ""
        if x and y:
            if x != y:
                return False
            same += 1
    return a["body_len"] >= 200 or a["n_attachments"] > 0 or same >= 2


def analyze(con, cfg=None):
    cfg = cfg or {}
    tol = float(cfg.get("date_tolerance_h", 48)) * 3600
    max_gap = float(cfg.get("thread_max_days", 365)) * 86400
    # 1. Messages no source holds (an import that was interrupted).
    while True:
        n = con.execute("DELETE FROM messages WHERE (embedded_in IS NULL AND hash NOT IN "
                        "(SELECT hash FROM copies)) OR (embedded_in IS NOT NULL AND embedded_in NOT IN "
                        "(SELECT hash FROM messages))").rowcount
        if not n:
            break
    con.execute("DELETE FROM attachments WHERE message NOT IN (SELECT hash FROM messages)")
    con.execute("DELETE FROM attachment_members WHERE archive NOT IN (SELECT hash FROM attachments)")
    con.execute("UPDATE messages SET copies=(SELECT count(*) FROM copies c WHERE c.hash=messages.hash), "
                "all_deleted=coalesce((SELECT min(deleted) FROM copies c WHERE c.hash=messages.hash), 0)")

    # 2. Dates: messages with no date in their headers take the date stored with their copies;
    #    no message can be newer than the files that hold it.
    rows = con.execute(
        "SELECT m.hash, m.date, m.date_source, m.date_flags, min(c.envelope), max(b.mtime) "
        "FROM messages m JOIN copies c ON c.hash=m.hash JOIN sources b ON b.id=c.source "
        "GROUP BY m.hash").fetchall()
    for h, date, src, flags, env, src_mtime in rows:
        fl = [f for f in (flags or "").split(",") if f and f != "after_source"]
        if src in (None, "envelope"):
            date, src = (env, "envelope") if env else (None, None)
        e = _epoch(date)
        if e is not None and src_mtime and e > src_mtime + 86400:
            fl.append("after_source")
        con.execute("UPDATE messages SET date=?, date_source=?, date_flags=? WHERE hash=?",
                    (date, src, ",".join(fl), h))

    # 3. Damaged copies merged into the best copy with the same text and no contradicting header.
    con.execute("UPDATE messages SET canon=hash")
    cols = ("hash", "sender", "subject", "date_header", "message_id", "recipients", "body_len", "n_attachments",
            "fields", "copies", "clean")
    groups = defaultdict(list)
    for r in con.execute(
            "SELECT m.hash, m.sender, m.subject, m.date_header, m.message_id, m.recipients, m.body_len, "
            "m.n_attachments, m.fields, m.copies, (SELECT count(*) FROM copies c WHERE c.hash=m.hash AND "
            "coalesce(c.damage,'')='') FROM messages m WHERE m.embedded_in IS NULL AND m.body_hash IN "
            "(SELECT body_hash FROM messages WHERE embedded_in IS NULL GROUP BY body_hash HAVING count(*)>1)"
            ).fetchall():
        d = dict(zip(cols, r))
        d["body_hash"] = None
        groups[con.execute("SELECT body_hash FROM messages WHERE hash=?", (d["hash"],)).fetchone()[0]].append(d)
    merged = 0
    for msgs in groups.values():
        msgs.sort(key=lambda d: (d["clean"] > 0, d["fields"], d["copies"]), reverse=True)
        best = msgs[0]
        for d in msgs[1:]:
            if _compatible(best, d):
                con.execute("UPDATE messages SET canon=? WHERE hash=?", (best["hash"], d["hash"]))
                merged += 1

    con.execute("UPDATE messages SET hidden = (canon <> hash)")
    con.execute("UPDATE attachments SET stored = CASE WHEN hash IN (SELECT hash FROM blobs) THEN 'blob' "
                "ELSE 'inline' END")

    # 4. A Message-ID carried by two different messages is not trusted for threads.
    con.execute("UPDATE messages SET id_conflict=0")
    con.execute("UPDATE messages SET id_conflict=1 WHERE canon=hash AND message_id IN (SELECT message_id FROM "
                "messages WHERE canon=hash AND embedded_in IS NULL AND message_id<>'' GROUP BY message_id "
                "HAVING count(*)>1)")

    # 5. Threads from In-Reply-To / References, each link checked (ADR 0003). A Message-ID shared by
    #    different messages is followed only when exactly one of them fits the answer.
    msgs = {}
    by_mid = defaultdict(list)
    for h, mid, irt, refs, skey, sender, rcpt, date in con.execute(
            "SELECT hash, message_id, in_reply_to, refs, subject_key, sender, recipients, date "
            "FROM messages WHERE canon=hash AND embedded_in IS NULL"):
        people = set(filter(None, [sender] + (rcpt or "").split(",")))
        msgs[h] = (mid, irt, (refs or "").split(), skey or "", sender or "", people, _epoch(date))
        if mid:
            by_mid[mid].append(h)

    def objections(h, p):
        _, _, _, skey, sender, people, date = msgs[h]
        _, _, _, pskey, psender, ppeople, pdate = msgs[p]
        reasons = []
        if date is not None and pdate is not None:
            if date < pdate - tol:
                reasons.append("older than the message it answers")
            elif date - pdate > max_gap:
                reasons.append("more than %d days later" % (max_gap // 86400))
        subj_same = bool(skey) and skey == pskey
        subj_ok = not skey or not pskey or subj_same
        # The owner of the mailbox is among the people of almost every message, so sharing one person
        # proves nothing: the one who answers must have been in the first message, or the other way round.
        shared = sender in ppeople or psender in people
        people_ok = shared or not sender or not psender
        if not (subj_ok or people_ok):
            reasons.append("subject and people differ")
        return reasons, subj_same + shared

    parent, why, notes = {}, {}, defaultdict(list)
    for h, (mid, irt, refs, skey, sender, people, date) in msgs.items():
        cands = ([("in-reply-to", irt)] if irt else []) + [("references", r) for r in reversed(refs) if r != irt]
        for kind, ref in cands:
            found = [p for p in by_mid.get(ref, ()) if p != h]
            if not found:
                continue
            fits, refused = [], []
            for p in found:
                reasons, score = objections(h, p)
                (refused if reasons else fits).append((score, p, reasons))
            if not fits:
                notes[h].append("%s refused: %s" % (kind, ", ".join(refused[0][2])))
                continue
            fits.sort(reverse=True)
            if len(fits) > 1 and fits[0][0] == fits[1][0]:
                notes[h].append("%s refused: Message-ID shared by messages that all fit" % kind)
                continue
            parent[h], why[h] = fits[0][1], kind
            if len(found) > 1:
                notes[h].append("%s: Message-ID shared, took the one that fits" % kind)
            break
    thread = {}
    for h in msgs:
        seen = {h}
        root = h
        while root in parent and parent[root] not in seen:
            root = parent[root]
            seen.add(root)
        thread[h] = root
    con.execute("UPDATE messages SET parent=NULL, parent_why=NULL, thread=NULL, thread_note=NULL")
    con.executemany("UPDATE messages SET parent=?, parent_why=?, thread=?, thread_note=? WHERE hash=?",
                    [(parent.get(h), why.get(h), thread[h], "; ".join(notes.get(h, [])) or None, h) for h in msgs])
    con.execute("UPDATE messages SET thread=(SELECT t.thread FROM messages t WHERE t.hash=messages.canon) "
                "WHERE canon<>hash")

    # 6. Per source counts.
    per = defaultdict(lambda: {"copies": 0, "deleted": 0, "canon": set()})
    where = defaultdict(set)
    info = {h: (d, f) for h, d, f in con.execute("SELECT hash, date, date_flags FROM messages WHERE canon=hash")}
    for mb, canon, deleted in con.execute(
            "SELECT c.source, m.canon, c.deleted FROM copies c JOIN messages m ON m.hash=c.hash"):
        p = per[mb]
        p["copies"] += 1
        p["deleted"] += deleted or 0
        p["canon"].add(canon)
        where[canon].add(mb)
    for mb, in con.execute("SELECT id FROM sources").fetchall():
        p = per.get(mb)
        if p is None:
            con.execute("UPDATE sources SET n_copies=0, n_deleted=0, n_unique=0, n_elsewhere=0, n_doubtful=0, "
                        "date_min=NULL, date_max=NULL WHERE id=?", (mb,))
            continue
        dates = [info[c][0] for c in p["canon"] if c in info and info[c][0]]
        con.execute("UPDATE sources SET n_copies=?, n_deleted=?, n_unique=?, n_elsewhere=?, n_doubtful=?, "
                    "date_min=?, date_max=? WHERE id=?",
                    (p["copies"], p["deleted"], len(p["canon"]), sum(1 for c in p["canon"] if len(where[c]) > 1),
                     sum(1 for c in p["canon"] if c in info and info[c][1]), min(dates) if dates else None,
                     max(dates) if dates else None, mb))
    # 7. People and mailing lists (ADR 0004).
    from .search import refresh_people
    refresh_people(con)
    con.commit()
    return merged
