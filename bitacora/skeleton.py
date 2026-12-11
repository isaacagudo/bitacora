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


# ---------------------------------------------------------------- copies with removed attachments (ADR 0008)
def _part_headers(skel, body_start):
    """(start, end, eol) of the headers of the MIME entity whose body starts at body_start, or None.

    The headers of an entity begin after a boundary line, after the blank line that ends the headers of the
    message/rfc822 part holding it, or at the start of the message; they contain no blank line."""
    if skel.endswith(b"\r\n\r\n", 0, body_start):
        end, eol = body_start - 2, b"\r\n"
    elif skel.endswith(b"\n\n", 0, body_start):
        end, eol = body_start - 1, b"\n"
    else:
        return None
    start = 0
    blank = max(skel.rfind(b"\n\n", 0, end), skel.rfind(b"\n\r\n", 0, end))
    if blank >= 0:
        start = skel.index(b"\n", blank + 1) + 1
    delim = skel.rfind(b"\n--", 0, end)
    if delim >= 0:
        nl = skel.find(b"\n", delim + 1)
        if 0 <= nl < end:
            start = max(start, nl + 1)
    return start, end, eol


DROPPED_HEADERS = (b"content-type", b"content-disposition", b"content-transfer-encoding")


def _rewrite_headers(block, eol, new):
    """The header block with Content-Type, Content-Disposition and Content-Transfer-Encoding replaced."""
    lines = block.split(eol)
    if lines and lines[-1] == b"":
        lines.pop()
    kept, drop = [], False
    for ln in lines:
        if ln[:1] in (b" ", b"\t"):
            if not drop:
                kept.append(ln)
            continue
        drop = ln.split(b":", 1)[0].strip().lower() in DROPPED_HEADERS
        if not drop:
            kept.append(ln)
    return eol.join(kept + list(new)) + eol


def rebuild_edited(skeleton, get_blob, replacements):
    """The message with each removed attachment replaced by a small text attachment.

    replacements maps a blob hash to (header lines, text bytes): the headers replace the part's Content-Type,
    Content-Disposition and Content-Transfer-Encoding, and the text is put in base64 with the line width of the
    original. Every other attachment is put back as in rebuild()."""
    out, pos = [], 0
    for m in MARK_RE.finditer(skeleton):
        h = m.group(1).decode()
        if h not in replacements:
            continue
        headers, text = replacements[h]
        eol = b"\r\n" if m.group(3) == b"crlf" else b"\n"
        found = _part_headers(skeleton, m.start())
        if found:
            hs, he, heol = found
            out.append(skeleton[pos:hs])
            out.append(_rewrite_headers(skeleton[hs:he], heol, headers))
            out.append(skeleton[he:m.start()])
        else:
            out.append(skeleton[pos:m.start()])
        out.append(_encode(text, int(m.group(2)), eol) + bytes.fromhex(m.group(4).decode()))
        pos = m.end()
    out.append(skeleton[pos:])
    return rebuild(b"".join(out), get_blob, lambda h: b"")
