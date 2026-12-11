import sqlite3

import pytest
from conftest import make_archive

from bitacora import search
from bitacora.store import SCHEMA_VERSION, Archive


@pytest.fixture
def indexed(archive):
    search.index(archive)
    return archive


def subjects(a, q, **kw):
    return [r["subject"] for r in search.search(a.con, q, **kw)]


def test_words_ignore_accents_and_match_longer_words(indexed):
    assert subjects(indexed, "reunion manana") == ["Reunión de mañana"]
    assert subjects(indexed, "camion") == ["Cena del viernes"]          # "camión-bar" in the text
    assert "La foto de la playa" in subjects(indexed, "foto")             # and "Fotos del viaje"
    assert set(subjects(indexed, "foto")) >= {"La foto de la playa", "Fotos del viaje"}


def test_phrase_negation_and_fields(indexed):
    assert subjects(indexed, '"nada que ver"') == ["Ofertas de verano"]
    assert "Ofertas de verano" not in subjects(indexed, "cena -ofertas")
    assert subjects(indexed, "subject:cena", order="oldest") == ["Cena del viernes", "Re: Cena del viernes"]
    assert subjects(indexed, "from:josé") == subjects(indexed, "from:jose") == ["Reunión de mañana"]


def test_filters(indexed):
    assert subjects(indexed, "has:zip") == ["Fotos del viaje"]
    assert subjects(indexed, "file:playa", order="oldest") == ["Fotos del viaje", "La foto de la playa"]
    assert subjects(indexed, "list:ofertas") == ["Ofertas de verano"]
    assert subjects(indexed, "year:1999") == ["Feliz 2000"]
    assert subjects(indexed, "is:deleted") == ["Aviso borrado"]
    assert "Reloj mal" in subjects(indexed, "is:doubtful-date")
    assert subjects(indexed, "after:2004-01-12 has:pdf", order="oldest") == ["Mismo PDF 0", "Mismo PDF 1",
                                                                              "Mismo PDF 2"]
    assert len(subjects(indexed, "in:Inbox")) >= 10
    with pytest.raises(ValueError):
        search.search(indexed.con, "is:nonsense")


def test_who_first_wrote_about(indexed):
    rows = search.search(indexed.con, "cena", order="oldest")
    assert rows[0]["subject"] == "Cena del viernes" and rows[0]["sender"] == "ana@example.org"


def test_thread_query(indexed):
    h = search.search(indexed.con, "subject:cena", order="oldest")[0]["hash"]
    assert subjects(indexed, "thread:%s" % h[:10], order="oldest") == ["Cena del viernes", "Re: Cena del viernes"]


def test_count_matches_search(indexed):
    for q in ("", "cena", "has:attachment", "-cena year:2003"):
        assert search.count(indexed.con, q) == len(search.search(indexed.con, q, limit=1000))


def test_people_and_lists(indexed):
    assert search.owner_addresses(indexed.con) == ["isaac@example.net"]
    ppl = {p["address"]: p for p in search.people(indexed.con)}
    assert "isaac@example.net" not in ppl
    ana = ppl["ana@example.org"]
    assert ana["name"] == "Ana Garcia" and ana["first"].startswith("2003-03-14") and ana["n_to"] == 1
    assert [p["address"] for p in search.people(indexed.con, "muñ")] == ["jose@example.org"]
    assert search.lists(indexed.con)[0]["list_id"] == "ofertas.lists.example.com"


def test_owner_can_be_set(indexed):
    indexed.set_meta("owner", "ana@example.org")
    search.refresh_people(indexed.con)
    assert "ana@example.org" not in {p["address"] for p in search.people(indexed.con)}


def test_index_is_incremental(tmp_path, tree):
    a = make_archive(tmp_path / "a", tree + "/copy1")
    assert a.con.execute("SELECT count(*) FROM search_ids").fetchone()[0] == 12
    a.con.execute("DELETE FROM search_fts")
    a.con.execute("DELETE FROM search_ids")
    assert search.index(a) == 12
    assert search.index(a) == 0
    a.close()


def test_schema_1_archive_gains_the_new_tables(tmp_path, tree):
    a = make_archive(tmp_path / "a", tree + "/big")
    a.con.execute("DROP TABLE search_fts")
    a.con.execute("DROP TABLE search_ids")
    a.con.execute("DROP TABLE people")
    a.con.execute("DROP TABLE lists")
    a.set_meta("schema_version", 1)
    a.close()
    b = Archive(str(tmp_path / "a"))
    assert b.get_meta("schema_version") == str(SCHEMA_VERSION)
    assert search.index(b) == 3              # the index was dropped with the old schema
    b.close()
    ro = Archive.read_only(str(tmp_path / "a"))
    with pytest.raises(sqlite3.OperationalError):
        ro.con.execute("DELETE FROM messages")
    ro.close()
