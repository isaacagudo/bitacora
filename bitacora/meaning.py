"""Search by meaning, topics, and questions answered from the archive with citations (ADR 0006).

The model is a librarian, not a memory: it is never trained on the mail. Each visible message gets one vector
(subject, people, date, the start of its text and its attachment names) from the embedding model; a question
is answered by finding the messages closest to it (by meaning and by words), giving the chat model their
excerpts, and asking it to answer only from them, citing each one. Topics are groups of messages whose
vectors are close (k-means), named by their most distinctive words, or by the chat model if asked.

numpy makes the vector maths fast (`pip install bitacora[model]`); without it, a plain Python version works for
small archives.
"""

import array
import math
import random
import re
import time
from collections import Counter

from . import model, search, view

SCHEMA = """
CREATE TABLE IF NOT EXISTS vectors (
    hash  TEXT PRIMARY KEY,     -- messages.hash
    model TEXT NOT NULL,        -- embedding model that made it
    dim   INTEGER NOT NULL,
    vec   BLOB NOT NULL         -- float32, normalised to length 1
);
CREATE TABLE IF NOT EXISTS topics (
    id     INTEGER PRIMARY KEY,
    label  TEXT,
    words  TEXT,                -- most distinctive words, comma separated
    n      INTEGER,
    first  TEXT,
    last   TEXT
);
CREATE TABLE IF NOT EXISTS topic_members (
    hash  TEXT PRIMARY KEY,
    topic INTEGER NOT NULL,
    score REAL                  -- closeness to the topic's centre (1 = the centre)
);
CREATE INDEX IF NOT EXISTS idx_topic_members_topic ON topic_members(topic);
"""

QWEN_QUERY = "Instruct: Given a question or a description, retrieve the e-mails that answer or match it\nQuery: "


def query_text(model_name, text):
    """Some embedding models want queries marked (Qwen3-Embedding: an instruction; nomic: a prefix)."""
    name = model_name.lower()
    if "qwen" in name:
        return QWEN_QUERY + text
    if "nomic" in name:
        return "search_query: " + text
    return text


def document_text(model_name, text):
    return "search_document: " + text if "nomic" in model_name.lower() else text
STOPWORDS = set("""
a al algo algun alguna algunas alguno algunos ante antes aqui asi aun bien cada como con contra cual cuando de del
desde donde dos el ella ellas ello ellos en entre era eran es esa esas ese eso esos esta estaba estan estar este esto
estos fue fueron ha hace hacer han has hasta hay la las le les lo los mas me mi mis mucho muy nada ni no nos nosotros
nuestra nuestro o os otra otro para pero poco por porque que quien re fw fwd rv reenviado se ser si sin sobre su sus
tambien te tengo ti tiene tu tus un una uno unos usted vosotros y ya yo
about after all also an and any are as at be been but by can could did do for from had has have he her his how i if
in into is it its just me more my no not of on or our out so than that the their them then there these they this to
up was we were what when which who will with would you your re fwd
""".split())
WORD_RE = re.compile(r"[^\W\d_]{3,}", re.UNICODE)


def setup(con):
    con.executescript(SCHEMA)


try:                                    # optional: fast vector maths
    import numpy as np
except ImportError:                     # pragma: no cover - exercised where numpy is missing
    np = None


