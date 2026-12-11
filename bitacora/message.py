"""One email message: headers, dates, content hashes, damage and attachments (ADR 0003).

Everything is done in memory on the stored bytes. Attachments are decoded and hashed with
the same BLAKE2b-160 as archivero uses for files on disk; archives attached to a message (and archives inside
those, down to a set depth) are listed from memory, never written out.
"""

import calendar
import email
import email.header
import email.message
import email.utils
import gzip
import hashlib
import io
import re
import tarfile
import time
import zipfile

from .kinds import classify


def blake(data):
    return hashlib.blake2b(data, digest_size=20).hexdigest()


# Headers each mail program adds or rewrites when it stores a message. They differ between
# copies of the same message, so they are left out of the copy hash.
STORE_HEADERS = {
    "x-mozilla-status", "x-mozilla-status2", "x-mozilla-keys", "status", "x-status", "x-uid",
    "x-keywords", "content-length", "lines", "x-account-key", "x-uidl", "x-imap", "x-imapbase",
    "x-evolution", "x-evolution-source", "x-gmail-labels", "x-gm-thrid", "x-original-to-folder",
    "x-apple-mail-remote-attachments", "x-universally-unique-identifier", "x-mozilla-draft-info",
}
STORE_PREFIXES = ("x-mozilla-status", "x-evolution", "x-apple-", "x-mailscanner-")
# Thunderbird X-Mozilla-Status: 0x0008 = expunged (deleted, waiting for compaction).
# X-Mozilla-Status2: 0x00200000 = marked deleted on the IMAP server.
MOZ_EXPUNGED = 0x0008
MOZ_IMAP_DELETED = 0x00200000

SUBJECT_PREFIX_RE = re.compile(
    r"^\s*(?:(?:re|fw|fwd|aw|wg|rv|sv|vs|tr|enc|ref|antw|odp|vl|r)\s*(?:\[\d+\]|\(\d+\))?\s*:\s*"
    r"|\[[^\]]{1,40}\]\s*)", re.I)
QUOTED_FROM_RE = re.compile(rb"^>(>*From )", re.M)
WS_RE = re.compile(r"\s+")

MAGIC = [(b"PK\x03\x04", "zip"), (b"PK\x05\x06", "zip"), (b"Rar!\x1a\x07", "rar"),
         (b"7z\xbc\xaf\x27\x1c", "7z"), (b"\x1f\x8b", "gzip"), (b"BZh", "bzip2"), (b"\xfd7zXZ\x00", "xz"),
         (b"%PDF", "pdf"), (b"\xff\xd8\xff", "jpeg"), (b"\x89PNG", "png"), (b"GIF8", "gif"),
         (b"\xd0\xcf\x11\xe0", "ole"), (b"MZ", "exe"), (b"{\\rtf", "rtf"), (b"II*\x00", "tiff"),
         (b"MM\x00*", "tiff"), (b"RIFF", "riff"), (b"ID3", "mp3"), (b"\x00\x00\x00", "iso-bmff?")]
ARCHIVE_KINDS = {"zip", "rar", "7z", "gzip", "tar"}

MIN_YEAR = 1985     # older dates are impossible for email in a personal backup


# ---------------------------------------------------------------- text helpers
def fix8bit(s):
    """Header text that arrived as raw 8-bit bytes (common in old mail): UTF-8, else Windows-1252."""
    if not isinstance(s, str):
        s = str(s)
    try:
        raw = s.encode("ascii", "surrogateescape")
    except UnicodeEncodeError:
        return s
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def decode_header(v):
    if v is None:
        return ""
    if isinstance(v, email.header.Header):
        v = str(v)
    v = fix8bit(v)
    try:
        parts = []
        for chunk, cs in email.header.decode_header(v):
            if isinstance(chunk, bytes):
                for enc in (cs, "utf-8", "cp1252", "latin-1"):
                    if not enc:
                        continue
                    try:
                        chunk = chunk.decode(enc)
                        break
                    except (LookupError, UnicodeDecodeError):
                        continue
                else:
                    chunk = chunk.decode("latin-1")
            parts.append(chunk)
        out = "".join(parts)
    except Exception:
        out = v
    return WS_RE.sub(" ", out).strip()


def subject_key(s):
    """Subject without reply/forward prefixes and list tags, for threading."""
    s = s or ""
    while True:
        t = SUBJECT_PREFIX_RE.sub("", s, count=1)
        if t == s:
            break
        s = t
    return WS_RE.sub(" ", s).strip().lower()


def msgid_list(v):
    return re.findall(r"<([^<>\s]+)>", decode_header(v)) if v else []


