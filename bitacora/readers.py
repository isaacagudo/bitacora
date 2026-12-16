"""Mailbox readers: split mailboxes into raw messages, read in place (ADR 0001).

Nothing here writes anything. Single-file mailboxes (mbox, Eudora .mbx, Outlook Express .dbx) are read from
any binary file-like object, so a mailbox inside an archive is streamed exactly like one
on disk. One-file-per-message mailboxes (Apple Mail .emlx, maildir, loose .eml, Outlook .msg) are read
from (name, data) pairs.

Thunderbird's .msf index files are never read: they are often out of step with their
mbox in copies of copies, which is one way Thunderbird ends up showing wrong threads.
"""

import calendar
import plistlib
import re
import struct
from dataclasses import dataclass
from typing import Optional

CHUNK = 1024 * 1024

# A header line: field name (printable ASCII except ':' and space), then ':'.
HEADER_RE = re.compile(rb"^[!-9;-~]+[ \t]*:")
# The date at the end of an mbox separator line ("From - Tue Jun 03 10:20:00 2003",
# "From someone@example.org  Tue Jun  3 10:20:00 2003", sometimes with a zone).
ASCTIME_RE = re.compile(
    r"([A-Z][a-z]{2})\s+([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s+"
    r"(?:[A-Z]{3,5}\s+|[+-]\d{4}\s+)?(\d{4})")
MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct",
                                      "Nov", "Dec"), 1)}
# maildir file names: "<seconds>.<unique>.<host>:2,<flags>" (':' is '!' or ';' on Windows file systems)
MAILDIR_INFO_RE = re.compile(r"[:!;]2,([A-Za-z]*)$")
MAILDIR_TIME_RE = re.compile(r"^(\d{9,10})\.")
EMLX_DELETED = 1 << 1


@dataclass
class RawMessage:
    locator: str                     # "@<byte offset>" in an mbox, or the file name in a folder mailbox
    data: bytes
    envelope: Optional[float] = None  # epoch seconds written by the program that stored it
    envelope_local: bool = False     # envelope in local time with no zone (mbox separator lines)
    deleted: bool = False            # marked deleted by the mail program but still stored
    flags: str = ""
    truncated: str = ""              # why the stored message is incomplete, if it is
    original: Optional[bytes] = None  # the file as it was, when data is a conversion of it (.msg, ADR 0010)


def iter_lines(f, chunk=CHUNK):
    """Lines (with their b'\\n') of a binary stream that may only offer read()."""
    rest = b""
    while True:
        block = f.read(chunk)
        if not block:
            break
        lines = (rest + block).split(b"\n")
        rest = lines.pop()
        for ln in lines:
            yield ln + b"\n"
    if rest:
        yield rest


def envelope_date(line):
    """Epoch seconds (local time read as UTC) from an mbox separator line, or None."""
    m = ASCTIME_RE.search(line.decode("latin-1"))
    if not m:
        return None
    mon = MONTHS.get(m.group(2))
    if not mon:
        return None
    try:
        y, d, hh, mm, ss = int(m.group(7)), int(m.group(3)), int(m.group(4)), int(m.group(5)), int(m.group(6) or 0)
        if not (1970 <= y <= 2100):
            return None
        return float(calendar.timegm((y, mon, d, hh, mm, ss, 0, 0, 0)))
    except (ValueError, OverflowError):
        return None


