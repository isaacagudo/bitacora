# 0005. Recently opened messages first, and a forgiving search

- Status: Accepted
- Date: 2026-12-11

## Context

Keyword search in mail programs often fails to find a message the owner knows is there: one word too many, a
different form of a word, or a message read last week that is now buried among older matches. The owner wants
to find again, easily, what they saw recently.

## Decision

Every message opened in the text or web interface (or printed with `bitacora show`) is noted with the time,
in `<archive>/state.db`, apart from `bitacora.db`, so the web interface can keep the archive read-only.
Repeated opens within a minute count once.

Among equally good matches, recently opened messages rank first: the relevance score gets a boost that is
largest for a message opened today and fades over a few weeks, with a little more for messages opened many
times. Order "seen" lists opened messages, most recent first; `is:seen` selects them; the web interface has a
Recent tab, the text interface the `r` key, the command line `bitacora recent`. `bitacora recent --clear`
forgets them all. The questions asked to the model (ADR 0006) are kept in the same file.

When no message has all the words of a search, the messages with some of them are shown, best first, with a
note saying so, instead of an empty list.

## Consequences

- What was opened is private state of the archive: `bitacora backup` copies `state.db` too; `stats` says
  nothing about it.
- Ranking depends on the owner's own use, so two people with copies of the same archive may see different
  orders.