def addresses(*values):
    out = []
    for name, addr in email.utils.getaddresses([decode_header(v) for v in values if v]):
        addr = addr.strip().strip("<>").lower()
        if "@" in addr:
            out.append((name.strip(), addr))
    return out


# ---------------------------------------------------------------- dates
def parse_date(value):
    """(epoch, offset_minutes or None, flags) from an RFC 2822 date, tolerating old clients."""
    flags = []
    if not value:
        return None, None, ["missing"]
    v = decode_header(value)
    t = email.utils.parsedate_tz(v)
    if not t:
        return None, None, ["unreadable"]
    y = t[0]
    if 100 <= y < 1000:          # Y2K bug of some clients: 100 means 2000
        y += 1900
        flags.append("y2k_year")
    try:
        epoch = calendar.timegm((y,) + tuple(t[1:6]) + (0, 0, 0))
    except (ValueError, OverflowError):
        return None, None, ["unreadable"]
    off = t[9]
    if off is None or re.search(r"(^|\s)-0000\b", v):
        flags.append("no_timezone")         # read as UTC: up to 14 h off
        off = None
    else:
        epoch -= off
    if y < MIN_YEAR:
        return None, None, flags + ["impossible_year"]
    if epoch > time.time() + 86400:
        return None, None, flags + ["future"]
    return float(epoch), (off // 60 if off is not None else None), flags


def received_dates(values):
    """Epochs of the Received headers, top (last hop) first."""
    out = []
    for v in values or []:
        v = str(v)
        if ";" not in v:
            continue
        e, _, fl = parse_date(v.rsplit(";", 1)[1])
        if e is not None:
            out.append(e)
    return out


def ts(epoch):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(epoch)) if epoch is not None else None


# ---------------------------------------------------------------- hashing
def normalized_bytes(data):
    """The stored message without what each mail program adds when it saves it."""
    data = data.replace(b"\r\n", b"\n")
    i = data.find(b"\n\n")
    head, body = (data, b"") if i < 0 else (data[:i], data[i + 2:])
    keep = []
    skipping = False
    for line in head.split(b"\n"):
        if line[:1] in (b" ", b"\t") and keep is not None:
            if not skipping:
                keep.append(line)
            continue
        name = line.split(b":", 1)[0].strip().lower().decode("latin-1")
        skipping = name in STORE_HEADERS or name.startswith(STORE_PREFIXES)
        if not skipping:
            keep.append(line)
    body = QUOTED_FROM_RE.sub(rb"\1", body).rstrip()
    return b"\n".join(keep).strip() + b"\n\n" + body


def sniff(data):
    if len(data) > 262 and data[257:262] == b"ustar":
        return "tar"
    for magic, kind in MAGIC:
        if data.startswith(magic):
            return kind
    return None


# ---------------------------------------------------------------- archives inside attachments
def list_archive(data, kind, depth, max_depth, prefix="", max_member=256 * 1024 * 1024):
    """Members of an archive held in memory, recursing into nested archives up to max_depth."""
    out = []

    def member(inner, size, mtime, encrypted=False, payload=None, note=""):
        ext, cat, _ = classify(inner.rsplit("/", 1)[-1])
        rec = {"inner_path": prefix + inner, "depth": depth, "size": size, "mtime": mtime,
               "encrypted": int(encrypted), "ext": ext, "category": cat, "hash": None, "note": note}
        out.append(rec)
        if payload is not None:
            rec["hash"] = blake(payload)
            sub = sniff(payload)
            if sub in ARCHIVE_KINDS:
                if depth < max_depth:
                    rec["note"] = rec["note"] or "archive, listed below"
                    out.extend(list_archive(payload, sub, depth + 1, max_depth, prefix + inner + "/", max_member))
                else:
                    rec["note"] = "archive, deeper than the limit"

    try:
        if kind == "zip":
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for i in z.infolist():
                    if i.is_dir():
                        continue
                    try:
                        mt = calendar.timegm(i.date_time + (0, 0, 0))
                    except (OverflowError, ValueError):
                        mt = None
                    if i.flag_bits & 0x1:
                        member(i.filename, i.file_size, mt, True, note="encrypted")
                    elif i.file_size > max_member:
                        member(i.filename, i.file_size, mt, note="too large to read")
                    else:
                        try:
                            member(i.filename, i.file_size, mt, payload=z.read(i))
                        except Exception as err:
                            member(i.filename, i.file_size, mt, note="unreadable: %s" % type(err).__name__)
        elif kind == "tar":
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as t:
                for ti in t:
                    if not ti.isfile():
                        continue
                    if ti.size > max_member:
                        member(ti.name, ti.size, ti.mtime, note="too large to read")
                        continue
                    f = t.extractfile(ti)
                    member(ti.name, ti.size, ti.mtime, payload=f.read() if f else None)
        elif kind == "gzip":
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as g:
                payload = g.read(max_member + 1)
            if sniff(payload) == "tar":
                return list_archive(payload, "tar", depth, max_depth, prefix, max_member)
            member("(gzip content)", len(payload), None, payload=payload[:max_member])
        elif kind in ("7z", "rar"):
            try:
                import libarchive
            except (ImportError, OSError):
                return [{"inner_path": prefix, "depth": depth, "size": None, "mtime": None, "encrypted": 0,
                         "ext": None, "category": None, "hash": None,
                         "note": "%s: install libarchive-c to list it" % kind}]
            with libarchive.memory_reader(data) as a:
                for e in a:
                    if not e.isfile:
                        continue
                    payload = b"".join(bytes(b) for b in e.get_blocks())
                    member(e.pathname, e.size or len(payload), e.mtime, payload=payload)
    except Exception as err:
        out.append({"inner_path": prefix, "depth": depth, "size": None, "mtime": None, "encrypted": 0,
                    "ext": None, "category": None, "hash": None,
                    "note": "unreadable (truncated?): %s" % type(err).__name__})
    return out


