# 0009. Mail handed over by archivero, read in batches, and a receipt handed back

- Status: Accepted
- Date: 2026-12-16
- Keeps [0001](0001-read-only-and-offline.md): bitácora still reads files only and writes only its archive

## Context

The owner's old mail is spread over backups: mailboxes on disk, inside zip files and tarballs, and inside disk
images. [archivero](https://github.com/isaacagudo/archivero) inventories those backups and can read archives and
disk images in place; bitácora cannot without running other programs or loading archivero's code, which ADR 0001
rules out. Until now `import --inventory` took archivero's file list and guessed the mailboxes again, and left
everything inside non-zip archives for later. A backup can hold many mailboxes, so reading them all in one run is
not always possible. Once bitácora holds a mailbox, the owner wants no second copy left in the backup, but only
after checking that nothing would be lost.

## Decision

- **The list.** archivero writes the mailboxes it found to `mail_sources` (its ADR 0010). `bitacora import
  --inventory DB` reads that table, read-only, when it is there (the old guess from `files` remains for older
  inventories). Mailboxes on disk are listed again on disk at import time, so their fingerprint is what is there
  now. MH folders (numbered files) are read like folders of `.eml`. Formats bitácora does not read yet (PST, DBX,
  OLM, `.msg`) are counted and left for later.
- **The inbox.** Mailboxes inside archives and disk images arrive as plain files in an archivero inbox folder, with
  a manifest (`archivero-inbox.jsonl`) of where each came from. `--inbox DIR` reads them; a copy whose size does not
  match the manifest is left out.
- **Where it came from.** Each source records `origin_container` and `origin_path` (archivero's names for the
  mailbox: `''` and the path on disk, or the archive and the path inside it), and `origin_inbox` when it was read
  from an inbox. Schema 5; an older archive gains the columns.
- **Batches.** `--max-sources N` and `--max-gb G` stop a run after that much; the next run continues, since sources
  already read with the same fingerprint are skipped. `bitacora sources --pending` lists what is left.
- **The same bytes once.** A one-file mailbox whose content hash (from the inventory, for a file unchanged since
  archivero hashed it, or from the inbox manifest) equals that of a mailbox already read is not read again: its
  copies are recorded for the new place, so every place a message was found is still known.
- **The receipt.** `bitacora receipt FILE` writes, for each mailbox held in full, its origin, format, number of
  messages and every file it is made of with its size and BLAKE2b (`"bitacora_receipt": 1`). A mailbox is included
  only if: it was read before the last `bitacora backup` that verified without problems (`backups` table), so the
  mail exists in two places; it still has the fingerprint it had when read; and every one of its messages is in the
  archive (the same test as `check`), read again now. Inbox copies must still match the manifest. The receipt is
  never written over an existing file.
- archivero, not bitácora, uses the receipt: it marks the mailboxes and offers to delete their files on disk, asking
  for each one (archivero ADR 0011). bitácora never deletes or changes anything outside its archive.

## Consequences

- Every mailbox of a backup can reach the archive, also from tarballs and disk images, with no new code that reads
  containers or runs programs here.
- A long list is read over several sessions, and the archive knows where each source came from.
- The receipt is evidence for one decision only (delete this file because its messages are held and backed up);
  it is not a backup, and a mailbox that changed after it was read is never in it.
