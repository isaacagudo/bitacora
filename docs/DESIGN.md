# bitácora: design

bitácora keeps old mail on the owner's own disk: every copy found in old backups, kept byte for byte, with each
attachment stored once, dates and threads checked, and (in later milestones) search by text, people and topics,
a text interface usable over ssh, a local web interface, and questions answered by a local model that cites the
messages it used. It never connects to a mail server or to any other service (ADR 0001).

## Principles

1. **Read-only on the sources.** Mailboxes, zip files and archivero inventories are only read. bitácora writes only
   to its archive folder and to export or backup paths the user names, never over a file.
2. **No network.** No IMAP, no cloud, no telemetry, no update checks. Mail comes in as files.
3. **Nothing stored that cannot be given back.** Every copy is rebuilt and compared before it is stored, and
   `verify` rebuilds them all again (ADR 0002).
4. **Evidence over guesses.** Dates, duplicates and threads are checked against each other; every doubt is recorded
   (ADR 0003).
5. **Private.** `stats` prints numbers only, so it can be shared; tests use synthetic mail only.

## The archive

```
<archive>/bitacora.db        SQLite: sources, messages, copies, skeletons, blobs, attachments, attachment_members,
                             search_fts + search_ids, people, lists
<archive>/blobs/ab/cd/<hash> attachment contents, one file per distinct content (raw or zlib)
```

| Table | One row per |
| --- | --- |
| `sources` | mbox file or folder of one-file-per-message mail read, on disk or inside a zip, with its fingerprint |
| `messages` | distinct message (content hash), with dates and flags, duplicate merge (`canon`, `hidden`), thread |
| `copies` | copy of a message in a source: locator, hash of the bytes read, skeleton, flags, damage |
| `skeletons` | distinct skeleton: the copy's bytes with base64 attachments replaced by markers, zlib |
| `blobs` | distinct attachment content in `blobs/` |
| `attachments` | attachment of a message: name, declared and detected type, size, hash, where it is stored |
| `attachment_members` | file inside an attached archive (zip, tar, gzip; nested to depth 3), listed in memory |
| `search_fts`, `search_ids` | full-text index (FTS5) of each visible message: subject, people, text, attachment names |
| `people` | address seen in From, To or Cc: name, messages sent and received, first and last date, owner or not |
| `lists` | mailing list (List-Id): messages, senders, first and last date |

The schema version is in `meta.schema_version` (`SCHEMA_VERSION` in `bitacora/store.py`).

## Reading mail (`bitacora import`)

`importer.find_sources` walks the given folders (or reads an archivero inventory read-only with `--inventory`) and
groups files into sources:

- **mbox**: Thunderbird and Netscape folders (files without extension starting with `From `, next to their `.msf`),
  `.mbox`, Eudora `.mbx`, Apple Mail 1.x `mbox` files. The reader accepts a `From ` line as a separator only when the
  next line is a header and the previous one is blank (or the line carries a date), so an unquoted `From ` in a body
  does not split a message.
- **emlx**: Apple Mail `.emlx` and `.partial.emlx`, grouped by their `.mbox` folder; the deleted flag and the date
  received come from the trailing plist.
- **maildir**: files in `cur/` and `new/`; flags (including `T`, trashed) and delivery time from the file name.
- **eml**: loose `.eml` files, grouped by folder.
- **zip**: mailboxes inside zip files are read from the zip, without extracting.

Thunderbird's expunged flag (`X-Mozilla-Status` 0x0008) and IMAP deleted flag (`X-Mozilla-Status2` 0x00200000) mark a
copy as deleted: it is stored, and the message shows as deleted only if every copy is.

Each message is parsed with the standard library (`bitacora/message.py`): addresses, subject, Message-ID, In-Reply-To,
References, List-Id, Date and Received dates, decoded text, attachments (hashed after decoding; archives inside listed
in memory) and forwarded messages (stored as messages of their own, `embedded_in` the one carrying them). Then the
copy is split into skeleton and blobs (`bitacora/skeleton.py`), checked, and stored.

A source already read with the same fingerprint (number of files, total size, newest modification time) is skipped.
A changed source is read again as a new source; the old one and its copies stay.

## Analysis (`bitacora analyze`, run after every import)

`bitacora/analyze.py` works on the database only: copy counts and deleted state; dates checked against the files that
hold each message; damaged copies merged into the best message with the same text; Message-IDs shared by different
messages marked; threads rebuilt with every link checked (ADR 0003); counts and date range per source.

