import http.client
import json
import threading

import pytest

from bitacora import importer, labels, search, space, web


def subjects(a, q, **kw):
    return [r["subject"] for r in search.search(a.con, q, **kw)]


def test_size_filters_and_order(archive):
    assert search._size_bound("5M", ">=") == (">=", 5 * 1024 ** 2)
    assert search._size_bound("<1,5k", ">=") == ("<", 1536)
    with pytest.raises(ValueError):
        search._size_bound("big", ">=")
    big = subjects(archive, "size:>1M", order="oldest")
    assert big == ["Mismo PDF 0", "Mismo PDF 1", "Mismo PDF 2"]
    assert set(subjects(archive, "attachment:>3k")) == set(big) | {"Fotos del viaje", "La foto de la playa"}
    assert not set(big) & set(subjects(archive, "smaller:100k"))
    rows = search.search(archive.con, "", order="largest", limit=4)
    assert rows[0]["size"] >= rows[-1]["size"] > 0 and rows[0]["subject"].startswith("Mismo PDF")


def test_folder_labels_keep_their_parents():
    cases = [("/x/Local Folders/Inbox.sbd/Trabajo.sbd/Proyecto", "", "mbox", "Inbox/Trabajo/Proyecto"),
             ("/x/Local Folders/Inbox", "", "mbox", "Inbox"),
             ("/a/Mailboxes/Trabajo.mbox/Proyecto.mbox", "", "emlx", "Trabajo/Proyecto"),
             ("/m/.Trabajo.Proyecto", "", "maildir", "Trabajo/Proyecto"), ("/m", "", "maildir", "Inbox"),
             ("z.zip", "backup/Mail/Archivo", "mbox", "Archivo"), ("/e/In.mbx", "", "mbox", "In")]
    for path, inner, fmt, want in cases:
        assert importer.Spec(path, inner, fmt).folder() == want


def test_own_labels_like_gmail(archive):
    cena = [r["hash"] for r in search.search(archive.con, "subject:cena")]
    pdfs = [r["hash"] for r in search.search(archive.con, "has:pdf")]
    assert labels.add(archive.con, " Viajes // 2004 ", cena) == 2
    assert labels.add(archive.con, "viajes/playa", pdfs[:1]) == 1          # spelled like the existing parent
    assert labels.add(archive.con, "Importante", cena[:1]) == 1             # several labels on one message
    assert labels.of_message(archive.con, cena[0])["own"] == ["Importante", "Viajes/2004"]
    assert len(subjects(archive, "label:viajes")) == 3                      # the label and those inside it
    assert len(subjects(archive, 'label:"Viajes/2004"')) == 2
    assert labels.rename(archive.con, "Viajes", "Vacaciones") == 3
    assert subjects(archive, "label:viajes") == [] and len(subjects(archive, "label:vacaciones")) == 3
    assert labels.remove(archive.con, "vacaciones/2004", cena) == 2
    own = {e["label"]: e for e in labels.all_labels(archive.con) if e["kind"] == "own"}
    assert set(own) == {"Importante", "Vacaciones", "Vacaciones/playa"} and own["Vacaciones"]["n"] == 1
    with pytest.raises(ValueError):
        labels.add(archive.con, " / ", cena)


def test_folder_labels_count_merged_copies(archive):
    folders = {e["label"].lower(): e for e in labels.all_labels(archive.con) if e["kind"] == "folder"}
    assert folders["inbox"]["n"] == 12 and "damaged" in folders          # Inbox and Apple Mail's INBOX together
    assert subjects(archive, "label:damaged") == ["Cena del viernes"]       # its damaged copy was merged
    assert subjects(archive, "label:inbox is:deleted") == ["Aviso borrado"]


def test_space_report(archive):
    r = space.report(archive)
    t = r["totals"]
    assert t["messages"] == 16 and t["distinct_attachments"] == 3
    assert r["largest_attachments"][0]["kind"] == "pdf" and r["largest_attachments"][0]["messages"] == 3
    assert r["repeated_attachments"][0]["saved"] == 2 * r["largest_attachments"][0]["size"]
    assert r["senders"][0]["address"] == "ana@example.org"
    assert sum(y["n"] for y in r["years"]) == 16
    assert space.human(1536) == "1.5 kB" and space.human(10) == "10 B"


@pytest.fixture
def server(archive):
    archive.con.commit()
    httpd = web.http.server.ThreadingHTTPServer((web.HOST, 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = web.make_handler(archive.path, port, "tok")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield port
    httpd.shutdown()
    httpd.server_close()


def post(port, body, **headers):
    h = {"Host": "127.0.0.1:%d" % port, "Cookie": "bitacora=tok", "Content-Type": "application/json",
         "X-Bitacora": "1"}
    h.update({k.replace("_", "-"): v for k, v in headers.items() if v is not None})
    for k in [k for k, v in headers.items() if v is None]:
        h.pop(k.replace("_", "-"), None)
    c = http.client.HTTPConnection(web.HOST, port, timeout=10)
    c.request("POST", "/api/labels", json.dumps(body), h)
    r = c.getresponse()
    return r.status, json.loads(r.read())


def test_web_labels(server, archive):
    assert post(server, {"add": ["X"], "query": "has:pdf"}, X_Bitacora=None)[0] == 403
    assert post(server, {"add": ["X"], "query": "has:pdf"}, Origin="http://evil.example")[0] == 403
    assert post(server, {"add": ["X"], "query": "has:pdf"}, Cookie=None)[0] == 403
    status, res = post(server, {"add": ["Informes/PDF"], "query": "has:pdf"}, Origin="http://127.0.0.1:%d" % server)
    assert status == 200 and res == {"messages": 3, "added": 3, "removed": 0}
    status, res = post(server, {"remove": ["informes/pdf"], "hashes": [search.search(archive.con, "has:pdf")[0]
                                                                         ["hash"]]})
    assert res["removed"] == 1
    assert len(subjects(archive, "label:informes")) == 2
    assert post(server, {"add": [""], "query": "has:pdf"})[0] == 400
