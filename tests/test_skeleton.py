import base64

from bitacora import readers, skeleton
from bitacora.message import blake, parse


def _all_messages(tree):
    out = []
    for p in ("/copy1/Mail/Local Folders/Inbox", "/copy2/Mail/Local Folders/Inbox", "/big/big.mbox"):
        with open(tree + p, "rb") as f:
            out += [m.data for m in readers.read_mbox(f)]
    return out


def test_split_rebuild_is_byte_exact(tree):
    for raw in _all_messages(tree):
        skel, blobs = skeleton.split(raw)
        assert skeleton.rebuild(skel, blobs.get) == raw
        for h in skeleton.blob_refs(skel):
            assert blake(blobs[h]) == h


def test_attachment_hash_is_the_decoded_content(tree):
    for raw in _all_messages(tree):
        _, blobs = skeleton.split(raw)
        att = {a["hash"] for a in parse(raw)["attachments"]}
        assert set(blobs) <= att


def test_same_attachment_one_blob_across_copies_and_line_endings(tree):
    seen = {}
    for raw in _all_messages(tree):
        _, blobs = skeleton.split(raw)
        for h in blobs:
            seen[h] = seen.get(h, 0) + 1
    assert sorted(seen.values()) == [2, 2, 3]   # J and K in both Inbox copies (LF, CRLF); the PDF three times


def test_odd_encoding_kept_inside(tree):
    data = bytes(range(256)) * 20
    b64 = base64.b64encode(data).decode()
    body = "\n".join(b64[i:i + 50] + ("  " if i == 100 else "") for i in range(0, len(b64), 50))
    raw = ("From: a@example.org\nMIME-Version: 1.0\nContent-Type: multipart/mixed; boundary=X\n\n--X\n"
           "Content-Type: application/octet-stream\nContent-Transfer-Encoding: base64\n\n%s\n--X--\n" % body).encode()
    skel, blobs = skeleton.split(raw)
    assert skeleton.rebuild(skel, blobs.get) == raw
    assert not blobs                             # trailing spaces inside: cannot be re-encoded the same, so kept


def test_message_carrying_a_marker_is_kept_whole():
    raw = b"From: a@example.org\n\n" + skeleton.MARK_OPEN + b"x" * 40 + b" 76 lf " + skeleton.MARK_CLOSE + b"\n"
    assert skeleton.split(raw) == (raw, {})


def test_missing_blob():
    raw = b"From: a@example.org\nContent-Type: multipart/mixed; boundary=X\n\n--X\nContent-Type: image/png\n" \
          b"Content-Transfer-Encoding: base64\nContent-Disposition: attachment; filename=a.png\n\n" + \
          base64.encodebytes(b"\x89PNG" + bytes(4000)) + b"--X--\n"
    skel, blobs = skeleton.split(raw)
    assert len(blobs) == 1
    out = skeleton.rebuild(skel, lambda h: None, missing=lambda h: b"[removed %s]\n" % h.encode())
    assert b"[removed " in out and len(out) < len(raw)
