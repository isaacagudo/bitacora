# bitácora

A local, offline archive of old mail. bitácora reads the mailboxes left in old backups (Thunderbird profiles, mbox
and Eudora `.mbx` files, Apple Mail `.emlx`, maildir, loose `.eml`, and those inside zip files), keeps every copy
byte for byte with each attachment stored only once, and works out which messages are the same, when each was really
sent and which ones really answer each other. It never changes the mailboxes it reads, and it has no network code:
no IMAP, no cloud, no telemetry.

It finds mail by words (accents ignored), people, mailing lists, attachments (also files inside attached zips),
dates and state, from the command line, from a text interface that works over ssh, or from a local web page;
what you opened recently comes first. With a local model (Ollama, or a server you allow) it also finds mail by
meaning, groups it by topic and answers questions citing the messages it used. See [docs/DESIGN.md](docs/DESIGN.md).

## Install

Python 3.10 or newer, no other dependencies:

```
pip install git+https://github.com/isaacagudo/bitacora
```

## Use

```
bitacora --archive ~/bitacora init
bitacora --archive ~/bitacora import /media/old-disk/Users/me/AppData/Roaming/Thunderbird ~/old-mail.zip
bitacora --archive ~/bitacora stats
bitacora --archive ~/bitacora sources
bitacora --archive ~/bitacora check ~/exported-from-server.mbox
bitacora --archive ~/bitacora export mbox ~/all-mail.mbox
bitacora --archive ~/bitacora backup /media/backup-disk/bitacora
bitacora --archive ~/bitacora verify
bitacora --archive ~/bitacora search cena from:ana after:2003
bitacora --archive ~/bitacora search --order oldest informe has:pdf
bitacora --archive ~/bitacora people
bitacora --archive ~/bitacora tui
bitacora --archive ~/bitacora web
bitacora --archive ~/bitacora recent
bitacora --archive ~/bitacora search size:\>5M --order largest
bitacora --archive ~/bitacora label add "Trabajo/Proyecto X" from:ana subject:proyecto
bitacora --archive ~/bitacora labels
bitacora --archive ~/bitacora space
```

With a local model ([Ollama](https://ollama.com), models changeable with `bitacora model`):

```
ollama pull qwen3-embedding:0.6b
ollama pull qwen3.5:9b
pip install 'bitacora[model]'
bitacora --archive ~/bitacora model --test
bitacora --archive ~/bitacora embed
bitacora --archive ~/bitacora topics --build
bitacora --archive ~/bitacora ask "who first wrote to me about the trip?"
bitacora --archive ~/bitacora search --meaning "invoice for the flat" after:2003
```

The model is only asked about the excerpts of the messages a question needs, and only at 127.0.0.1 unless you
allow another host by name ([ADR 0006](docs/adr/0006-local-model-as-librarian.md)). It is never trained on your mail.

Set `BITACORA_ARCHIVE` to skip `--archive`. With an [archivero](https://github.com/isaacagudo/archivero) inventory,
`bitacora import --inventory inventory.db` reads the mailboxes it found (the inventory is opened read-only).

`check` is meant for freeing space on a mail server: export the folders with your mail program, import them, check
the export (exit status 0 means every message is in the archive), make a backup, and only then delete on the server.

`search` understands words and `"phrases"`, `-word`, `from:`, `to:`, `with:`, `subject:`, `file:`, `list:`,
`label:`, `has:attachment`/`has:pdf`/`has:zip`, `size:>5M`, `attachment:>1M`, `after:`, `before:`, `year:`,
`in:Inbox`, `is:deleted` and more
(`bitacora search --help`); `--order oldest` answers "who first wrote to me about…".

`tui` is a text interface (keys on the bottom line: `/` search, `m` by meaning, `a` ask, Enter open, `t` thread,
`f` all mail with the sender, `L` labels, `e` all labels, `S` space, `r` recently opened, `p` people, `l` lists,
`T` topics, `o` order, `q` back). `web` serves a local page on 127.0.0.1 and prints a secret
link to open; from another computer use `ssh -L 8770:127.0.0.1:8770 host` and open the same link. Neither shows
mail HTML (it is turned into text, so no remote image or tracker is ever loaded); see
[ADR 0004](docs/adr/0004-search-and-local-interfaces.md).

Labels work as in Gmail: several per message, nested with "/" (`Trabajo/Proyecto X`); the folders the mail was
found in are labels too, automatically. Own labels never change the archive. `space` (and the Space tab) shows
where the space goes: by label and folder, sender, year and kind of attachment, and the largest attachments and
messages ([ADR 0007](docs/adr/0007-labels-and-space.md)).

`stats` prints numbers only (no names, addresses, subjects or paths), so its output can be shared.

## How it stores mail

Each copy is stored as a *skeleton*: its bytes with every base64 attachment replaced by a short marker naming the
decoded content by its BLAKE2b hash; the content is stored once in `blobs/`. Every copy is rebuilt and compared with
the original before it is stored, and `verify` rebuilds all of them again. Three messages carrying the same 1 MB file
take about 1 MB. See [ADR 0002](docs/adr/0002-skeletons-and-attachment-store.md).

Dates are checked against the Received headers, damaged copies are merged into the best copy of the same message,
and a reply is linked to its message only if the date, subject or people fit. See
[ADR 0003](docs/adr/0003-dates-duplicates-threads.md).

## Development

```
pip install -e '.[dev]'
python -m pytest -q
```

Tests build synthetic mailboxes with the traps found in old backups (`tests/mailgen.py`); no real mail is used.
Decisions are recorded in [docs/adr](docs/adr/README.md).

## Credits

Ideas from [msgvault](https://github.com/kenn-io/msgvault) (MIT), see [docs/DESIGN.md](docs/DESIGN.md#credits).

## License

MIT, see [LICENSE](LICENSE).
