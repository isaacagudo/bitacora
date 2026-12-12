# 0004. Search index and two local interfaces on one query layer

- Status: Accepted
- Date: 2026-12-11

## Context

The archive is only useful if old mail can be found: by words in the text, by person, by mailing list, by
attachment, by date, and by "who wrote to me first about this". The owner wants to search from anywhere over ssh
(a text interface) and comfortably at a desk (a web interface), without adding software they cannot review and
without breaking ADR 0001: nothing that connects anywhere.

## Decision

Search uses SQLite's FTS5, part of the standard library's SQLite: one row per visible message (duplicates merged
into another are left out) with four columns: subject, people (names and addresses of From, To, Cc, Bcc, Reply-To),
readable text (plain parts, or HTML parts turned into text; forwarded messages included) and attachment names
(including files inside attached archives). The tokenizer ignores accents and case. Spanish stemming is not
available in FTS5, so words of four letters or more are searched as prefixes ("reunion" also finds "reuniones").
Gmail-like filters (`from:`, `to:`, `with:`, `subject:`, `file:`, `list:`, `has:`, `after:`, `before:`, `year:`,
`in:`, `is:`, `thread:`) become SQL conditions. Results are ordered by relevance (BM25, subject weighted most),
newest or oldest first. The index is filled after every import and only for messages not in it yet.

People and mailing lists are tables rebuilt by the analysis: one row per address (name most often written with it,
messages sent and received, first and last date) and one per List-Id. The owner's addresses (set with
`bitacora owner`, or else the address in at least a third of the messages) are left out of people.

`bitacora/search.py` and `bitacora/view.py` are the one query layer. On top of it:

- `bitacora search`, `people`, `lists` on the command line;
- `bitacora tui`: a text interface written with the standard library's curses, so it runs in any terminal and
  over ssh with nothing to install;
- `bitacora web`: a local web interface served by the standard library's `http.server` from `bitacora/web.py`, the
  only module allowed to open a socket. It listens on 127.0.0.1 only and makes no outgoing connection; it answers
  only requests addressed to 127.0.0.1 or localhost on its port (against DNS rebinding); a secret link printed at
  start sets a cookie every request must carry, so other users of the machine cannot read the archive; every page
  is sent with a Content-Security-Policy that forbids loading anything from elsewhere; the archive is opened
  read-only. The page is plain JavaScript with no external libraries and puts every value as text, never as HTML.
  From another computer it is reached through an ssh tunnel.

Mail HTML is never rendered in either interface: it is turned into text, so no remote image, tracking pixel or
script from an old message is ever loaded. Attachments are only offered as downloads.

## Consequences

- No third-party dependency is added; the design document's Textual and FastAPI/React are not used. The text
  interface is plainer than Textual would make it.
- `tests/test_offline.py` allows `http.server` in `web.py` only and checks it listens on the loopback address.
- HTML layout (tables, images) is lost in the reading view; the original is one click away (Download .eml).
- Topic grouping and one person across several addresses come later (milestones 4 and 5).
