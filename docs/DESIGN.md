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
                             search_fts + search_ids, people, lists, vectors, topics, topic_members
<archive>/state.db           what the owner opened and asked (ADR 0005) and their own labels (ADR 0007), kept apart so
                             the web page reads the archive read-only
<archive>/blobs/ab/cd/<hash> attachment contents, and Outlook .msg files as read, one file per distinct content (raw or zlib)
<archive>/trash/<hash>       removed attachments until purged (ADR 0008)
```

| Table | One row per |
| --- | --- |
| `sources` | mbox or `.dbx` file, or folder of one-file-per-message mail read, on disk or inside a zip, with its fingerprint and where archivero found it (ADR 0009) |
| `backups` | backups made with `bitacora backup` and whether they verified (a receipt needs one) |
| `messages` | distinct message (content hash), with dates and flags, duplicate merge (`canon`, `hidden`), thread |
| `copies` | copy of a message in a source: locator, hash of the bytes read, skeleton, flags, damage; `original`, the blob of the `.msg` it was converted from (ADR 0010) |
| `skeletons` | distinct skeleton: the copy's bytes with base64 attachments replaced by markers, zlib |
| `blobs` | distinct attachment content in `blobs/` |
| `attachments` | attachment of a message: name, declared and detected type, size, hash, where it is stored |
| `attachment_members` | file inside an attached archive (zip, tar, gzip; nested to depth 3), listed in memory |
| `search_fts`, `search_ids` | full-text index (FTS5) of each visible message: subject, people, text, attachment names |
| `people` | address seen in From, To or Cc: name, messages sent and received, first and last date, owner or not |
| `lists` | mailing list (List-Id): messages, senders, first and last date |
| `vectors` | one vector per visible message, with the embedding model that made it (ADR 0006) |
| `topics`, `topic_members` | topic groups (k-means over the vectors) and which message is in which |
| `removals` | attachment removed from the archive: what it was, saved where, what stands in its place, trash dates |
| `attachment_text` | text extracted from an attachment, or its summary by the model; searched with its messages |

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
- **mh**: MH folders (numbered files, one message each), when archivero lists them.
- **dbx**: Outlook Express 5/6 folder files, read through their index tree and block chains; the text is stored as
  it came in (ADR 0010). `Folders.dbx` and the other bookkeeping files are skipped.
- **msg**: folders of Outlook `.msg` items (compound files, `cfb.py`), converted to RFC 822 by `outlook.py`; the
  `.msg` itself is kept as a blob so it can be given back byte for byte (ADR 0010).
- **zip**: mailboxes inside zip files are read from the zip, without extracting.

Thunderbird's expunged flag (`X-Mozilla-Status` 0x0008) and IMAP deleted flag (`X-Mozilla-Status2` 0x00200000) mark a
copy as deleted: it is stored, and the message shows as deleted only if every copy is.

Each message is parsed with the standard library (`bitacora/message.py`): addresses, subject, Message-ID, In-Reply-To,
References, List-Id, Date and Received dates, decoded text, attachments (hashed after decoding; archives inside listed
in memory) and forwarded messages (stored as messages of their own, `embedded_in` the one carrying them). Then the
copy is split into skeleton and blobs (`bitacora/skeleton.py`), checked, and stored.

A source already read with the same fingerprint (number of files, total size, newest modification time) is skipped.
A changed source is read again as a new source; the old one and its copies stay.

## Mail from archivero, and the receipt (ADR 0009)

`bitacora/handoff.py` reads what archivero hands over, read-only: the `mail_sources` table of an inventory
(`import --inventory DB`) and an inbox folder where archivero copied the mailboxes it found inside archives and disk
images (`--inbox DIR`, with its `archivero-inbox.jsonl` manifest). Each source keeps its origin (`origin_container`,
`origin_path`, `origin_inbox`). `--max-sources` and `--max-gb` read a long list in batches; `sources --pending`
shows what is left. A one-file mailbox with the same content hash as one already read is recorded without reading it
again.

`bitacora receipt FILE` lists the mailboxes held in full: read before the last verified backup, unchanged since, and
with every message in the archive (checked again now), each file with its size and BLAKE2b. archivero records it
(`archivero mail release`) and offers to delete those files from the backup, asking for each one (`archivero mail
prune`). bitácora itself never touches a source.

```
archivero mail --archives ─▶ mail_sources ─────────────▶ bitacora import --inventory inv.db --inbox inbox
archivero mail stage inbox ─▶ inbox/ + manifest ────────┘        │
bitacora backup DIR ─▶ bitacora receipt r.json ─▶ archivero mail release r.json ─▶ archivero mail prune r.json
```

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
| `label:Trabajo` | a label or any label inside it: own labels and the folders the copies were found in |
| `in:Inbox` `folder:Inbox` | only the mail folder of any copy |
| `size:>5M` `larger:5M` `smaller:100k` `attachment:>1M` | message size, attachment size (k, M, G) |
| `is:deleted` `is:duplicate` `is:doubtful-date` `is:reply` `is:undated` | state |
| `thread:<hash>` | the whole thread of a message |

Order: best first (BM25, with recently opened messages first among equals, ADR 0005), newest first, oldest first
(which answers "who first wrote to me about…"), recently opened first, largest first, or closest in meaning
(ADR 0006). When no
message has all the words, those with some of them are shown, with a note.

## Labels and space (ADR 0007)

`bitacora/labels.py`: Gmail-like labels, several per message, nested with "/": automatic folder labels (where
each copy was found, with parent folders) and the owner's own labels (in `state.db`). `bitacora/space.py`: where
the space goes, by label and folder, sender, year and kind of attachment, plus the largest attachments and messages
and the attachments sent more than once. Both are in the command line (`labels`, `label`, `space`), the text
interface (`L`, `e`, `S`) and the web page (labels column, chips, "Label all…", Space tab).

## Removing attachments (ADR 0008)

`bitacora/detach.py` removes attachments and keeps the mail: a plan first (size freed, every message that carries
each one; a search leaves out attachments also in other messages unless `--everywhere`), then the text
(`bitacora/extract.py`: text, HTML, office files, forwarded messages, zip listings, PDFs through `pdftotext` or a
basic reader) or a summary by the model, an optional checked copy in a folder, and the file moves to `trash/`.
Skeletons never change: `Archive.message_bytes` rebuilds a copy with each removed attachment replaced by a
`<name>.txt` part carrying an `X-Bitacora-Removed` header, its description, summary and text; `original_copy` gives
the bytes as read while the attachment is in the trash. `purge` deletes after the trash period; `restore` brings an
attachment back from the trash, or after a purge from any file with the same content. `verify` and `backup` know the
trash. In the interfaces: Remove…/Restore on each attachment, on the largest attachments and for a search (web), `x`
and `R` (text interface).

## The local model (ADR 0006)

`bitacora/model.py` is the only module that calls a model server: Ollama or an OpenAI-compatible API, at
`127.0.0.1` unless the owner allowed another host by name. `bitacora/meaning.py` makes one vector per message
(`embed`), searches by meaning, groups topics (`topics --build`) and answers questions (`ask`) from the messages
found by meaning and by words, citing them as [n]. The model is a librarian over the archive, never trained on it.

Typical setup on a Mac with Ollama:

```
ollama pull qwen3-embedding:0.6b
ollama pull qwen3.5:9b
bitacora model --test
bitacora embed
bitacora topics --build
bitacora ask "¿quién me escribió por primera vez sobre el viaje?"
```

A GPU server of the owner's group with an OpenAI-compatible API (vLLM, LocalAI, Ollama…):
`bitacora model --api openai --endpoint https://gpu.example.org --allow-remote gpu.example.org --chat <model>`
(the endpoint without `/v1`; a key, if needed, in `BITACORA_MODEL_KEY`).