# ---------------------------------------------------------------- vectors
def _pack(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return array.array("f", [x / n for x in v]).tobytes()


def _unpack(b):
    a = array.array("f")
    a.frombytes(b)
    return a


def doc_text(archive, h, row=None, max_chars=1500):
    """What a message's vector is made from."""
    con = archive.con
    subject, sender, name, rcpt, date = row or con.execute(
        "SELECT subject, sender, sender_name, recipients, date FROM messages WHERE hash=?", (h,)).fetchone()
    body = ""
    sk = con.execute("SELECT skeleton FROM copies WHERE hash=? ORDER BY deleted, coalesce(damage,'')<>'' LIMIT 1",
                     (h,)).fetchone()
    if sk:
        try:
            body = view.body_text(view.parse_raw(archive.rebuild_copy(sk[0], missing=lambda b: b"")))
        except Exception:
            body = ""
    body = re.sub(r"(?m)^>.*$", "", body)               # quoted replies say little about this message
    body = re.sub(r"\s+", " ", body).strip()[:max_chars]
    files = ", ".join(f for (f,) in con.execute("SELECT filename FROM attachments WHERE message=?", (h,)) if f)
    return "Subject: %s\nFrom: %s %s\nTo: %s\nDate: %s\n%s%s" % (
        subject or "", name or "", sender or "", rcpt or "", (date or "")[:10], body,
        "\nAttachments: " + files if files else "")


def embed_all(archive, batch=16, limit=None, quiet=True):
    """Give a vector to every visible message that has none from the configured model. Resumable."""
    con = archive.con
    setup(con)
    m = model.client(con)
    name = m.cfg["embed"]
    con.execute("DELETE FROM vectors WHERE hash NOT IN (SELECT hash FROM messages WHERE hidden=0 AND "
                "embedded_in IS NULL)")
    todo = con.execute("SELECT hash, subject, sender, sender_name, recipients, date FROM messages WHERE hidden=0 "
                       "AND embedded_in IS NULL AND hash NOT IN (SELECT hash FROM vectors WHERE model=?) "
                       "ORDER BY date DESC", (name,)).fetchall()
    if limit:
        todo = todo[:limit]
    t0 = time.time()
    done = 0
    for i in range(0, len(todo), batch):
        part = todo[i:i + batch]
        vecs = m.embed([document_text(name, doc_text(archive, r[0], r[1:])) for r in part])
        for r, v in zip(part, vecs):
            con.execute("INSERT OR REPLACE INTO vectors(hash, model, dim, vec) VALUES(?,?,?,?)",
                        (r[0], name, len(v), _pack(v)))
        con.commit()
        done += len(part)
        if not quiet:
            rate = done / max(0.001, time.time() - t0)
            print("\r  vectors: %d/%d (%.1f messages/s)" % (done, len(todo), rate), end="", flush=True)
    if not quiet:
        print("\rVectors: %d messages added with %s in %.0f s." % (done, name, time.time() - t0) + " " * 20)
    return done


class Index:
    """All vectors of one model in memory."""

    def __init__(self, con, model_name):
        rows = con.execute("SELECT hash, vec FROM vectors WHERE model=?", (model_name,)).fetchall()
        self.hashes = [h for h, _ in rows]
        if np is not None:
            self.mat = np.vstack([np.frombuffer(v, dtype=np.float32) for _, v in rows]) if rows else None
        else:
            self.vecs = [_unpack(v) for _, v in rows]

    def __len__(self):
        return len(self.hashes)

    def nearest(self, q, k=50, within=None):
        """[(hash, similarity)] of the k vectors closest to q (normalised), optionally only among `within`."""
        if not self.hashes:
            return []
        if np is not None:
            qv = np.asarray(q, dtype=np.float32)
            qv = qv / (np.linalg.norm(qv) or 1.0)
            sims = self.mat @ qv
            order = np.argsort(-sims)
            out = []
            for j in order:
                h = self.hashes[j]
                if within is None or h in within:
                    out.append((h, float(sims[j])))
                    if len(out) >= k:
                        break
            return out
        n = math.sqrt(sum(x * x for x in q)) or 1.0
        qv = [x / n for x in q]
        sims = [(h, sum(a * b for a, b in zip(v, qv))) for h, v in zip(self.hashes, self.vecs)
                if within is None or h in within]
        sims.sort(key=lambda x: -x[1])
        return sims[:k]


def nearest(archive, text, k=50, filters=""):
    """Messages closest in meaning to text: [(hash, similarity)]. filters: a search query (dates, people...)."""
    con = archive.con
    setup(con)
    m = model.client(con)
    idx = Index(con, m.cfg["embed"])
    if not len(idx):
        raise model.ModelError("no vectors yet: run `bitacora embed` first")
    within = None
    if filters.strip():
        within = {r["hash"] for r in search.search(con, filters, limit=1_000_000)}
    return idx.nearest(m.embed([query_text(m.cfg["embed"], text)])[0], k, within)


def find_by_meaning(archive, text, filters="", limit=50):
    """Rows like search.search, closest in meaning first."""
    hits = nearest(archive, text, limit, filters)
    rows = search.rows_for(archive.con, [h for h, _ in hits])
    for r, (_, sim) in zip(rows, hits):
        r["similarity"] = round(sim, 3)
    return rows


# ---------------------------------------------------------------- questions
SYSTEM = """You are the librarian of a personal archive of old e-mail. Answer the owner's question using only \
the numbered messages below. Cite every statement with the number of the message it comes from, in square \
brackets, like [2] or [1][3]. When dates matter, give them. If the messages do not answer the question, say so \
plainly and suggest what to search for. Never invent messages, people, dates or contents. Answer in the language \
of the question."""


def gather(archive, question, k=12, filters=""):
    """The messages to answer a question from: closest by meaning and best by words, fused by rank, plus the
    owner's recently opened ones among equals. [(hash, why)]"""
    con = archive.con
    scores = {}
    why = {}
    try:
        for rank, (h, _) in enumerate(nearest(archive, question, 40, filters)):
            scores[h] = scores.get(h, 0) + 1.0 / (60 + rank)
            why[h] = "meaning"
    except model.ModelError:
        pass
    words = " ".join(w for w in WORD_RE.findall(question.lower()) if w not in STOPWORDS)
    if words:
        q = (words + " " + filters).strip()
        for rank, r in enumerate(search.search(con, q, limit=40, relax=True)):
            scores[r["hash"]] = scores.get(r["hash"], 0) + 1.0 / (60 + rank)
            why[r["hash"]] = "words" if r["hash"] not in why else "meaning+words"
    best = sorted(scores, key=lambda h: -scores[h])[:k]
    return [(h, why[h]) for h in best]


def ask(archive, question, k=12, filters="", excerpt=1200):
    """{answer, sources: [{n, hash, date, sender, subject, why}]} for a question."""
    con = archive.con
    found = gather(archive, question, k, filters)
    if not found:
        return {"answer": "No message seems related to the question. Try other words or a search.", "sources": []}
    blocks, sources = [], []
    for n, (h, why) in enumerate(found, 1):
        subject, sender, name, rcpt, date = con.execute(
            "SELECT subject, sender, sender_name, recipients, date FROM messages WHERE hash=?", (h,)).fetchone()
        text = doc_text(archive, h, (subject, sender, name, rcpt, date), excerpt)
        blocks.append("[%d]\n%s" % (n, text))
        sources.append({"n": n, "hash": h, "date": date, "sender": sender, "sender_name": name,
                        "subject": subject, "why": why})
    prompt = "Messages:\n\n%s\n\nQuestion: %s" % ("\n\n".join(blocks), question)
    answer = model.client(con).chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}])
    cited = {int(x) for x in re.findall(r"\[(\d+)\]", answer)}
    for s in sources:
        s["cited"] = s["n"] in cited
    _remember(con, question, answer, sources)
    return {"answer": answer, "sources": sources}


