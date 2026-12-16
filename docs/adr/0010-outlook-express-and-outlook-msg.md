# 0010. Outlook Express folders read as they are, Outlook `.msg` items converted and kept

- Status: Accepted
- Date: 2026-12-16
- Extends [0002](0002-skeletons-and-attachment-store.md) (byte for byte) and [0009](0009-mail-from-archivero-and-receipts.md)
  (formats left for later)

## Context

Old backups hold mail from two Microsoft programs that bitácora could not read: Outlook Express 5 and 6, which keeps
each folder in a `.dbx` file, and Outlook, whose items are often saved as loose `.msg` files (dragged out of the
program, or exported). archivero already finds and marks both (its ADR 0010), so bitácora counted them and left them
for later. Both formats are undocumented or documented only as Microsoft protocol specifications, and there is no
reader for either in the standard library; ADR 0001 rules out running another program or adding a dependency.

The two formats differ in one way that matters here. A `.dbx` file stores each message as it came in, as RFC 822
text split into blocks. A `.msg` file stores no message at all: it is a compound file (the OLE2 "structured
storage" of old Office documents) holding MAPI properties (sender, recipients, subject, times, bodies, attachments).
To search it, thread it and export it, bitácora has to make a message from it; that message is not the file.

## Decision

- **Outlook Express.** `readers.read_dbx` walks the index tree of a `.dbx` folder file and follows each message's
  chain of blocks; the text is stored as read, like any mbox message, with the time received and the Outlook Express
  flags. Messages whose text was never downloaded (only the list of an IMAP or Hotmail folder) are skipped: there is
  nothing to keep. `Folders.dbx` and the other bookkeeping files hold no messages and are not read. A broken chain
  gives what could be read and marks the copy damaged. The folder label is the file name (`Inbox.dbx` → `Inbox`).
- **Outlook `.msg`.** `cfb.py` reads compound files (header, FAT, DIFAT, mini stream, directory), every chain bounded.
  `outlook.py` turns an item into an RFC 822 message: the internet headers Outlook kept when the mail came in (minus
  the `Content-*` and `MIME-Version` fields, which describe a body that is no longer there), or, for mail Outlook
  wrote itself, headers made from the properties; the plain and HTML bodies (the RTF body only when there is
  neither); every attachment with its name and type; an attached Outlook item as a `message/rfc822` part, converted
  the same way; an S/MIME signed item with its signed body as Outlook kept it. The conversion is deterministic (MIME
  boundaries come from the content, headers are folded by our own code) and marked `X-Bitacora-Converted: msg; v=1`.
  Embedded OLE objects are not converted; an `X-Bitacora-Not-Converted` header says so.
- **The `.msg` is kept too.** The file itself is stored as a blob (kind `msg`) and named in the new column
  `copies.original` (schema 6; an older archive gains it). So every `.msg` can be given back byte for byte: `export
  eml` writes it next to the message, `verify` checks it is there, and attachment removal never offers it. A `.msg`
  that cannot be read is still kept: a stand-in message names the file and holds it as its original.
- **Hand-over.** archivero's `dbx` (one file) and `msg` (a folder of `.msg` files) sources are read from its list and
  its inbox like the other formats. A receipt lists a `.msg` folder only when every file is kept as it is.
- On disk and in zip files, a `.msg` file is read only when it starts with the compound-file signature: other
  programs use the extension too.

## Consequences

- Outlook Express mail costs what mbox mail costs. Outlook `.msg` mail costs more: the attachments are stored once
  for the message and again inside the original file, and removing an attachment frees only the first.
- A future version of the conversion is a new `v=`: messages already read keep their bytes; reading the same file
  again with a new version adds a copy, it never replaces one.
- PST/OST and Outlook for Mac `.olm` remain for later. A PST holds the same MAPI properties as a `.msg`, so
  `outlook.py` is the half of a PST reader that turns items into messages.
