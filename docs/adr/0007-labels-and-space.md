# 0007. Labels as in Gmail, and an audit of where the space goes

- Status: Accepted
- Date: 2026-12-11

## Context

Old mail comes in folders (Inbox, Sent, Trabajo inside Inbox…), but a message often belongs to several things at
once. The owner wants to organise it as in Gmail, with several labels per message and labels inside labels, and to
see sizes of messages and attachments, filter by size and audit where the space goes, by folder and by label.

## Decision

Labels. A message can have any number of labels; a label can sit inside another, written with "/"
("Trabajo/Proyecto X"). There are two kinds, shown together:

- folder labels, automatic: the folder each copy was found in, with its parent folders (Thunderbird
  `Inbox.sbd/Trabajo` is "Inbox/Trabajo", Apple Mail `Trabajo.mbox/Proyecto.mbox` "Trabajo/Proyecto", maildir++
  `.Trabajo.Proyecto` "Trabajo/Proyecto", the maildir root "Inbox"). They record where the mail was and cannot
  be changed. A duplicate merged into a better copy (ADR 0003) gives its folders to that copy.
- own labels: added, removed and renamed by the owner, on one message or on every message of a search. They are
  kept in `state.db` (ADR 0005), so organising never changes the archive, and the web interface still reads the
  archive read-only. Labels are matched without regard to case; a new label reuses the spelling of an existing
  one and of its parents.

`label:X` finds messages with label X or any label inside it, of either kind (`in:` / `folder:` only folders).
Interfaces: the web page has a Gmail-like column of labels and folders with counts, label chips on each message
(own ones removable), and "Label all…" for a list; the text interface has `L` (on a message or a whole list) and
`e` for the labels; the command line has `label add|remove|rename` and `labels`. `export --query 'label:X'`
writes a label out as an mbox.

The web page changes labels with POST requests that must carry the session cookie, be addressed to the local
host, be JSON with an `X-Bitacora` header (which a page elsewhere cannot send without the browser asking first)
and, when the browser names an Origin, come from the page itself.

Sizes. Each message has its size as read; searches filter with `size:>5M`, `larger:`, `smaller:` and
`attachment:>1M`, and order "largest". `bitacora space`, the Space tab and the `S` screen show where the space
goes: totals (as read, distinct, stored), every label and folder with its messages, size and attachment size,
the senders, years and kinds of attachment taking most space, the largest attachments, attachments sent more than
once (stored once here) and the largest messages, each a link to the matching search.

## Consequences

- Removing attachments to save space (keeping the message) builds on this audit; it is the next milestone.
- Own labels live in `state.db`: `bitacora backup` copies it; losing it loses the labels, not the mail.
- Sizes are of the messages as read; what the archive stores is smaller (ADR 0002) and shown apart.
