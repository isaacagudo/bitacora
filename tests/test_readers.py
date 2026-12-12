import io

from bitacora import readers
from bitacora.message import parse


def test_mbox_separator_trap_and_count(tree):
    with open(tree + "/copy1/Mail/Local Folders/Inbox", "rb") as f:
        msgs = list(readers.read_mbox(f))
    assert len(msgs) == 12            # the unquoted "From " line in I does not split it
    trap = [m for m in msgs if b"Trampa del separador" in m.data][0]
    assert b"From the start this body" in trap.data and b"Y sigue el mismo mensaje" in trap.data
    assert all(m.envelope is not None for m in msgs)


def test_thunderbird_expunged_is_deleted(tree):
    with open(tree + "/copy1/Mail/Local Folders/Inbox", "rb") as f:
        recs = [parse(m.data) for m in readers.read_mbox(f)]
    deleted = [r["subject"] for r in recs if r["deleted"]]
    assert deleted == ["Aviso borrado"]


def test_crlf_mbox(tree):
    with open(tree + "/copy2/Mail/Local Folders/Inbox", "rb") as f:
        msgs = list(readers.read_mbox(f))
    assert len(msgs) == 5
    assert all(m.data.endswith(b"\r\n") and not m.data.endswith(b"\r\n\r\n") for m in msgs)


def test_mbox_from_stream_without_seek():
    data = b"From - Mon Jan 12 10:00:00 2004\nFrom: a@example.org\n\nuno\n\nFrom - x\nFrom: b@example.org\n\ndos\n"

    class OnlyRead:
        def __init__(self, b):
            self.b = io.BytesIO(b)

        def read(self, n=-1):
            return self.b.read(7 if n < 0 else min(n, 7))

    msgs = list(readers.read_mbox(OnlyRead(data)))
    assert [m.data for m in msgs] == [b"From: a@example.org\n\nuno\n", b"From: b@example.org\n\ndos\n"]
    assert msgs[1].locator == "@%d" % data.index(b"From - x")


def test_emlx_flags_and_body(tree):
    with open(tree + "/apple/INBOX.mbox/Messages/3.emlx", "rb") as f:
        m = readers.read_emlx("3.emlx", f.read())
    assert m.deleted and m.data.startswith(b"Received:") and not m.truncated
    assert m.envelope == 1047632405


def test_maildir_flags(tree):
    m = readers.read_maildir_file("cur/1073728800.M1P1.host:2,ST", b"From: a@example.org\n\nx\n")
    assert m.deleted and m.flags == "ST" and m.envelope == 1073728800
    assert readers.is_maildir_name("1073728801.M2P1.host")
