"""A stand-in for a local model server (Ollama and OpenAI-compatible APIs), for tests only.

Embeddings are bags of word prefixes hashed into 64 dimensions, so texts sharing words are close. The chat
answer quotes the subject of the first message it was given and cites it, and records the prompts it got.
"""

import hashlib
import http.server
import json
import re
import threading

DIM = 64


def vector(text):
    v = [0.0] * DIM
    for w in re.findall(r"\w{3,}", text.lower()):
        w = w[:5]
        v[int(hashlib.md5(w.encode()).hexdigest(), 16) % DIM] += 1.0
    return v


class Fake:
    def __init__(self):
        self.prompts = []
        handler = self._handler()
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def answer(self, messages):
        user = messages[-1]["content"]
        self.prompts.append(user)
        if "short name" in user:
            return "Tema de prueba"
        if user.startswith("File: "):
            return "<think>leo</think>Resumen de prueba: %s" % user.split("\n", 1)[0][6:]
        m = re.search(r"\[1\]\nSubject: (.*)", user)
        return "<think>hmm</think>Según el mensaje «%s» [1]." % (m.group(1) if m else "?")

    def _handler(self):
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/embed":
                    out = {"embeddings": [vector(t) for t in body["input"]]}
                elif self.path == "/v1/embeddings":
                    out = {"data": [{"index": i, "embedding": vector(t)} for i, t in enumerate(body["input"])]}
                elif self.path == "/api/chat":
                    out = {"message": {"role": "assistant", "content": fake.answer(body["messages"])}}
                elif self.path == "/v1/chat/completions":
                    out = {"choices": [{"message": {"role": "assistant", "content": fake.answer(body["messages"])}}]}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        return H


if __name__ == "__main__":
    import time
    f = Fake()
    print(f.url, flush=True)
    while True:
        time.sleep(3600)