def _remember(con, question, answer, sources):
    con.execute("CREATE TABLE IF NOT EXISTS st.questions (at REAL, question TEXT, answer TEXT, sources TEXT)")
    con.execute("INSERT INTO st.questions VALUES(?,?,?,?)",
                (time.time(), question, answer, ",".join(s["hash"] for s in sources if s.get("cited"))))
    con.commit()


def past_questions(con, limit=50):
    con.execute("CREATE TABLE IF NOT EXISTS st.questions (at REAL, question TEXT, answer TEXT, sources TEXT)")
    return [dict(zip(("at", "question", "answer", "sources"), r)) for r in con.execute(
        "SELECT at, question, answer, sources FROM st.questions ORDER BY at DESC LIMIT ?", (limit,))]


# ---------------------------------------------------------------- topics
def _kmeans(vectors, k, iters=25, seed=7):
    """Cluster index of each vector (spherical k-means, k-means++ start)."""
    rnd = random.Random(seed)
    n = len(vectors)
    if np is not None:
        X = np.asarray(vectors, dtype=np.float32)
        centres = [X[rnd.randrange(n)]]
        d = np.full(n, 2.0, dtype=np.float32)
        for _ in range(1, k):
            d = np.minimum(d, 1.0 - X @ centres[-1])
            p = np.clip(d, 0, None) ** 2
            s = float(p.sum())
            centres.append(X[rnd.randrange(n)] if s <= 0 else X[int(np.searchsorted(np.cumsum(p) / s,
                                                                                     rnd.random()))])
        C = np.vstack(centres)
        assign = np.zeros(n, dtype=int)
        for _ in range(iters):
            new = np.argmax(X @ C.T, axis=1)
            if _ and (new == assign).all():
                break
            assign = new
            for j in range(k):
                members = X[assign == j]
                if len(members):
                    c = members.mean(axis=0)
                    C[j] = c / (np.linalg.norm(c) or 1.0)
        sims = (X * C[assign]).sum(axis=1)
        return assign.tolist(), sims.tolist()
    dot = lambda a, b: sum(x * y for x, y in zip(a, b))  # noqa: E731
    C = [list(vectors[i]) for i in rnd.sample(range(n), k)]
    assign = [0] * n
    for _ in range(iters):
        new = [max(range(k), key=lambda j: dot(v, C[j])) for v in vectors]
        if new == assign and _:
            break
        assign = new
        for j in range(k):
            members = [vectors[i] for i in range(n) if assign[i] == j]
            if members:
                c = [sum(col) / len(members) for col in zip(*members)]
                norm = math.sqrt(sum(x * x for x in c)) or 1.0
                C[j] = [x / norm for x in c]
    return assign, [dot(vectors[i], C[assign[i]]) for i in range(n)]


