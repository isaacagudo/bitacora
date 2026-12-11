# 0008. Remove attachments and keep the mail, with a trash period and a text in their place

- Status: Accepted
- Date: 2026-12-11

## Context

The space audit (ADR 0007) shows that most of an old archive is a few large attachments: scans, presentations,
photos sent once and never opened again. The owner wants to free that space without losing the mail: take an
attachment out to a folder, or delete it, and keep in its place what it said, as an extract of its text or a
summary by the local model. Deleting is the one thing in bitácora that cannot be undone, so it must be shown first,
be reversible for a while, and never leave a message that cannot be read or checked.

## Decision

Attachments are removed by content (one blob, ADR 0002), so a removal applies to every message that carries it and
only then frees space. The command line (`remove`), the web page (a "Remove…" button on each attachment, on each
of the largest attachments in the Space tab, and "Remove attachments…" for a search) and the text interface (`x`)
all go through the same steps:

1. **A plan first.** What would be removed, its size on disk, and every message carrying it. When the selection is
   a search, an attachment also carried by messages outside it is left out unless `--everywhere`. Attachments kept
   inside the message text (small or not base64, ADR 0002) free nothing and are left out. The command line removes
   only with `--yes`.
2. **Its text, before anything changes.** `--replace extract` keeps the text of the attachment (plain text, HTML,
   docx/xlsx/pptx/odt/ods/odp, forwarded messages, the file list of a zip, PDFs); `--replace summary` also asks the
   local model (ADR 0006) for a short summary of that text; `--replace note` keeps only what it was. If extracting,
   summarising or saving fails, that attachment is not removed.
3. **A copy outside, if asked.** `--detach DIR` (in the interfaces, the folder set with `trash --save-to`) writes it
   as `<date of the first message> <name>`, never over another file, reads it back and checks its hash.
4. **The trash.** The removal is recorded (`removals`), the file moves to `<archive>/trash/`, and the messages are
   indexed again, now with the attachment's text, so it is still found by what it said.
5. **Purge.** `purge` deletes the files whose trash period (30 days, `trash --days N`) is over; `purge --now --yes`
   all of them. The web page and the text interface never purge.

`restore` puts an attachment back from the trash, and after a purge from any file or folder that has the same
content (`--from`: the saved copy, a backup, the original attachment), checked by its hash. A removed attachment
found again by a later import stays removed.

The skeleton of each copy is never changed. Every view, search and export (`show`, `export`, the web `.eml`
download) rebuilds the message with each removed attachment replaced by a small `text/plain` attachment named
`<name>.txt`, with an `X-Bitacora-Removed: <hash>` header, saying what it was (name, type, size, hash), where it was
saved, until when it can be restored, and its summary and text. The rest of the message is unchanged, so mail
programs open the export normally. `show --original` gives the bytes as read while the attachment is in the trash.
`verify` rebuilds such copies byte for byte while their attachments are in the trash, and after a purge checks the
rest of the copy (the skeleton) against its hash. `backup` moves an attachment to the backup's trash when it goes
to the trash here, and never deletes one in the backup after a purge: it says so instead.

PDF text comes from `pdftotext` (poppler) when it is installed: the one program bitácora runs, with a fixed list of
arguments, no shell and a time limit, on a private temporary copy; it makes no network connection. Without it a
basic reader gets the text of simple PDFs. `tests/test_offline.py` allows `subprocess` only in `extract.py` and pins
that one call. Office files are read as text with regular expressions, so no XML entity is ever expanded, and no
more than 64 MiB is read from a file inside them.

Schema 4: tables `removals` and `attachment_text`; an older archive gains them when opened.

## Consequences

- Removing is reversible for the trash period, and after it from any copy of the file; a purged attachment without
  a copy anywhere is gone for good, which is the point.
- A message keeps its hash, dates, thread and labels: duplicates and `check` still recognise it.
- `has:removed` finds messages with removed attachments; `attachment:>1M` and the space audit count only what is
  still stored.
- Attachment text is stored only for removed attachments for now; indexing the text of every attachment would
  reuse `attachment_text`.
