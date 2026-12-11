"""What the interfaces show of a message: headers, readable text and attachments, from its stored bytes.

HTML is never rendered: an HTML-only message is turned into plain text here, so no interface ever loads a
remote image, a tracking pixel or a script from an old message.
"""

import email
import email.policy
import html.parser
import re

from .message import decode_header, fix8bit

BLOCK_TAGS = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote", "pre", "hr"}
WS_LINE_RE = re.compile(r"[ \t\r\f\v]+")
BLANKS_RE = re.compile(r"\n{3,}")


class _Text(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head", "title"):
            self.skip += 1
        elif tag in BLOCK_TAGS:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head", "title"):
            self.skip = max(0, self.skip - 1)
        elif tag in BLOCK_TAGS:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(s):
    p = _Text()
    try:
        p.feed(s)
        p.close()
    except Exception:
        return re.sub(r"<[^>]*>", " ", s)
    lines = [WS_LINE_RE.sub(" ", ln).strip() for ln in "".join(p.out).split("\n")]
    return BLANKS_RE.sub("\n\n", "\n".join(lines)).strip()


def _decode(part):
    raw = part.get_payload(decode=True) or b""
    cs = part.get_content_charset() or "utf-8"
    for enc in (cs, "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("latin-1", "replace")


def _is_attachment(part):
    try:
        filename = part.get_filename()
    except Exception:
        filename = None
    return bool(filename) or part.get_content_disposition() == "attachment" or \
        part.get_content_maintype() != "text"


def body_text(msg, depth=0):
    """Readable text of a message: text/plain parts, or text/html ones turned into text when a message has
    no plain version. Forwarded messages are included, with their From, Date and Subject."""
    if msg.get_content_type() == "message/rfc822":
        inner = msg.get_payload()
        inner = inner[0] if isinstance(inner, list) and inner else None
        if inner is None or depth > 3:
            return ""
        head = "\n".join("%s: %s" % (k, decode_header(inner.get(k))) for k in ("From", "Date", "Subject")
                         if inner.get(k))
        return "---------- Forwarded message ----------\n%s\n\n%s" % (head, body_text(inner, depth + 1))
    if msg.is_multipart():
        parts = [p for p in (msg.get_payload() or []) if isinstance(p, email.message.Message)]
        if msg.get_content_subtype() == "alternative":
            plain = [p for p in parts if p.get_content_type() == "text/plain"]
            parts = plain[:1] or parts[-1:]
        return "\n\n".join(t for t in (body_text(p, depth) for p in parts) if t.strip())
    if _is_attachment(msg):
        return ""
    text = _decode(msg)
    if msg.get_content_subtype() == "html":
        text = html_to_text(text)
    return text.replace("\r\n", "\n").strip()


def header_people(msg):
    """'Name <address>' strings of From, To, Cc, Bcc and Reply-To, decoded."""
    vals = []
    for k in ("From", "To", "Cc", "Bcc", "Reply-To"):
        for v in msg.get_all(k) or []:
            vals.append(decode_header(v))
    return " ".join(vals)


def parse_raw(raw):
    return email.message_from_bytes(raw)


def message_view(archive, h):
    """Everything an interface shows of one message, or None."""
    con = archive.con
    row = con.execute("SELECT hash, canon, subject, sender, sender_name, recipients, list_id, date, date_source, "
                      "date_flags, thread, parent, thread_note, embedded_in, all_deleted, copies, id_conflict "
                      "FROM messages WHERE hash=?", (h,)).fetchone()
    if row is None:
        return None
    keys = ("hash", "canon", "subject", "sender", "sender_name", "recipients", "list_id", "date", "date_source",
            "date_flags", "thread", "parent", "thread_note", "embedded_in", "all_deleted", "copies", "id_conflict")
    v = dict(zip(keys, row))
    copies = con.execute(
        "SELECT c.skeleton, c.locator, c.deleted, c.flags, c.damage, s.path, s.inner_path, s.folder, s.format "
        "FROM copies c JOIN sources s ON s.id=c.source WHERE c.hash=? "
        "ORDER BY c.deleted, coalesce(c.damage,'')<>'', s.imported_at DESC", (h,)).fetchall()
    v["where"] = [{"path": p + ("!" + i if i else ""), "locator": loc, "folder": fo, "format": fm,
                   "deleted": bool(d), "flags": fl or "", "damage": dm or ""}
                  for _, loc, d, fl, dm, p, i, fo, fm in copies]
    raw, v["edited"] = archive.message_bytes(copies[0][0]) if copies else (None, False)
    if raw is None and v["embedded_in"]:
        v["text"] = "(forwarded inside another message: open that one)"
        v["headers"] = {}
    elif raw is not None:
        msg = parse_raw(raw)
        v["headers"] = {k: fix8bit(decode_header(msg.get(k))) for k in ("From", "To", "Cc", "Date", "Subject",
                                                                        "Reply-To", "List-Id")
                        if msg.get(k)}
        try:
            v["text"] = body_text(msg)
        except Exception as err:
            v["text"] = "(text could not be read: %s)" % type(err).__name__
    else:
        v["headers"], v["text"] = {}, ""
    v["attachments"] = [dict(zip(("part", "filename", "mime", "kind", "size", "hash", "stored", "truncated"), r))
                        for r in con.execute("SELECT part, filename, mime, kind, size, hash, stored, truncated "
                                             "FROM attachments WHERE message=? ORDER BY CAST(part AS INTEGER)",
                                             (h,))]
    from . import detach
    for a in v["attachments"]:
        a["removed"] = detach.info(con, a["hash"]) if a["hash"] else None
        a["members"] = [dict(zip(("inner_path", "size", "encrypted"), r)) for r in con.execute(
            "SELECT inner_path, size, encrypted FROM attachment_members WHERE archive=? ORDER BY inner_path "
            "LIMIT 200", (a["hash"],))]
    v["thread_size"] = con.execute("SELECT count(*) FROM messages WHERE thread=? AND hidden=0",
                                   (v["thread"],)).fetchone()[0] if v["thread"] else 1
    return v


def attachment_bytes(archive, h, part):
    """(filename, content) of one attachment of a stored message, or None."""
    row = archive.con.execute("SELECT filename, hash, mime FROM attachments WHERE message=? AND part=?",
                              (h, str(part))).fetchone()
    if row is None:
        return None
    filename, ah, mime = row
    if archive.con.execute("SELECT 1 FROM removals WHERE blob=?", (ah,)).fetchone():
        return (filename or "attachment-%s" % part), None      # removed (ADR 0008)
    data = archive.get_blob(ah)
    if data is None:          # kept inside the message: decode it from the stored copy
        sk = archive.con.execute("SELECT skeleton FROM copies WHERE hash=? LIMIT 1", (h,)).fetchone()
        if sk is None:
            return None
        from .message import _leaves
        msg = parse_raw(archive.message_bytes(sk[0])[0])
        for n, leaf in enumerate(_leaves(msg), 1):
            if str(n) == str(part):
                if leaf.get_content_type() == "message/rfc822":
                    inner = leaf.get_payload()
                    data = inner[0].as_bytes() if isinstance(inner, list) and inner else b""
                else:
                    data = leaf.get_payload(decode=True) or b""
                break
    return (filename or "attachment-%s" % part), data
