"""Outlook .msg items read as mail (ADR 0010).

A .msg file is a compound file (cfb.py) that holds MAPI properties, not a mail message. bitácora turns it into an
RFC 822 message so that search, threads, people, attachments and exports work as for any other mail. The
conversion is deterministic (the same .msg always gives the same bytes) and says what it is in an
`X-Bitacora-Converted` header; the .msg itself is kept as it was, as a blob, so it can be given back byte for byte.

What the message is made of:
- the headers: the internet headers Outlook kept when the mail came in (PR_TRANSPORT_MESSAGE_HEADERS), minus the
  Content-* and MIME-Version fields, which describe a body that is no longer there; for mail Outlook wrote itself
  (sent items, drafts), headers made from the properties (sender, recipients, subject, dates, Message-ID);
- the body: plain text and HTML when Outlook kept them; the RTF body only when there is neither;
- the attachments, each with its name and type; an attached Outlook item as a message/rfc822 part, converted the
  same way. Embedded OLE objects are not converted: a header says how many, and the original .msg keeps them.
"""

import base64
import datetime
import hashlib
import quopri
import re
import struct
from urllib.parse import quote

from .cfb import STORAGE, STREAM, CFBError, CompoundFile, is_cfb

CONVERTER = "msg; v=1"

# Property ids (MS-OXPROPS)
MESSAGE_CLASS, SUBJECT, CLIENT_SUBMIT_TIME = 0x001A, 0x0037, 0x0039
SENT_REP_NAME, SENT_REP_ADDRTYPE, SENT_REP_EMAIL = 0x0042, 0x0064, 0x0065
TRANSPORT_HEADERS = 0x007D
SENDER_NAME, SENDER_ADDRTYPE, SENDER_EMAIL = 0x0C1A, 0x0C1E, 0x0C1F
RECIP_TYPE = 0x0C15
DISPLAY_BCC, DISPLAY_CC, DISPLAY_TO = 0x0E02, 0x0E03, 0x0E04
DELIVERY_TIME, MESSAGE_FLAGS = 0x0E06, 0x0E07
BODY, RTF_COMPRESSED, HTML = 0x1000, 0x1009, 0x1013
MESSAGE_ID, REFERENCES, IN_REPLY_TO = 0x1035, 0x1039, 0x1042
DISPLAY_NAME, ADDRTYPE, EMAIL_ADDRESS, CREATION_TIME = 0x3001, 0x3002, 0x3003, 0x3007
ATTACH_DATA, ATTACH_FILENAME, ATTACH_METHOD, ATTACH_LONG_FILENAME = 0x3701, 0x3704, 0x3705, 0x3707
ATTACH_MIME, ATTACH_CONTENT_ID = 0x370E, 0x3712
SMTP_ADDRESS = 0x39FE
INTERNET_CPID, MESSAGE_CODEPAGE = 0x3FDE, 0x3FFD
SENDER_SMTP, SENT_REP_SMTP = 0x5D01, 0x5D02

PT_I2, PT_LONG, PT_BOOLEAN, PT_I8, PT_STRING8, PT_UNICODE, PT_SYSTIME, PT_BINARY, PT_OBJECT = \
    0x0002, 0x0003, 0x000B, 0x0014, 0x001E, 0x001F, 0x0040, 0x0102, 0x000D
METHOD_EMBEDDED, METHOD_OLE = 5, 6
SUBSTG_RE = re.compile(r"^__substg1\.0_([0-9A-Fa-f]{4})([0-9A-Fa-f]{4})$")
MAX_DEPTH = 8
EOL = b"\r\n"

# The dictionary every compressed RTF body starts with (MS-OXRTFCP 2.1.3.1.1).
RTF_PREBUF = (b"{\\rtf1\\ansi\\mac\\deff0\\deftab720{\\fonttbl;}{\\f0\\fnil \\froman \\fswiss \\fmodern \\fscript "
              b"\\fdecor MS Sans SerifSymbolArialTimes New RomanCourier{\\colortbl\\red0\\green0\\blue0\r\n\\par "
              b"\\pard\\plain\\f0\\fs20\\b\\i\\u\\tab\\tx")


class MsgError(ValueError):
    pass


def is_msg(data):
    return is_cfb(data)


