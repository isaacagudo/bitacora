"""Split a stored message into a skeleton and its attachments, and rebuild it byte for byte (ADR 0002).

Base64 attachment bodies are cut out of the raw message and replaced by a marker that names
the decoded content by its hash and records how it was encoded (line length, line ending, what
followed the last line). Rebuilding re-encodes the content and puts it back. A part is only cut
out when re-encoding it gives back exactly the same bytes, and the whole message is rebuilt and
compared with the original before anything is stored, so the archive never holds a message it
cannot give back unchanged.

The parser here works on bytes and only finds where each MIME part starts and ends; reading the
meaning of headers is left to the standard library.
"""

import base64
import email
import hashlib
import re

MARK_OPEN = b"\x00\x00BITACORA-BLOB "
MARK_CLOSE = b"\x00\x00"
MARK_RE = re.compile(re.escape(MARK_OPEN) + rb"([0-9a-f]{40}) (\d+) (crlf|lf) ([0-9a-f]*)" + re.escape(MARK_CLOSE))
HEADER_END_RE = re.compile(rb"\r?\n\r?\n")
MAX_DEPTH = 20


def blake(data):
    return hashlib.blake2b(data, digest_size=20).hexdigest()


def _header_end(raw, start, end):
    """(end of headers, start of body) for the entity in raw[start:end]."""
    if raw.startswith(b"\r\n", start):
        return start, start + 2
    if raw.startswith(b"\n", start):
        return start, start + 1
    m = HEADER_END_RE.search(raw, start, end)
    if not m:
        return end, end
    return m.start(), m.end()


def _encode(data, width, eol):
    enc = base64.b64encode(data)
    return eol.join(enc[i:i + width] for i in range(0, len(enc), width))


def _base64_segment(raw, start, end):
    """If raw[start:end] is base64 that re-encodes to the same bytes: (data, width, eol, tail), else None."""
    seg = raw[start:end]
    eol = b"\r\n" if b"\r\n" in seg else b"\n"
    body = seg.rstrip(b"\r\n")
    tail = seg[len(body):]
    lines = body.split(eol)
    if not lines or not lines[0]:
        return None
    width = len(lines[0])
    if width % 4 or width == 0:
        return None
    try:
        data = base64.b64decode(b"".join(lines), validate=True)
    except (ValueError, base64.binascii.Error):
        return None
    if _encode(data, width, eol) != body:
        return None
    return data, width, eol, tail


def _parts(raw, start, end, depth, min_size, out):
    """Collect (start, end, data, width, eol, tail) for every base64 attachment body to cut out."""
    if depth > MAX_DEPTH:
        return
    h_end, b_start = _header_end(raw, start, end)
    try:
        head = email.message_from_bytes(raw[start:h_end] + b"\n\n")
    except Exception:
        return
    ctype = head.get_content_type()
    if ctype.startswith("multipart/"):
        boundary = head.get_param("boundary")
        if not boundary or not isinstance(boundary, str):
            return
        try:
            bnd = boundary.encode("ascii")
        except UnicodeEncodeError:
            return
        delim = re.compile(rb"(?m)^--" + re.escape(bnd) + rb"(--)?[ \t]*\r?$")
        marks = list(delim.finditer(raw, b_start, end))
        for a, b in zip(marks, marks[1:]):
            if a.group(1):           # closing delimiter: nothing after it is a part
                break
            p_start = a.end()
            if raw.startswith(b"\r\n", p_start):
                p_start += 2
            elif raw.startswith(b"\n", p_start):
                p_start += 1
            p_end = b.start()
            if raw[p_end - 2:p_end] == b"\r\n":
                p_end -= 2
            elif raw[p_end - 1:p_end] == b"\n":
                p_end -= 1
            if p_end > p_start:
                _parts(raw, p_start, p_end, depth + 1, min_size, out)
        return
    if ctype == "message/rfc822":
        _parts(raw, b_start, end, depth + 1, min_size, out)
        return
    cte = (head.get("Content-Transfer-Encoding") or "").strip().lower()
    if cte != "base64" or end - b_start < min_size:
        return
    try:
        filename = head.get_filename()
    except Exception:
        filename = None
    if ctype.startswith("text/") and not filename and head.get_content_disposition() != "attachment":
        return       # message text stays in the skeleton, where it is searched
    found = _base64_segment(raw, b_start, end)
    if found:
        out.append((b_start, end) + found)


def split(raw, min_size=1024):
    """(skeleton, {hash: data}) for a raw message. The skeleton is raw itself when nothing is cut out."""
    if MARK_OPEN in raw:
        return raw, {}
    found = []
    try:
        _parts(raw, 0, len(raw), 0, min_size, found)
    except RecursionError:
        return raw, {}
    if not found:
        return raw, {}
    found.sort()
    pieces, blobs, pos = [], {}, 0
    for s, e, data, width, eol, tail in found:
        if s < pos:
            continue
        h = blake(data)
        blobs[h] = data
        pieces.append(raw[pos:s])
        pieces.append(MARK_OPEN + b"%s %d %s %s" % (h.encode(), width, b"crlf" if eol == b"\r\n" else b"lf",
                                                    tail.hex().encode()) + MARK_CLOSE)
        pos = e
    pieces.append(raw[pos:])
    skeleton = b"".join(pieces)
    if rebuild(skeleton, blobs.get) != raw:      # never store what cannot be given back unchanged
        return raw, {}
    return skeleton, blobs


def blob_refs(skeleton):
    return [m.group(1).decode() for m in MARK_RE.finditer(skeleton)]


def rebuild(skeleton, get_blob, missing=None):
    """The original message. get_blob(hash) returns the decoded content, or None if it was removed:
    then missing(hash) gives the bytes to put in its place (a note), or the rebuild fails with KeyError."""
    def put(m):
        h = m.group(1).decode()
        data = get_blob(h)
        if data is None:
            if missing is None:
                raise KeyError(h)
            return missing(h)
        eol = b"\r\n" if m.group(3) == b"crlf" else b"\n"
        return _encode(data, int(m.group(2)), eol) + bytes.fromhex(m.group(4).decode())
    return MARK_RE.sub(put, skeleton)