def read_mbox(f, max_bytes=200 * 1024 * 1024):
    """Messages of an mbox file (Thunderbird, Eudora, Unix mail, Apple Mail 1.x).

    A line starting with "From " separates messages only when the next line looks like a
    header and, unless the separator carries a date, the line before it is blank: so an
    unquoted "From " inside a body does not split a message in two. Quoted ">From " lines
    are left as stored; the hashes undo the quoting (mailparse.normalized_bytes).
    """
    cur = None            # [offset, envelope, parts, size, truncated]
    pending = None        # candidate separator line waiting for the next line: (offset, line)
    prev_blank = True
    offset = 0

    def start(off, line):
        return [off, envelope_date(line), [], 0, ""]

    def add(msg, line):
        if msg[3] + len(line) > max_bytes:
            msg[4] = "larger than the read limit"
        else:
            msg[2].append(line)
        msg[3] += len(line)

    def finish(msg):
        data = b"".join(msg[2])
        if data.endswith(b"\n\n"):
            data = data[:-1]            # the blank line mbox puts before the next separator
        elif data.endswith(b"\r\n\r\n"):
            data = data[:-2]
        return RawMessage("@%d" % msg[0], data, msg[1], True, truncated=msg[4])

    for line in iter_lines(f):
        if pending is not None:
            poff, pline = pending
            pending = None
            if HEADER_RE.match(line) and (prev_blank or envelope_date(pline) is not None):
                if cur is not None and cur[3] > 0:
                    yield finish(cur)
                cur = start(poff, pline)
            else:
                if cur is None:
                    cur = start(poff, b"")
                add(cur, pline)
            prev_blank = False
        if line.startswith(b"From "):
            pending = (offset, line)
        else:
            if cur is None:
                if line.strip():
                    cur = start(offset, b"")   # no separator at the top: a damaged or bare file
                else:
                    offset += len(line)
                    continue
            add(cur, line)
            prev_blank = not line.strip()
        offset += len(line)
    if pending is not None:
        if cur is None:
            cur = start(pending[0], b"")
        add(cur, pending[1])
    if cur is not None and cur[3] > 0:
        yield finish(cur)


def read_emlx(name, data):
    """One Apple Mail .emlx file: byte count, message, then a plist with flags and dates."""
    nl = data.find(b"\n")
    try:
        n = int(data[:nl].strip())
    except ValueError:
        return RawMessage(name, data, truncated="no length line")
    body = data[nl + 1:nl + 1 + n]
    truncated = "" if len(body) == n else "shorter than its length line"
    if name.lower().endswith(".partial.emlx"):
        truncated = truncated or "attachments stored apart (.partial.emlx)"
    env = None
    flags = 0
    try:
        meta = plistlib.loads(data[nl + 1 + n:].strip() or b"<plist/>")
        if isinstance(meta, dict):
            flags = int(meta.get("flags") or 0)
            dr = meta.get("date-received") or meta.get("date-sent")
            if isinstance(dr, (int, float)) and 3e8 < dr < 4.2e9:
                env = float(dr)
    except Exception:
        pass
    return RawMessage(name, body, env, False, bool(flags & EMLX_DELETED), "emlx:%d" % flags if flags else "",
                      truncated)


def read_maildir_file(name, data, mtime=None):
    """One maildir message; flags and delivery time come from its file name."""
    base = name.rsplit("/", 1)[-1]
    m = MAILDIR_INFO_RE.search(base)
    flags = m.group(1) if m else ""
    t = MAILDIR_TIME_RE.match(base)
    env = float(t.group(1)) if t else mtime
    return RawMessage(name, data, env, False, "T" in flags, flags)


def read_eml(name, data):
    return RawMessage(name, data)


def is_maildir_name(name):
    base = name.rsplit("/", 1)[-1]
    return bool(MAILDIR_INFO_RE.search(base) or MAILDIR_TIME_RE.match(base))


# ---------------------------------------------------------------- Outlook Express
DBX_MAIL = (0xFE12ADCF, 0x6F74FDC5, 0x11D1E366, 0xC0004E9A)    # a .dbx folder of messages (OE 5 and 6)
DBX_FOLDERS = (0xFE12ADCF, 0x6F74FDC6, 0x11D1E366, 0xC0004E9A)  # Folders.dbx: the folder tree, no messages
DBX_ITEM_COUNT, DBX_ROOT = 0xC4, 0xE4
DBX_BLOCK = 0x200
DBX_FILETIME_EPOCH = 11644473600


class DbxError(ValueError):
    pass


def dbx_kind(head):
    """'mail', 'folders' or None from the first 16 bytes of a .dbx file."""
    if len(head) < 16:
        return None
    sig = struct.unpack_from("<4I", head)
    return "mail" if sig == DBX_MAIL else "folders" if sig == DBX_FOLDERS else None