## Search and interfaces (ADR 0004)

`bitacora/search.py` holds the index, the query parser and the people and lists queries; `bitacora/view.py` turns a
stored copy into what is shown (headers, readable text, attachments, where each copy was found). The command line,
the text interface (`tui.py`, curses) and the web interface (`web.py` plus `static/`) all use them.

Query syntax (also in `bitacora search --help` and behind the "?" in the web page):

| Write | Finds |
| --- | --- |
| `word "a phrase" -word` | text anywhere; accents and case ignored; words of 4+ letters also match longer ones |
| `from:ana` `to:pedro` `with:ana` | sender, recipients, either (part of address or name) |
| `subject:cena` `file:informe` | only in the subject, only in attachment names (also inside attached zips) |
| `list:ofertas` | mailing list |
| `has:attachment` `has:pdf` `has:zip` `has:image` | attachments, of a kind |
| `after:2003-03` `before:2004` `year:2003` | dates, inclusive |
| `in:Inbox` | mail folder of any copy |
| `is:deleted` `is:duplicate` `is:doubtful-date` `is:reply` `is:undated` | state |
| `thread:<hash>` | the whole thread of a message |

Order: best first (BM25), newest first, or oldest first, which answers "who first wrote to me about…".

The web interface listens on 127.0.0.1 only, checks the Host header, requires the secret link printed at start (a
cookie), forbids loading anything from elsewhere (CSP), never renders mail HTML and only offers attachments as
downloads. Over ssh: `ssh -L 8770:127.0.0.1:8770 host`, then open the printed link on the local machine.

## Commands

| Command | What it does |
| --- | --- |
| `init` | create an empty archive (`--archive DIR`, or `$BITACORA_ARCHIVE`, default `~/bitacora`) |
| `import PATH... [--inventory DB]` | read mailboxes and store their messages, then analyze and index |
| `check PATH...` | is every message under these paths in the archive? Exit status 1 if not |
| `export mbox FILE` / `export eml DIR` | one copy of each message (filters: `--source`, `--folder`; `--all`, `--with-deleted`); an mbox export is read back and compared |
| `verify` | rebuild every copy and read every attachment; exit status 1 on any problem |
| `backup DIR` | copy the database (SQLite backup) and the attachments not there yet, then verify the copy |
| `stats` | numbers only: sources, copies, duplicates, damage, dates, threads, attachments, space |
| `sources` | what was read, with counts and date range |
| `show HASH` | print a stored message exactly as it was read |
| `search QUERY` | messages matching the query (`--order`, `--snippets`, `--limit`) |
| `people [TEXT]` / `lists` | people (most messages, or `--order first`) and mailing lists |
| `owner [ADDRESS...]` | show or set the archive owner's addresses |
| `index [--rebuild]` | bring the search index up to date (import does it) |
| `tui [QUERY]` | text interface |
| `web [--port N]` | local web interface on 127.0.0.1 |

A typical way to free space on a mail server: export the old folders with the mail program, `bitacora import` them,
`bitacora check` the export, `bitacora backup` to a second disk, and only then delete on the server, by hand.

## Milestones

1. **Archive and import** (done): readers, skeletons and attachment store, dates, duplicates and threads, check,
   export, verify, backup, stats.
2. **Search** (done): SQLite FTS5 over subject, people, text and attachment names, Gmail-like filters, people and
   mailing lists; a curses text interface usable over ssh and a local web interface, on one query layer (ADR 0004).
3. **Attachments**: text from PDF and office files for search; files inside zips; remove an attachment and keep the
   message (with a trash period and a space panel).
4. **Local model**: semantic search with embeddings and questions answered with citations ("why did I get this
   mail?", "who first wrote to me about…", "find the PDF about…"), through an OpenAI-compatible endpoint that is
   local by default; optionally a GPU server of the owner's group, opt-in.
5. **People and topics**: one person across addresses and names, first and last contact, mailing lists, topic groups.

Later: PST and Outlook Express `.dbx`; mailboxes inside other archive formats and disk images through archivero.

## Credits

Several ideas come from [msgvault](https://github.com/kenn-io/msgvault) (MIT): keeping the raw message, a
content-addressed attachment store, SQLite FTS5 search, and both a terminal and a web interface over one archive.
bitácora does not share code with it; it differs in having no network code, in storing each attachment once instead
of inside the raw message too, in not using Message-ID for deduplication, and in checking thread links.
