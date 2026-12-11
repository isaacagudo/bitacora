# 0006. A local model as librarian: search by meaning, topics and cited answers

- Status: Accepted
- Date: 2026-12-11

## Context

The owner wants to ask the archive questions in plain language ("who first wrote to me about the trip?", "why
did I get this mail?", "the PDF about…"), find messages by meaning when the words do not match, and see the
mail grouped by topic. They asked whether a model could be fine-tuned on their mail. ADR 0001 forbids sending
mail anywhere the owner has not chosen; their research group may offer GPU servers.

## Decision

The model is a librarian, not a memory. It is never trained on the mail: fine-tuning recalls facts unreliably,
cannot cite where they came from, and cannot forget a message. Instead:

- Each visible message gets one vector from an embedding model, made from its subject, people, date, the start
  of its text (quoted replies left out) and its attachment names (`bitacora embed`, resumable). Vectors are
  stored in `bitacora.db` (table `vectors`, float32, normalised) with the name of the model that made them.
- Search by meaning returns the messages closest to a text, optionally narrowed by the usual filters
  (`search --meaning`, order "closest in meaning" in the web page, `m` in the text interface).
- A question is answered from the messages found for it: the closest by meaning and the best by words, fused
  by rank (reciprocal rank fusion). The chat model gets their numbered excerpts (headers and the start of the
  text, never whole mailboxes) and is told to answer only from them, to cite each statement as [n], and to say
  so when they do not answer. Every answer lists its sources, marking those cited. Questions and answers are
  kept in `state.db` (ADR 0005).
- Topics are groups of messages with close vectors (spherical k-means; `topics --build`), named by their most
  distinctive subject words, or by the chat model if asked (`--name`); `topic:N` filters by them.

All model calls go through `bitacora/model.py`, the only module with an HTTP client. It speaks Ollama's API or
the OpenAI-compatible one (vLLM, llama.cpp server, LocalAI, LM Studio). The endpoint defaults to
`http://127.0.0.1:11434`; any other host is refused unless the owner names it with
`bitacora model --allow-remote HOST` (for example a GPU server of their group). An API key, if needed, comes
from `BITACORA_MODEL_KEY` and is never stored. Defaults, changeable at any time: `qwen3-embedding:0.6b` for
vectors and `qwen3.5:9b` for answers, both Apache 2.0 and multilingual; a larger chat model on a bigger machine.

numpy is an optional dependency (`pip install bitacora[model]`) for fast vector maths; without it a plain
Python version works for small archives.

## Consequences

- Nothing about the model is needed for archiving or keyword search; everything here can be switched off by not
  running it.
- Changing the embedding model means running `embed` again (vectors of another model are ignored).
- Answers are as good as the messages found: the sources are always shown so the owner can check them.
- `tests/fakemodel.py` stands in for a model server in tests; `tests/test_offline.py` allows `http.client`
  in `model.py` only and checks that other hosts are refused.
