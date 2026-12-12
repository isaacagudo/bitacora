# 0002. Every copy kept byte for byte, attachments stored once

- Status: Accepted
- Date: 2026-12-11

## Context

Old backups hold the same mail many times: the same Inbox copied to three disks, the same photo sent in ten
messages, the same message in Thunderbird and in Apple Mail. Keeping every copy whole multiplies the space; keeping
only one "best" copy throws away evidence (which mailbox had it, with which flags, in which state) and depends on
the deduplication being right. Tools that keep the raw message and also extract its attachments store each
attachment twice.

## Decision

Each copy read is stored as a *skeleton*: its exact bytes, with the body of each base64-encoded attachment of at
least 1 KiB replaced by a marker

    \x00\x00BITACORA-BLOB <hash> <line width> <crlf|lf> <hex of what followed the last line>\x00\x00

where `<hash>` is the BLAKE2b-160 of the decoded content (the same hash archivero gives files on disk). The decoded
content goes once to `blobs/ab/cd/<hash>`, compressed with zlib unless it already is compressed. Skeletons are stored
zlib-compressed in `bitacora.db`, once per distinct skeleton.

A part is cut out only if re-encoding its content with the recorded line width and line ending gives back exactly
the bytes that were there; otherwise it stays inside the skeleton. After cutting, the whole message is rebuilt from
the skeleton and compared with the original; if anything differs, the message is stored whole. A message that
already contains the marker text is stored whole as well. So the archive never holds a copy it cannot give back
unchanged, and `bitacora verify` rebuilds every copy and checks it against the hash of the bytes that were read.

The format needs nothing outside the Python standard library.

## Consequences

- Copies cost a few hundred bytes each once their attachments are stored; three messages carrying the same 1 MB file
  take about 1 MB, not 4.
- Removing an attachment while keeping the message (milestone 3) becomes a matter of dropping one blob: the
  skeleton then rebuilds with a note in its place, and the copy is marked as no longer original.
- Attachments in other encodings (quoted-printable, uuencode, 8bit) stay inside the skeleton for now.
- Blob files must be backed up with the database; `bitacora backup` copies both and verifies the copy.