The web interface listens on 127.0.0.1 only, checks the Host header, requires the secret link printed at start (a
cookie), forbids loading anything from elsewhere (CSP), never renders mail HTML and only offers attachments as
downloads. Over ssh: `ssh -L 8770:127.0.0.1:8770 host`, then open the printed link on the local machine.

## Commands

| Command | What it does |
| --- | --- |
| `init` | create an empty archive (`--archive DIR`, or `$BITACORA_ARCHIVE`, default `~/bitacora`) |
| `import PATH... [--inventory DB] [--inbox DIR] [--max-sources N] [--max-gb G]` | read mailboxes and store their messages, then analyze and index; from an archivero inventory and inbox, in batches |
| `receipt FILE` | the mailboxes held in full, for archivero to mark and offer to delete (ADR 0009) |
| `check PATH...` | is every message under these paths in the archive? Exit status 1 if not |
| `export mbox FILE` / `export eml DIR` | one copy of each message (filters: `--query`, `--source`, `--folder`; `--all`, `--with-deleted`); an mbox export is read back and compared; `eml` also gives back each original `.msg` |
| `verify` | rebuild every copy and read every attachment and original `.msg`; exit status 1 on any problem |
| `backup DIR` | copy the database (SQLite backup) and the attachments not there yet, then verify the copy |
| `stats` | numbers only: sources, copies, duplicates, damage, dates, threads, attachments, space |
| `sources [--pending --inventory DB --inbox DIR]` | what was read, with counts and date range; or what is left to read |
| `show HASH [--original]` | print a stored message as it was read (removed attachments as notes; `--original` from the trash) |
| `search QUERY` | messages matching the query (`--order`, `--snippets`, `--limit`) |
| `people [TEXT]` / `lists` | people (most messages, or `--order first`) and mailing lists |
| `owner [ADDRESS...]` | show or set the archive owner's addresses |
| `index [--rebuild]` | bring the search index up to date (import does it) |
| `tui [QUERY]` | text interface |
| `web [--port N]` | local web interface on 127.0.0.1 |
| `recent [--clear]` | messages you opened, most recent first (or forget them) |
| `model [--endpoint URL] [--api ollama\|openai] [--embed M] [--chat M] [--allow-remote HOST] [--test]` | the model to use |
| `embed [--limit N]` | vectors for search by meaning and topics (resumable) |
| `topics [--build] [--k N] [--name]` | topic groups |
| `ask QUESTION [--filters Q]` | an answer from the archive, citing its messages |
| `search --meaning TEXT [FILTERS]` | messages closest in meaning |
| `labels [--own]` | labels and folders with messages and size |
| `label add\|remove NAME QUERY` / `label rename OLD NEW` | own labels, on every message of a search |
| `space [--top N]` | where the space goes |
| `remove QUERY \| --blob HASH [--kind K] [--larger SIZE] [--everywhere] [--detach DIR] [--replace note\|extract\|summary] [--yes]` | remove attachments and keep the mail (a plan unless `--yes`) |
| `trash [--days N] [--save-to DIR]` | removed attachments; the trash period; the folder the interfaces save copies to |
| `restore HASH... \| --all [--from PATH]` | put removed attachments back |
| `purge [--now --yes]` | delete the attachments whose trash period is over |

