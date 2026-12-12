"""The text of an attachment, and a summary of it by the local model (ADR 0008).

Used to replace a removed attachment with something readable and searchable. Standard library only: plain text,
HTML, office files (docx, xlsx, pptx, odt, ods, odp: XML inside a zip, read with regular expressions so no XML
entity is ever expanded), forwarded messages and lists of files in zips. PDFs are read by `pdftotext` (poppler)
when it is installed, a local program run with no network and a time limit; otherwise by a basic reader that
finds the text of simple PDFs. Images, audio and video have no text: their replacement says what they were.
"""

import html
import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
import zlib

MAX_TEXT = 200_000              # characters kept of an extract
MAX_MEMBER = 64 * 1024 * 1024   # bytes read of one file inside an office zip (against zip bombs)
SUMMARY_INPUT = 24_000          # characters of the extract the model reads

TEXT_EXT = {"txt", "text", "csv", "tsv", "md", "log", "ini", "json", "xml", "vcf", "ics", "tex", "py", "c", "h",
            "java", "js", "sql", "yaml", "yml"}
OFFICE = {
    "docx": (r"word/(document|footnotes|endnotes)\d*\.xml$", "w:t", "w:p"),
    "docm": (r"word/(document|footnotes|endnotes)\d*\.xml$", "w:t", "w:p"),
    "pptx": (r"ppt/slides/slide\d+\.xml$", "a:t", "a:p"),
    "xlsx": (r"xl/sharedStrings\.xml$", "t", "si"),
    "odt": (r"content\.xml$", None, "text:p|text:h"),
    "ods": (r"content\.xml$", None, "text:p"),
    "odp": (r"content\.xml$", None, "text:p"),
}


def _decode(data):
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", "replace")