def read_dbx(f, max_bytes=200 * 1024 * 1024):
    """Messages of an Outlook Express 5/6 .dbx folder: f is a seekable binary file.

    The file holds a tree of index entries; each entry lists the properties of one message (dates, flags, the
    offset of its text) and the text itself is a chain of blocks of at most 512 bytes. The text is the message as
    it came in, so nothing is converted. Messages whose text Outlook Express never downloaded (offset 0: only the
    list of an IMAP or Hotmail folder) are skipped. The locator is "@<offset of the first block>".
    """
    def at(off, n):
        f.seek(off)
        data = f.read(n)
        if len(data) != n:
            raise DbxError("short read at %d" % off)
        return data

    kind = dbx_kind(at(0, 16))
    if kind == "folders":
        return
    if kind != "mail":
        raise DbxError("not an Outlook Express mail folder (.dbx)")
    f.seek(0, 2)
    size = f.tell()
    count, = struct.unpack("<I", at(DBX_ITEM_COUNT, 4))
    root, = struct.unpack("<I", at(DBX_ROOT, 4))
    entries = []
    seen = set()

    def node(pos, depth):
        if not 0 < pos < size or pos in seen or depth > 64:
            raise DbxError("damaged index at %d" % pos)
        seen.add(pos)
        head = at(pos, 24)
        left, = struct.unpack_from("<I", head, 8)
        n = head[17]
        left_count, = struct.unpack_from("<i", head, 20)
        if left_count > 0:
            node(left, depth + 1)
        body = at(pos + 24, 12 * n)
        for k in range(n):
            ptr, child, child_count = struct.unpack_from("<IIi", body, 12 * k)
            entries.append(ptr)
            if child_count > 0:
                node(child, depth + 1)

    if count and root:
        node(root, 0)
    for index in entries:
        try:
            info = _dbx_info(at, index, size)
        except DbxError:
            continue
        off = info.get("offset")
        if not off:
            continue
        data, truncated = _dbx_text(at, off, size, max_bytes)
        if not data:
            continue
        flags = info.get("flags")
        yield RawMessage("@%d" % off, data, info.get("received"), False, False,
                         "dbx:%x" % flags if flags else "", truncated)


def _dbx_info(at, index, size):
    """The properties of one message the reader needs: offset of its text, flags, time received."""
    if not 0 < index < size:
        raise DbxError("bad index")
    head = at(index, 12)
    length, = struct.unpack_from("<I", head, 4)
    n = head[10]
    if n == 0 or 12 + 4 * n > min(length + 12, 0x10000):
        raise DbxError("bad message entry")
    values = at(index + 12, 4 * n)
    data_at = index + 12 + 4 * n
    out = {}
    for k in range(n):
        v, = struct.unpack_from("<I", values, 4 * k)
        typ, val = v & 0xFF, v >> 8
        direct = bool(typ & 0x80)
        typ &= 0x7F
        if typ in (0x01, 0x04):
            out["flags" if typ == 0x01 else "offset"] = val if direct else struct.unpack("<I", at(data_at + val, 4))[0]
        elif typ == 0x12 and not direct:
            ft, = struct.unpack("<Q", at(data_at + val, 8))
            t = ft / 1e7 - DBX_FILETIME_EPOCH
            if 0 < t < 4.2e9:
                out["received"] = t
    return out


def _dbx_text(at, off, size, max_bytes):
    """The text of a message: its chain of blocks. (bytes, why it is incomplete or '')."""
    parts, total, seen = [], 0, set()
    while off:
        if not 0 < off < size or off in seen:
            return b"".join(parts), "damaged block chain"
        seen.add(off)
        head = at(off, 16)
        self_off, _, n, _, nxt = struct.unpack("<IIHHI", head)
        if self_off != off or not 0 < n <= DBX_BLOCK:
            return b"".join(parts), "damaged block chain"
        if total + n > max_bytes:
            return b"".join(parts), "larger than the read limit"
        parts.append(at(off + 16, n))
        total += n
        off = nxt
    return b"".join(parts), ""
