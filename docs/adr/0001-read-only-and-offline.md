# 0001. Read-only on the sources, and no network

- Status: Accepted
- Date: 2026-12-11

## Context

bitácora gathers mail from old backups: Thunderbird profiles copied from machine to machine, Apple Mail folders,
maildirs, loose `.eml` files and zip files, often the only copy left. Some of them are also listed in an archivero
inventory. A tool that writes to them (an index file next to an mbox, a compaction, a "fixed" header) can destroy the
evidence it is meant to keep, and copies of copies cannot be told apart once one has been touched.

The archive holds years of private correspondence. Its owner will not run a program that talks to the network unless
they have read that code: no IMAP or POP client, no cloud service, no update check, no telemetry.

## Decision

Sources are opened for reading only: mailboxes with `open(path, "rb")`, zip files with `zipfile` in read mode, an
archivero inventory with SQLite's `mode=ro`. Nothing is written next to them, and `.msf` and other index files are
never read either (they are often out of step with their mbox, which is one way mail programs show wrong threads).
Everything bitácora writes goes into its own archive folder, or to an export or backup path the user names, never
over an existing file.

bitácora contains no networking code. A test (`tests/test_offline.py`) fails if any module imports a networking
library, `subprocess` or a dynamic import. Mail reaches the archive only as files the user exported or copied. When
a local language model is added (milestone 4), it will be reached through one small module, reviewed on its own,
that only talks to an address the user configures (by default the loopback interface).

## Consequences

- Mail still on a server has to be exported first (Thunderbird, `mbsync`, a webmail download); `bitacora check`
  then says whether every exported message is in the archive before anything is deleted on the server.
- A source whose files changed since the last import is read again as a new source; what the archive already holds
  is kept, so mail a source lost (a compaction, a deletion) is not lost from the archive.
- The offline test has to be kept up to date as the standard library changes.