def _words(text):
    return [w for w in WORD_RE.findall(text.lower()) if w not in STOPWORDS]


def build_topics(archive, k=None, name_with_model=False, quiet=True):
    """Group the messages with vectors into k topics (default about sqrt(n/2), 2 to 60). Returns the number."""
    con = archive.con
    setup(con)
    name = model.config(con)["embed"]
    rows = con.execute("SELECT v.hash, v.vec, m.subject, m.date FROM vectors v JOIN messages m ON m.hash=v.hash "
                       "WHERE v.model=? AND m.hidden=0", (name,)).fetchall()
    if len(rows) < 4:
        raise model.ModelError("too few messages with vectors for topics (run `bitacora embed`)")
    k = k or max(2, min(60, int(round(math.sqrt(len(rows) / 2)))))
    k = min(k, len(rows))
    vectors = [_unpack(v) for _, v, _, _ in rows]
    assign, sims = _kmeans(vectors, k)
    df = Counter()
    docs = []
    for h, _, subject, _ in rows:
        ws = set(_words(subject or ""))
        docs.append(ws)
        df.update(ws)
    con.execute("DELETE FROM topic_members")
    con.execute("DELETE FROM topics")
    groups = {}
    for i, j in enumerate(assign):
        groups.setdefault(j, []).append(i)
    tid = 0
    for j, idx in sorted(groups.items(), key=lambda x: -len(x[1])):
        tid += 1
        tf = Counter()
        for i in idx:
            tf.update(docs[i])
        n = len(rows)
        top = sorted(tf, key=lambda w: -(tf[w] * math.log(1 + n / df[w])))[:5]
        dates = [rows[i][3] for i in idx if rows[i][3]]
        label = ", ".join(top[:3]) or "topic %d" % tid
        if name_with_model:
            subjects = [rows[i][2] or "" for i in sorted(idx, key=lambda i: -sims[i])[:15]]
            try:
                label = model.client(con).chat([{"role": "user", "content":
                                                  "Give a short name (2 to 5 words, in the language of the "
                                                  "subjects, no quotes) for the topic of these e-mail subjects:\n"
                                                  + "\n".join(subjects)}], temperature=0.0).splitlines()[0][:80]
            except model.ModelError:
                pass
        con.execute("INSERT INTO topics(id, label, words, n, first, last) VALUES(?,?,?,?,?,?)",
                    (tid, label, ",".join(top), len(idx), min(dates) if dates else None,
                     max(dates) if dates else None))
        con.executemany("INSERT INTO topic_members(hash, topic, score) VALUES(?,?,?)",
                        [(rows[i][0], tid, round(sims[i], 4)) for i in idx])
    con.commit()
    if not quiet:
        print("Topics: %d groups from %d messages." % (tid, len(rows)))
    return tid


def topics(con, limit=200):
    setup(con)
    return [dict(zip(("id", "label", "words", "n", "first", "last"), r)) for r in con.execute(
        "SELECT id, label, words, n, first, last FROM topics ORDER BY n DESC LIMIT ?", (limit,))]