A typical way to free space on a mail server: export the old folders with the mail program, `bitacora import` them,
`bitacora check` the export, `bitacora backup` to a second disk, and only then delete on the server, by hand.

## Milestones

1. **Archive and import** (done): readers, skeletons and attachment store, dates, duplicates and threads, check,
   export, verify, backup, stats.
2. **Search** (done): SQLite FTS5 over subject, people, text and attachment names, Gmail-like filters, people and
   mailing lists; a curses text interface usable over ssh and a local web interface, on one query layer (ADR 0004).
3. **Recently opened and local model** (done, ADRs 0005 and 0006): recently opened messages first, a forgiving
   search, search by meaning, topics, questions answered with citations; Ollama or an OpenAI-compatible server,
   local by default.
4. **Labels and space** (done, ADR 0007): Gmail-like labels (own and folder), sizes, filters by size, space audit.
5. **Attachments** (done, ADR 0008): remove an attachment and keep the message, with its text or a summary by the
   model in its place, a checked copy in a folder if asked, a trash period and restore, guided by the space audit.
   Next: index the text of every attachment, not only removed ones.
6. **People**: one person across addresses and names; better topic names; a reranker for answers.

7. **Mail from archivero** (done, ADR 0009): the mailboxes an archivero inventory lists, also from archives and disk
   images through its inbox folder, read in batches; a receipt of what is held in full, so archivero can offer to
   delete it from the backup.

8. **Outlook Express and Outlook `.msg`** (done, ADR 0010): `.dbx` folders read as they are; `.msg` items
   converted to messages, with the file kept byte for byte; both from disk, zip files and archivero's list and inbox.

Later: PST/OST and Outlook for Mac `.olm` (archivero already finds and marks them); `outlook.py` already turns MAPI
items into messages.

## Credits

Several ideas come from [msgvault](https://github.com/kenn-io/msgvault) (MIT): keeping the raw message, a
content-addressed attachment store, SQLite FTS5 search, and both a terminal and a web interface over one archive.
bitácora does not share code with it; it differs in having no network code, in storing each attachment once instead
of inside the raw message too, in not using Message-ID for deduplication, and in checking thread links.