# ---------------------------------------------------------------- properties
class Props:
    """The properties of the message, of an attachment or of a recipient (one storage of the .msg)."""

    def __init__(self, cf, storage, header_len, codepage=None):
        self.cf = cf
        self.kids = cf.children(storage)
        self.fixed = {}
        self.streams = {}
        p = self.kids.get("__properties_version1.0")
        if p is not None and p.type == STREAM:
            data = cf.read(p)[header_len:]
            for i in range(0, len(data) - 15, 16):
                tag = struct.unpack_from("<I", data, i)[0]
                self.fixed[tag >> 16] = (tag & 0xFFFF, data[i + 8:i + 16])
        for name, e in self.kids.items():
            m = SUBSTG_RE.match(name)
            if m:
                self.streams.setdefault(int(m.group(1), 16), (int(m.group(2), 16), e))
        self.codepage = codepage or self.int(INTERNET_CPID) or self.int(MESSAGE_CODEPAGE) or 1252

    def int(self, pid):
        v = self.fixed.get(pid)
        if not v:
            return None
        t, raw = v
        if t in (PT_LONG, PT_BOOLEAN):
            return struct.unpack_from("<i", raw)[0]
        if t == PT_I2:
            return struct.unpack_from("<h", raw)[0]
        if t == PT_I8:
            return struct.unpack_from("<q", raw)[0]
        return None

    def time(self, pid):
        """A PT_SYSTIME property as an aware UTC datetime, or None."""
        v = self.fixed.get(pid)
        if not v or v[0] != PT_SYSTIME:
            return None
        ft = struct.unpack_from("<Q", v[1])[0]
        if not ft:
            return None
        try:
            return datetime.datetime(1601, 1, 1, tzinfo=datetime.timezone.utc) + \
                datetime.timedelta(microseconds=ft // 10)
        except OverflowError:
            return None

    def raw(self, pid):
        s = self.streams.get(pid)
        if not s or s[1].type != STREAM:
            return None
        return self.cf.read(s[1])

    def binary(self, pid):
        s = self.streams.get(pid)
        return self.raw(pid) if s and s[0] == PT_BINARY else None

    def text(self, pid):
        s = self.streams.get(pid)
        if not s:
            return None
        data = self.raw(pid)
        if data is None:
            return None
        if s[0] == PT_UNICODE:
            return data.decode("utf-16-le", "replace").split("\x00", 1)[0]
        if s[0] in (PT_STRING8, PT_BINARY):
            return decode(data.split(b"\x00", 1)[0] if s[0] == PT_STRING8 else data, self.codepage)
        return None

    def storage(self, pid):
        s = self.streams.get(pid)
        return s[1] if s and s[1].type == STORAGE else None


def decode(data, codepage):
    for name in (_codec(codepage), "cp1252"):
        try:
            return data.decode(name)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("latin-1")


def _codec(cp):
    return {65001: "utf-8", 20127: "ascii", 28591: "latin-1", 1200: "utf-16-le", 50220: "iso2022_jp",
            51932: "euc_jp", 20866: "koi8_r", 936: "gbk", 949: "cp949", 950: "big5", 932: "cp932"}.get(
        cp, "iso8859_%d" % (cp - 28590) if 28591 < cp <= 28606 else "cp%d" % cp)


# ---------------------------------------------------------------- compressed RTF (MS-OXRTFCP)
def decompress_rtf(data):
    """The RTF body Outlook stores compressed (PR_RTF_COMPRESSED)."""
    if len(data) < 16:
        raise MsgError("compressed RTF too short")
    comp_size, raw_size, magic = struct.unpack_from("<III", data, 0)
    if magic == 0x414C454D:            # "MELA": stored uncompressed
        return data[16:16 + raw_size]
    if magic != 0x75465A4C:            # "LZFu"
        raise MsgError("unknown compressed RTF")
    buf = bytearray(4096)
    buf[:len(RTF_PREBUF)] = RTF_PREBUF
    wp = len(RTF_PREBUF)
    out = bytearray()
    src = data[16:4 + comp_size]
    i, n = 0, len(src)
    while i < n:
        control = src[i]
        i += 1
        for bit in range(8):
            if i >= n:
                break
            if control & (1 << bit):
                if i + 1 >= n:
                    break
                ref = (src[i] << 8) | src[i + 1]
                i += 2
                off, length = ref >> 4, (ref & 0xF) + 2
                if off == wp:
                    return bytes(out[:raw_size])
                for k in range(length):
                    c = buf[(off + k) & 0xFFF]
                    out.append(c)
                    buf[wp] = c
                    wp = (wp + 1) & 0xFFF
            else:
                c = src[i]
                i += 1
                out.append(c)
                buf[wp] = c
                wp = (wp + 1) & 0xFFF
    return bytes(out[:raw_size])


# ---------------------------------------------------------------- headers
def _encoded_words(text):
    """RFC 2047 encoded words (UTF-8, base64), each under 76 characters."""
    words, chunk = [], b""
    for ch in text:
        b = ch.encode("utf-8", "surrogatepass")
        if len(chunk) + len(b) > 45:
            words.append(chunk)
            chunk = b""
        chunk += b
    if chunk:
        words.append(chunk)
    return [b"=?utf-8?b?" + base64.b64encode(w) + b"?=" for w in words]


def _clean(text):
    return " ".join((text or "").replace("\x00", "").split())


def _phrase(text):
    """A display name or subject as header bytes: plain when it is printable ASCII, else encoded words."""
    text = _clean(text)
    try:
        raw = text.encode("ascii")
        if all(32 <= c < 127 for c in raw):
            return [raw]
    except UnicodeEncodeError:
        pass
    return _encoded_words(text)


def _address(name, addr):
    addr = _clean(addr)
    if addr and ("@" not in addr or any(c in addr for c in " <>\",;")):
        addr = ""                      # an Exchange (X.500) address is no mail address
    name = _clean(name)
    if name == addr:
        name = ""
    if not name:
        return [b"<" + addr.encode("ascii", "replace") + b">"] if addr else []
    words = _phrase(name)
    if len(words) == 1 and not words[0].startswith(b"=?"):
        if re.search(rb"[()<>@,;:\\\".\[\]]", words[0]):
            words = [b'"' + words[0].replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"']
    return words + ([b"<" + addr.encode("ascii", "replace") + b">"] if addr else [])


def _field(name, tokens):
    """One header field folded at 78 characters (tokens are not split)."""
    line = name.encode("ascii") + b":"
    lines = []
    for t in tokens:
        if len(line) + 1 + len(t) > 78 and len(line) > len(name) + 1:
            lines.append(line)
            line = b""
        line += b" " + t
    lines.append(line)
    return EOL.join(lines) + EOL


def _address_list(name, addresses):
    tokens = []
    for i, words in enumerate(addresses):
        words = list(words)
        if i < len(addresses) - 1:
            words[-1] += b","
        tokens += words
    return _field(name, tokens) if tokens else b""


def _date(dt):
    days = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    return ("%s, %02d %s %04d %02d:%02d:%02d +0000" % (days[dt.weekday()], dt.day, months[dt.month - 1], dt.year,
                                                        dt.hour, dt.minute, dt.second)).encode("ascii")


def _ids(text):
    return [t.encode("ascii", "replace") for t in _clean(text).split()]


def _transport_headers(text):
    """The kept internet headers, without the fields that describe the body: [(lower name, raw lines)]."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    end = text.find("\n\n")
    if end >= 0:
        text = text[:end]
    fields = []
    for line in text.split("\n"):
        if not line.strip():
            continue
        if line[:1] in (" ", "\t") and fields:
            fields[-1][1].append(line)
        elif ":" in line:
            fields.append((line.split(":", 1)[0].strip().lower(), [line]))
    out = []
    for name, lines in fields:
        if name.startswith("content-") or name == "mime-version":
            continue
        raw = "\r\n".join(lines).encode("utf-8", "surrogateescape")
        out.append((name, raw + EOL))
    return out


# ---------------------------------------------------------------- parts
def _b64(data):
    return base64.encodebytes(data).replace(b"\n", EOL)


def _qp_text(text):
    data = text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8", "surrogatepass")
    return quopri.encodestring(data).replace(b"\n", EOL)


def _param(key, value):
    """A Content-Type/Disposition parameter: quoted ASCII, or RFC 2231 UTF-8."""
    value = _clean(value)
    if all(32 <= ord(c) < 127 for c in value):
        return b'%s="%s"' % (key.encode(), value.replace("\\", "\\\\").replace('"', '\\"').encode("ascii"))
    return b"%s*=utf-8''%s" % (key.encode(), quote(value, safe="").encode("ascii"))


def _text_part(subtype, text):
    return (b"Content-Type: text/" + subtype + b"; charset=utf-8" + EOL +
            b"Content-Transfer-Encoding: quoted-printable" + EOL + EOL + _qp_text(text))


def _attachment_part(filename, mime, data, cid=None):
    mime = _clean(mime).lower() or "application/octet-stream"
    if not re.match(r"^[a-z0-9.+-]+/[a-z0-9.+-]+$", mime) or mime.startswith(("multipart/", "message/")):
        mime = "application/octet-stream"
    head = b"Content-Type: " + mime.encode("ascii")
    if filename:
        head += b"; " + _param("name", filename)
    head += EOL + b"Content-Disposition: attachment"
    if filename:
        head += b"; " + _param("filename", filename)
    head += EOL
    if cid:
        head += b"Content-ID: <" + _clean(cid).strip("<>").encode("ascii", "replace") + b">" + EOL
    return head + b"Content-Transfer-Encoding: base64" + EOL + EOL + _b64(data)


def _message_part(filename, data):
    head = b"Content-Type: message/rfc822" + EOL + b"Content-Disposition: attachment"
    if filename:
        head += b"; " + _param("filename", filename)
    return head + EOL + b"Content-Transfer-Encoding: 8bit" + EOL + EOL + data


def _multipart(subtype, parts):
    """A multipart body (headers + body) whose boundary comes from its content, so it is the same every time."""
    digest = hashlib.blake2b(b"\x00".join(parts), digest_size=10).hexdigest()
    boundary = ("=_bitacora_%s_%s" % (subtype, digest)).encode("ascii")
    body = b""
    for p in parts:
        if not p.endswith(EOL):
            p += EOL
        body += b"--" + boundary + EOL + p
    body += b"--" + boundary + b"--" + EOL
    return b"Content-Type: multipart/" + subtype.encode() + b"; boundary=\"" + boundary + b"\"" + EOL + EOL + body


# ---------------------------------------------------------------- the conversion
class Converted:
    """The message made from a .msg: data (RFC 822 bytes), envelope (epoch seconds or None), flags."""

    def __init__(self, data, envelope=None, flags="", notes=()):
        self.data = data
        self.envelope = envelope
        self.flags = flags
        self.notes = list(notes)


def convert(data):
    """The RFC 822 message of a .msg file (bytes). Raises MsgError (or CFBError) for what is not one."""
    try:
        cf = CompoundFile(data)
    except CFBError as err:
        raise MsgError(str(err)) from err
    return _convert(cf, None, 32, 0)


def _sender(p):
    name = p.text(SENT_REP_NAME) or p.text(SENDER_NAME)
    addr = None
    for pid, typ in ((SENT_REP_SMTP, None), (SENT_REP_EMAIL, SENT_REP_ADDRTYPE), (SENDER_SMTP, None),
                     (SENDER_EMAIL, SENDER_ADDRTYPE)):
        v = p.text(pid)
        if v and "@" in v and (typ is None or (p.text(typ) or "SMTP").upper() == "SMTP"):
            addr = v
            break
    return name, addr


def _recipients(cf, root, codepage):
    out = {1: [], 2: [], 3: []}
    kids = cf.children(root)
    for name in sorted(n for n in kids if n.startswith("__recip_version1.0_#")):
        r = Props(cf, kids[name], 8, codepage)
        kind = r.int(RECIP_TYPE) or 1
        addr = r.text(SMTP_ADDRESS)
        if not addr:
            a = r.text(EMAIL_ADDRESS)
            if a and "@" in a and (r.text(ADDRTYPE) or "SMTP").upper() == "SMTP":
                addr = a
        out.setdefault(kind & 0xF, []).append(_address(r.text(DISPLAY_NAME), addr))
    return out


def _signed_body(p, cf, kids):
    """The MIME body of an S/MIME signed item (class IPM.Note.SMIME.MultipartSigned), byte for byte, or None."""
    if not (p.text(MESSAGE_CLASS) or "").lower().startswith("ipm.note.smime.multipartsigned"):
        return None
    names = [n for n in kids if n.startswith("__attach_version1.0_#")]
    if len(names) != 1:
        return None
    data = Props(cf, kids[names[0]], 8, p.codepage).binary(ATTACH_DATA)
    if not data or not re.match(rb"(?i)^content-type:\s*multipart/signed", data.lstrip()):
        return None
    return data.lstrip()


def _convert(cf, storage, header_len, depth):
    if depth > MAX_DEPTH:
        raise MsgError("items nested too deep")
    p = Props(cf, storage, header_len)
    root = storage or cf.root
    notes = []
    when = p.time(CLIENT_SUBMIT_TIME) or p.time(DELIVERY_TIME) or p.time(CREATION_TIME)
    received = p.time(DELIVERY_TIME)

    # headers
    head = b"X-Bitacora-Converted: " + CONVERTER.encode() + EOL
    kept = _transport_headers(p.text(TRANSPORT_HEADERS))
    have = {n for n, _ in kept}
    for _, raw in kept:
        head += raw
    if "from" not in have:
        name, addr = _sender(p)
        sender = _address(name, addr)
        if sender:
            head += _address_list("From", [sender])
    recips = _recipients(cf, root, p.codepage)
    for kind, field, display in ((1, "To", DISPLAY_TO), (2, "Cc", DISPLAY_CC), (3, "Bcc", DISPLAY_BCC)):
        if field.lower() in have:
            continue
        addrs = [a for a in recips.get(kind, []) if a]
        if not addrs and p.text(display):
            addrs = [_phrase(x) for x in p.text(display).split(";") if x.strip()]
        head += _address_list(field, addrs)
    if "subject" not in have and p.text(SUBJECT) is not None:
        head += _field("Subject", _phrase(p.text(SUBJECT)))
    if "date" not in have and when:
        head += _field("Date", [_date(when)])
    for pid, field in ((MESSAGE_ID, "Message-ID"), (IN_REPLY_TO, "In-Reply-To"), (REFERENCES, "References")):
        if field.lower() not in have and p.text(pid):
            head += _field(field, _ids(p.text(pid)))

    # body
    alternatives = []
    text = p.text(BODY)
    html = p.raw(HTML)
    if text:
        alternatives.append(_text_part(b"plain", text))
    if html:
        hs = p.streams[HTML][0]
        html_text = html.decode("utf-16-le", "replace") if hs == PT_UNICODE else decode(html.rstrip(b"\x00"),
                                                                                         p.codepage)
        alternatives.append(_text_part(b"html", html_text.split("\x00", 1)[0]))
    if not alternatives:
        rtf = p.binary(RTF_COMPRESSED)
        if rtf:
            try:
                alternatives.append(b"Content-Type: text/rtf" + EOL + b"Content-Transfer-Encoding: base64" + EOL +
                                    EOL + _b64(decompress_rtf(rtf)))
            except MsgError:
                notes.append("RTF body unreadable")
    if not alternatives:
        alternatives.append(_text_part(b"plain", ""))
    body = alternatives[0] if len(alternatives) == 1 else _multipart("alternative", alternatives)

    # attachments
    parts = []
    kids = cf.children(root)
    ole = 0
    for name in sorted(n for n in kids if n.startswith("__attach_version1.0_#")):
        a = Props(cf, kids[name], 8, p.codepage)
        method = a.int(ATTACH_METHOD) or 1
        filename = a.text(ATTACH_LONG_FILENAME) or a.text(ATTACH_FILENAME) or a.text(DISPLAY_NAME)
        sub = a.storage(ATTACH_DATA)
        if sub is not None and method == METHOD_EMBEDDED:
            inner = _convert(cf, sub, 24, depth + 1)
            notes += inner.notes
            parts.append(_message_part(filename and filename + ".eml", inner.data))
        elif sub is not None or method == METHOD_OLE:
            ole += 1
        else:
            data = a.binary(ATTACH_DATA)
            if data is None:
                continue        # a link to a file elsewhere: nothing to keep
            parts.append(_attachment_part(filename, a.text(ATTACH_MIME), data, a.text(ATTACH_CONTENT_ID)))
    if ole:
        notes.append("%d embedded OLE object%s kept only in the .msg" % (ole, "" if ole == 1 else "s"))
    if notes:
        head += _field("X-Bitacora-Not-Converted", [n.encode("ascii") for n in notes[:1]] +
                       [b"; " + n.encode("ascii") for n in notes[1:]])
    signed = _signed_body(p, cf, kids)
    if signed is not None:
        body = signed           # an S/MIME signed mail: Outlook kept its whole MIME body as the one attachment
    elif parts:
        body = _multipart("mixed", [body] + parts)
    msg = head + b"MIME-Version: 1.0" + EOL + body
    flags = p.int(MESSAGE_FLAGS)
    env = (received or when).timestamp() if (received or when) else None
    return Converted(msg, env, "msg:%d" % flags if flags is not None else "", notes)