# ---------------------------------------------------------------- the message
def _payload_text(part):
    raw = part.get_payload(decode=True) or b""
    cs = part.get_content_charset() or "utf-8"
    for enc in (cs, "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("latin-1", "replace")


def _leaves(part):
    """Leaf parts of a message; a forwarded message (message/rfc822) is one leaf, not opened."""
    if part.get_content_type() == "message/rfc822":
        yield part
    elif part.is_multipart():
        for sub in part.get_payload() or []:
            if isinstance(sub, email.message.Message):
                yield from _leaves(sub)
    else:
        yield part


def _defects(msg):
    names = set()
    for part in msg.walk():
        for d in getattr(part, "defects", []) or []:
            names.add(type(d).__name__.replace("Defect", ""))
    return names


def _b64_truncated(part):
    if (part.get("Content-Transfer-Encoding") or "").strip().lower() != "base64":
        return False
    raw = part.get_payload(decode=False)
    if not isinstance(raw, str):
        return False
    s = re.sub(r"[^A-Za-z0-9+/=]", "", raw)
    return len(s) % 4 != 0


def parse(data, cfg=None, depth=0):
    """Everything bitacora keeps about one message, plus the messages forwarded inside it."""
    cfg = cfg or {}
    max_depth = int(cfg.get("mail_archive_depth", 3))
    tol = float(cfg.get("mail_date_tolerance_h", 48)) * 3600
    msg = email.message_from_bytes(data)
    damage = set()

    head_end = data.replace(b"\r\n", b"\n").find(b"\n\n")
    first = data.lstrip()[:200].split(b"\n", 1)[0]
    if first and not re.match(rb"^[!-9;-~]+[ \t]*:", first):
        damage.add("headers do not start the message")
    if head_end < 0:
        damage.add("no end of headers")
    elif b"\x00" in data[:head_end]:
        damage.add("NUL bytes in headers")

    from_ = addresses(msg.get("From"))
    rcpt = addresses(*(msg.get_all("To") or []), *(msg.get_all("Cc") or []))
    subject = decode_header(msg.get("Subject"))
    mid_list = msgid_list(msg.get("Message-ID"))
    mid = mid_list[0] if mid_list else ""
    irt = msgid_list(msg.get("In-Reply-To"))
    refs = msgid_list(msg.get("References"))
    list_id = msgid_list(msg.get("List-Id"))
    list_id = list_id[-1] if list_id else decode_header(msg.get("List-Id")).strip().lower()[:200]

    d_epoch, d_off, d_flags = parse_date(msg.get("Date"))
    rec_dates = received_dates(msg.get_all("Received"))
    r_first = rec_dates[-1] if rec_dates else None   # bottom-most: the first server
    r_last = rec_dates[0] if rec_dates else None     # top-most: delivery
    flags = [f + "_date" if f in ("missing", "unreadable") else f for f in d_flags]
    skew = None
    if d_epoch is not None and r_first is not None:
        skew = d_epoch - r_first
        if abs(skew) > tol:
            flags.append("date_vs_received")
            date, src = r_first, "received"
        else:
            date, src = d_epoch, "date"
    elif d_epoch is not None:
        date, src = d_epoch, "date"
    elif r_first is not None:
        date, src = r_first, "received"
    else:
        date, src = None, None

    status = msg.get("X-Mozilla-Status")
    status2 = msg.get("X-Mozilla-Status2")
    deleted = False
    try:
        deleted = bool(status and int(str(status).strip(), 16) & MOZ_EXPUNGED)
        deleted = deleted or bool(status2 and int(str(status2).strip(), 16) & MOZ_IMAP_DELETED)
    except ValueError:
        pass

    texts, att_hashes, attachments, embedded = [], [], [], []
    defects = _defects(msg)
    for d in ("StartBoundaryNotFound", "CloseBoundaryNotFound", "MissingHeaderBodySeparator",
              "FirstHeaderLineIsContinuation", "MisplacedEnvelopeHeader"):
        if d in defects:
            damage.add(re.sub(r"(?<!^)([A-Z])", r" \1", d).lower())
    n_part = 0
    for part in _leaves(msg):
        n_part += 1
        ctype = part.get_content_type()
        try:
            filename = part.get_filename()
        except Exception:
            filename = None
        filename = decode_header(filename) if filename else ""
        disp = part.get_content_disposition()
        if ctype == "message/rfc822":
            inner = part.get_payload()
            inner = inner[0] if isinstance(inner, list) and inner else None
            if inner is None:
                continue
            try:
                raw = inner.as_bytes()
            except Exception:
                raw = str(inner).encode("utf-8", "replace")
            h = blake(raw)
            att_hashes.append(h)
            attachments.append({"part": str(n_part), "filename": filename or "(forwarded message)",
                                "mime": ctype, "kind": "message", "size": len(raw), "hash": h, "truncated": 0,
                                "ext": "eml", "category": "email", "note": "", "members": []})
            if depth < max_depth:
                embedded.append(raw)
            continue
        is_att = bool(filename) or disp == "attachment" or part.get_content_maintype() not in ("text",)
        if not is_att:
            texts.append(WS_RE.sub(" ", _payload_text(part)).strip())
            continue
        payload = part.get_payload(decode=True) or b""
        h = blake(payload)
        att_hashes.append(h)
        kind = sniff(payload)
        ext, cat, _ = classify(filename) if filename else ("", None, None)
        truncated = _b64_truncated(part)
        members = []
        note = ""
        if kind in ARCHIVE_KINDS and max_depth > 0:
            members = list_archive(payload, kind, 1, max_depth)
            if any((m.get("note") or "").startswith("unreadable") for m in members if m["depth"] == 1):
                truncated = True
        if truncated:
            note = "incomplete"
            damage.add("attachment cut short")
        attachments.append({"part": str(n_part), "filename": filename, "mime": ctype, "kind": kind,
                            "size": len(payload), "hash": h, "truncated": int(truncated), "ext": ext,
                            "category": cat, "note": note, "members": members})

    text = "\x1e".join(t for t in texts if t)
    body_hash = blake(text.encode("utf-8", "surrogatepass") + b"\x1d" + ",".join(sorted(att_hashes)).encode())
    sender = from_[0][1] if from_ else ""
    rcpt_addrs = sorted(set(a for _, a in rcpt))
    date_key = str(int(d_epoch)) if d_epoch is not None else WS_RE.sub(" ", decode_header(msg.get("Date")))
    content = "\x1f".join([sender, ",".join(rcpt_addrs), subject, date_key, mid, body_hash])
    present = sum(1 for x in (sender, rcpt_addrs, subject, d_epoch, mid) if x)
    if not sender:
        damage.add("no sender")
    return {
        "hash": blake(content.encode("utf-8", "surrogatepass")),
        "copy_hash": blake(normalized_bytes(data)),
        "body_hash": body_hash,
        "body_len": len(text),
        "message_id": mid,
        "in_reply_to": irt[-1] if irt else "",
        "refs": " ".join(refs[-30:]),
        "list_id": list_id,
        "subject": subject[:500],
        "subject_key": subject_key(subject)[:500],
        "sender": sender,
        "sender_name": (from_[0][0] if from_ else "")[:200],
        "recipients": ",".join(rcpt_addrs)[:4000],
        "date": date,
        "date_source": src,
        "date_header": decode_header(msg.get("Date"))[:100],
        "date_offset": d_off,
        "date_skew": skew,
        "received_first": r_first,
        "received_last": r_last,
        "date_flags": flags,
        "fields": present,
        "size": len(data),
        "attachments": attachments,
        "embedded": embedded,
        "deleted": deleted,
        "damage": sorted(damage),
    }