def _clip(text):
    text = re.sub(r"[ \t]+\n", "\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:MAX_TEXT]


def _read_member(z, info):
    with z.open(info) as f:
        return f.read(MAX_MEMBER)


def _xml_text(xml, text_tag, para_tag):
    """Text of an office XML part: the content of text_tag elements (or all text), a line per para_tag."""
    xml = re.sub(r"<(%s)[ >/]" % para_tag, lambda m: "\n" + m.group(0), xml)
    xml = re.sub(r"<(w:tab|text:tab|w:br|text:line-break)\b[^>]*/?>", " ", xml)
    if text_tag:
        bits = re.findall(r"<%s(?:\s[^>]*)?>([^<]*)</%s>|(\n)" % (text_tag, text_tag), xml)
        text = "".join(t or nl for t, nl in bits)
    else:
        text = re.sub(r"<[^>]+>", "", xml)
    return html.unescape(text)


def _office(data, ext):
    pattern, text_tag, para_tag = OFFICE[ext]
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = sorted((i for i in z.infolist() if re.search(pattern, i.filename)),
                       key=lambda i: [int(n) if n.isdigit() else n for n in re.split(r"(\d+)", i.filename)])
        for info in names:
            out.append(_xml_text(_decode(_read_member(z, info)), text_tag, para_tag))
    return "\n\n".join(out)


def _office_ext(data):
    """docx, xlsx, pptx or an OpenDocument type, from the files inside a zip; None for another zip."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = set(z.namelist())
            if "mimetype" in names:
                mt = _read_member(z, z.getinfo("mimetype"))[:100].decode("ascii", "replace")
                for ext in ("odt", "ods", "odp"):
                    if mt.endswith({"odt": "text", "ods": "spreadsheet", "odp": "presentation"}[ext]):
                        return ext
            if "word/document.xml" in names:
                return "docx"
            if "xl/workbook.xml" in names:
                return "xlsx"
            if any(n.startswith("ppt/slides/") for n in names):
                return "pptx"
    except (zipfile.BadZipFile, OSError, KeyError, RuntimeError):
        return None
    return None


# ---------------------------------------------------------------- PDF
PDF_STREAM_RE = re.compile(rb"<<(.{0,2000}?)>>\s*stream\r?\n", re.S)
PDF_STRING_RE = re.compile(rb"\((?:\\.|[^\\)])*\)\s*'|\((?:\\.|[^\\)])*\)\s*Tj|\[(?:[^\]]*)\]\s*TJ|T\*|ET|Td|TD",
                           re.S)
PDF_ESC = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f", b"(": b"(", b")": b")", b"\\": b"\\"}


def _pdf_string(s):
    out, i = bytearray(), 0
    while i < len(s):
        c = s[i:i + 1]
        if c == b"\\" and i + 1 < len(s):
            n = s[i + 1:i + 2]
            if n in PDF_ESC:
                out += PDF_ESC[n]
                i += 2
                continue
            m = re.match(rb"[0-7]{1,3}", s[i + 1:i + 4])
            if m:
                out.append(int(m.group(0), 8) & 0xFF)
                i += 1 + len(m.group(0))
                continue
            i += 1
            continue
        out += c
        i += 1
    if out.startswith(b"\xfe\xff"):
        return out[2:].decode("utf-16-be", "replace")
    return out.decode("latin-1")


def _pdf_basic(data):
    """Text shown with Tj, TJ and ' in the content streams of a simple PDF (no font maps, no layout)."""
    lines, cur = [], []
    for m in PDF_STREAM_RE.finditer(data):
        start = m.end()
        end = data.find(b"endstream", start)
        if end < 0:
            continue
        stream = data[start:end]
        if b"FlateDecode" in m.group(1):
            try:
                stream = zlib.decompressobj().decompress(stream, MAX_MEMBER)
            except zlib.error:
                continue
        elif b"/Filter" in m.group(1):
            continue
        if b"BT" not in stream:
            continue
        for t in PDF_STRING_RE.finditer(stream):
            tok = t.group(0)
            if tok in (b"T*", b"ET", b"Td", b"TD"):
                if cur:
                    lines.append("".join(cur))
                    cur = []
            elif tok.endswith(b"TJ"):
                cur.extend(_pdf_string(x[1:-1]) for x in re.findall(rb"\((?:\\.|[^\\)])*\)", tok, re.S))
            else:
                cur.append(_pdf_string(tok[1:tok.rindex(b")")]))
    if cur:
        lines.append("".join(cur))
    return "\n".join(ln for ln in lines if ln.strip())


def _pdftotext(data):
    exe = shutil.which("pdftotext")
    if not exe:
        return None
    with tempfile.TemporaryDirectory(prefix="bitacora-pdf-") as d:
        path = os.path.join(d, "a.pdf")
        with open(path, "wb") as f:
            f.write(data)
        try:
            r = subprocess.run([exe, "-q", "-enc", "UTF-8", path, "-"], capture_output=True, timeout=120,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return None
    if r.returncode != 0:
        return None
    return r.stdout.decode("utf-8", "replace")


# ---------------------------------------------------------------- entry points
def text_of(data, kind=None, filename=None, mime=None, members=None):
    """(text, method) of an attachment; text is "" when it has none that can be read here."""
    ext = os.path.splitext((filename or "").lower())[1].lstrip(".")
    mime = (mime or "").lower()
    try:
        if kind == "message" or ext == "eml" or mime == "message/rfc822":
            from . import view
            msg = view.parse_raw(data)
            head = "\n".join("%s: %s" % (k, view.decode_header(msg.get(k))) for k in ("From", "To", "Date", "Subject")
                             if msg.get(k))
            return _clip(head + "\n\n" + view.body_text(msg)), "message"
        if kind == "pdf" or ext == "pdf":
            got = _pdftotext(data)
            if got is not None and got.strip():
                return _clip(got), "pdftotext"
            return _clip(_pdf_basic(data)), "pdf-basic"
        if kind == "zip" or ext in OFFICE:
            office = ext if ext in OFFICE else _office_ext(data)
            if office:
                return _clip(_office(data, office)), office
            if members:
                return _clip("Files inside:\n" + "\n".join(members)), "zip-list"
            return "", "zip"
        if mime == "text/html" or ext in ("html", "htm"):
            from .view import html_to_text
            return _clip(html_to_text(_decode(data))), "html"
        if mime.startswith("text/") or ext in TEXT_EXT:
            return _clip(_decode(data)), "text"
        if ext == "rtf" or kind == "rtf":
            text = re.sub(r"\\'([0-9a-f]{2})", lambda m: bytes([int(m.group(1), 16)]).decode("cp1252"), _decode(data))
            text = re.sub(r"\\par[d]?\b", "\n", text)
            text = re.sub(r"\\[a-z]+-?\d* ?|[{}]", "", text)
            return _clip(text), "rtf"
    except (zipfile.BadZipFile, OSError, ValueError, KeyError, RuntimeError, zlib.error):
        return "", "unreadable"
    return "", "none"


SUMMARY_SYSTEM = (
    "You summarise an attachment of an old e-mail for the person who received it, so the file can be deleted and "
    "the summary kept in its place. Write in the language of the document. Keep names, dates, places, amounts, "
    "reference numbers and decisions. At most 10 sentences, plain text, no preamble.")


def summarize(client, text, filename=None, subject=None):
    """A short summary of an extract by the local model (model.Client); "" if there is no text."""
    if not text.strip():
        return ""
    head = "File: %s\nE-mail subject: %s\n\n" % (filename or "-", subject or "-")
    return client.chat([{"role": "system", "content": SUMMARY_SYSTEM},
                        {"role": "user", "content": head + text[:SUMMARY_INPUT]}])
