import json

import pytest
from fakemodel import Fake

from bitacora import history, meaning, model, search


@pytest.fixture
def fake():
    f = Fake()
    yield f
    f.close()


@pytest.fixture
def ready(archive, fake):
    search.index(archive)
    model.set_config(archive.con, endpoint=fake.url)
    meaning.embed_all(archive)
    return archive


def test_recently_opened_rank_first_among_equals(archive):
    search.index(archive)
    rows = search.search(archive.con, "ana")
    target = rows[-1]["hash"]
    history.record(archive.con, target, "test")
    rows = search.search(archive.con, "ana")
    assert rows[0]["hash"] == target and rows[0]["last_seen"]
    assert [r["hash"] for r in search.search(archive.con, "is:seen", order="seen")] == [target]
    assert history.clear(archive.con) == 1
    assert search.search(archive.con, "is:seen") == []


def test_no_message_with_all_words_shows_those_with_some(archive):
    search.index(archive)
    res = search.find(archive.con, "cena factura")
    assert res["relaxed"] and {"Cena del viernes", "Factura de abril"} <= {r["subject"] for r in res["rows"]}
    assert not search.find(archive.con, "cena viernes")["relaxed"]


def test_split_filters():
    assert search.split_filters('fotos playa from:ana year:2004 "en la"') == ("fotos playa en la",
                                                                               "from:ana year:2004")


def test_embed_is_resumable_and_search_by_meaning(ready):
    assert meaning.embed_all(ready) == 0
    rows = meaning.find_by_meaning(ready, "foto playa")
    assert rows[0]["subject"] in ("La foto de la playa", "Fotos del viaje")
    only_2003 = meaning.find_by_meaning(ready, "foto playa", filters="year:2003")
    assert only_2003 and all(r["date"].startswith("2003") for r in only_2003)


def test_pure_python_vectors_give_the_same_order(ready, monkeypatch):
    with_np = [h for h, _ in meaning.nearest(ready, "cena viernes", 5)]
    monkeypatch.setattr(meaning, "np", None)
    assert [h for h, _ in meaning.nearest(ready, "cena viernes", 5)] == with_np
    assert meaning.build_topics(ready, k=3) == 3


def test_ask_cites_messages_and_sends_only_excerpts(ready, fake):
    res = meaning.ask(ready, "¿Quién me invitó a cenar el viernes?")
    assert "<think>" not in res["answer"] and "[1]" in res["answer"]
    assert res["sources"][0]["cited"] and res["sources"][0]["subject"] == "Cena del viernes"
    prompt = fake.prompts[-1]
    assert prompt.count("\n[") <= 12 and "X-Mozilla-Status" not in prompt and "Received:" not in prompt
    assert meaning.past_questions(ready.con)[0]["question"].startswith("¿Quién")


def test_topics(ready):
    n = meaning.build_topics(ready, k=4, name_with_model=True)
    ts = meaning.topics(ready.con)
    assert n == 4 and sum(t["n"] for t in ts) == 16 and ts[0]["label"] == "Tema de prueba"
    assert search.count(ready.con, "topic:%d" % ts[0]["id"]) == ts[0]["n"]


def test_openai_compatible_api(archive, fake):
    model.set_config(archive.con, endpoint=fake.url + "/", api="openai")
    c = model.client(archive.con)
    assert len(c.embed(["a", "b"])) == 2
    assert "[1]" in c.chat([{"role": "user", "content": "[1]\nSubject: x\n"}])


def test_unreachable_model_says_so(archive):
    model.set_config(archive.con, endpoint="http://127.0.0.1:9")
    with pytest.raises(model.ModelError, match="cannot reach"):
        meaning.embed_all(archive)


def test_web_ask_and_meaning(ready, fake):
    import threading

    from bitacora import web
    ready.con.commit()
    httpd = web.http.server.ThreadingHTTPServer((web.HOST, 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = web.make_handler(ready.path, port, None)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        import http.client
        c = http.client.HTTPConnection(web.HOST, port, timeout=10)
        c.request("GET", "/api/ask?q=cena%20viernes", headers={"Host": "127.0.0.1:%d" % port})
        res = json.loads(c.getresponse().read())
        assert "[1]" in res["answer"]
        c.request("GET", "/api/search?q=foto%20year:2004&order=meaning", headers={"Host": "127.0.0.1:%d" % port})
        res = json.loads(c.getresponse().read())
        assert res["rows"] and all(r["date"].startswith("2004") for r in res["rows"])
        h = res["rows"][0]["hash"]
        c.request("GET", "/api/message/" + h, headers={"Host": "127.0.0.1:%d" % port})
        c.getresponse().read()
        c.request("GET", "/api/search?q=is:seen", headers={"Host": "127.0.0.1:%d" % port})
        assert [r["hash"] for r in json.loads(c.getresponse().read())["rows"]] == [h]
    finally:
        httpd.shutdown()
        httpd.server_close()
