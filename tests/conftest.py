import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

import mailgen  # noqa: E402

from bitacora import analyze, importer, search  # noqa: E402
from bitacora.store import Archive  # noqa: E402


@pytest.fixture(scope="session")
def tree(tmp_path_factory):
    return mailgen.build(str(tmp_path_factory.mktemp("mail")))


def snapshot(root):
    """Every file under root with its bytes and modification time."""
    out = {}
    for d, _, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            with open(p, "rb") as fh:
                out[p] = (fh.read(), os.stat(p).st_mtime_ns)
    return out


def make_archive(path, *sources, quiet=True):
    a = Archive(str(path), create=True)
    importer.import_sources(a, importer.find_sources([str(s) for s in sources]), quiet=quiet)
    analyze.analyze(a.con)
    search.index(a)
    a.con.commit()
    return a


@pytest.fixture
def archive(tmp_path, tree):
    a = make_archive(tmp_path / "archive", tree)
    yield a
    a.close()


def by_subject(a, subject, hidden=0):
    row = a.con.execute("SELECT * FROM messages WHERE subject=? AND hidden=?", (subject, hidden)).fetchone()
    assert row is not None, subject
    cols = [c[0] for c in a.con.execute("SELECT * FROM messages LIMIT 0").description]
    return dict(zip(cols, row))
