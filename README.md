# bitácora

A local, offline archive of old mail. bitácora reads the mailboxes left in old backups (Thunderbird profiles, mbox
and Eudora `.mbx` files, Apple Mail `.emlx`, maildir, loose `.eml`, and those inside zip files), keeps every copy
byte for byte with each attachment stored only once, and works out which messages are the same, when each was really
sent and which ones really answer each other. It never changes the mailboxes it reads, and it has no network code:
no IMAP, no cloud, no telemetry.

Search, a text interface for use over ssh, a local web interface and questions to a local model come in the next
milestones (see [docs/DESIGN.md](docs/DESIGN.md)).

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
```

Set `BITACORA_ARCHIVE` to skip `--archive`. With an [archivero](https://github.com/isaacagudo/archivero) inventory,
`bitacora import --inventory inventory.db` reads the mailboxes it found (the inventory is opened read-only).

`check` is meant for freeing space on a mail server: export the folders with your mail program, import them, check
the export (exit status 0 means every message is in the archive), make a backup, and only then delete on the server.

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
