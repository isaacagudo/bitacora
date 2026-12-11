"""The one module that talks to a language model (ADR 0006), and the only one with an HTTP client.

It talks to one endpoint the owner configures: Ollama's API (default http://127.0.0.1:11434) or any
OpenAI-compatible server (vLLM, llama.cpp server, LocalAI, LM Studio...). A host other than this machine is
refused unless the owner named that host with `bitacora model --allow-remote`, so nothing leaves the
machine by accident. It sends only what a request needs (texts to embed, or a question with the excerpts
of the messages found for it) and nothing else; it keeps no logs. An API key, if a server needs one, is read
from the BITACORA_MODEL_KEY environment variable and never stored.
"""

import http.client
import ipaddress
import json
import os
import re
import urllib.parse

DEFAULTS = {
    "endpoint": "http://127.0.0.1:11434",
    "api": "ollama",                      # ollama | openai
    "embed": "qwen3-embedding:0.6b",      # Apache 2.0, multilingual, 1024 dimensions
    "chat": "qwen3.5:9b",                 # Apache 2.0, multilingual; larger on a GPU server
    "allow_remote": "",                   # a host name the owner allowed explicitly
    "timeout": "600",
}
LOOPBACK_NAMES = {"localhost", "localhost.localdomain"}
THINK_RE = re.compile(r"<think>.*?</think>\s*", re.S)


class ModelError(Exception):
    pass


def config(con):
    cfg = dict(DEFAULTS)
    for k in DEFAULTS:
        row = con.execute("SELECT value FROM meta WHERE key=?", ("model." + k,)).fetchone()
        if row and row[0] is not None:
            cfg[k] = row[0]
    return cfg


def set_config(con, **values):
    for k, v in values.items():
        if k not in DEFAULTS:
            raise ValueError(k)
        con.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    ("model." + k, str(v)))
    con.commit()


def is_loopback(host):
    if host.lower() in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


class Client:
    def __init__(self, cfg):
        self.cfg = cfg
        u = urllib.parse.urlsplit(cfg["endpoint"])
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ModelError("endpoint must be http(s)://host:port, not %r" % cfg["endpoint"])
        if not is_loopback(u.hostname) and u.hostname != cfg.get("allow_remote"):
            raise ModelError("%s is not this machine. To use it, allow it explicitly: bitacora model --endpoint %s "
                             "--allow-remote %s" % (u.hostname, cfg["endpoint"], u.hostname))
        self.scheme, self.host, self.port = u.scheme, u.hostname, u.port
        self.base = u.path.rstrip("/")
        self.api = cfg["api"]
        self.timeout = float(cfg.get("timeout") or 600)

    def _post(self, path, body):
        conn_cls = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(self.host, self.port, timeout=self.timeout)
        headers = {"Content-Type": "application/json"}
        key = os.environ.get("BITACORA_MODEL_KEY")
        if key:
            headers["Authorization"] = "Bearer " + key
        try:
            conn.request("POST", self.base + path, json.dumps(body).encode("utf-8"), headers)
            r = conn.getresponse()
            data = r.read()
        except OSError as err:
            raise ModelError("cannot reach the model at %s: %s (is it running?)" % (self.cfg["endpoint"], err))
        finally:
            conn.close()
        if r.status != 200:
            raise ModelError("model server answered %d: %s" % (r.status, data[:300].decode("utf-8", "replace")))
        return json.loads(data)

    def embed(self, texts):
        """One vector per text."""
        if self.api == "ollama":
            res = self._post("/api/embed", {"model": self.cfg["embed"], "input": texts, "truncate": True})
            return res["embeddings"]
        res = self._post("/v1/embeddings", {"model": self.cfg["embed"], "input": texts})
        return [d["embedding"] for d in sorted(res["data"], key=lambda d: d.get("index", 0))]

    def chat(self, messages, temperature=0.2):
        """The assistant's answer to a list of {role, content} messages."""
        if self.api == "ollama":
            res = self._post("/api/chat", {"model": self.cfg["chat"], "messages": messages, "stream": False,
                                           "options": {"temperature": temperature, "num_ctx": 16384}})
            text = res["message"]["content"]
        else:
            res = self._post("/v1/chat/completions", {"model": self.cfg["chat"], "messages": messages,
                                                      "temperature": temperature})
            text = res["choices"][0]["message"]["content"]
        return THINK_RE.sub("", text or "").strip()


def client(con):
    return Client(config(con))
