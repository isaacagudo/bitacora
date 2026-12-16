<p align="center">
  <img src="docs/img/banner.svg" alt="bitácora" width="820">
</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-23395b">
  <img alt="No required dependencies" src="https://img.shields.io/badge/dependencies-none-3fa37a">
  <img alt="Read-only" src="https://img.shields.io/badge/mailboxes-read--only-1f2937">
  <img alt="No network" src="https://img.shields.io/badge/network-none-3f8f9c">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-e8a33d">
  <img alt="MIT license" src="https://img.shields.io/badge/license-MIT-6b7280">
</p>

<p align="center">
  <b>A Thunderbird profile on an old disk. Apple Mail in a zip. The same Inbox copied to three backups.</b><br>
  bitácora keeps every message once, byte for byte, finds it again by words, people or meaning,<br>
  and shows where the space goes. <b>It never changes a mailbox and never connects anywhere.</b>
</p>

<p align="center"><sub><i>bitácora</i> /biˈta.ko.ɾa/ is Spanish for a ship's logbook (<i>cuaderno de bitácora</i>),
the record of everything that happened on board.</sub></p>

---

## ✨ What it does

| | | |
|---|---|---|
| 📬 **Every mailbox of every backup** | Thunderbird and Netscape folders, mbox and Eudora `.mbx`, Apple Mail `.emlx`, maildir, MH, loose `.eml`, also inside zip files | ✅ M1 |
| 🪟 **Outlook Express and Outlook** | Outlook Express `.dbx` folders read as they are; Outlook `.msg` items turned into messages you can search and export, with each `.msg` also kept byte for byte | ✅ M8 |
| 🗄️ **Handed over by archivero** | The mailboxes an [archivero](https://github.com/isaacagudo/archivero) inventory found, also inside tarballs and disk images through its inbox folder, read in batches; a receipt of what is held in full lets archivero offer to delete it from the backup, file by file | ✅ M7 |
| 🧬 **Each copy byte for byte, each attachment once** | Every copy is kept exactly as read; each attachment is stored once however many messages carry it, and `verify` rebuilds and checks every copy | ✅ M1 |
| 🕵️ **Dates, duplicates and threads checked** | The real date from the Received headers when the sender's clock was wrong, damaged copies merged into the best one, replies linked only when the subject or the people fit | ✅ M1 |
| ✅ **Safe to delete elsewhere** | `check` says whether every message of an export is in the archive before you delete it on the server; `backup` copies the archive and verifies the copy | ✅ M1 |
| 🔎 **Search that finds it** | Words with accents and plurals forgiven, `from:` `to:` `subject:` `file:` `list:` `has:pdf` `after:` `size:>5M`… Gmail-style; what you opened lately comes first, and when no message has all the words, those with some are shown | ✅ M2, M3 |
| 👥 **People and mailing lists** | Everyone you wrote to or heard from, with first and last message; mailing lists by List-Id | ✅ M2 |
| 🖥️ **Text and web interfaces** | A terminal interface that works over ssh, and a local web page on 127.0.0.1 that never renders mail HTML | ✅ M2 |
| 🤖 **A local model as librarian** | Search by meaning, topics, and questions answered citing the messages used (Ollama or a server you allow); never trained on your mail | ✅ M3 |
| 🏷️ **Labels as in Gmail** | Several per message, nested (`Trabajo/Proyecto X`); the folders the mail was found in are labels too | ✅ M4 |
| 📊 **Where the space goes** | By label and folder, sender, year and kind of attachment; the largest attachments and messages | ✅ M4 |
| ✂️ **Attachments out, mail kept** | Take large attachments out, save a checked copy if you want, and keep their text or a summary by the model in their place; a trash period and restore before anything is deleted | ✅ M5 |
| 🧑‍🤝‍🧑 **One person, many addresses** | One person across addresses and names; text of every attachment indexed | M6 |

## 🖼️ What it looks like

<p align="center">
  <img src="docs/img/search.png" alt="bitácora web page: labels and folders, the results of a search and a message with its labels and copies" width="820">
</p>

<p align="center">
  <img src="docs/img/attachments.png" alt="a message whose attachment was removed, with its text in its place, and the panel to remove another" width="820">
</p>

<p align="center">
  <img src="docs/img/space.png" alt="the Space tab: labels and folders, senders, years and kinds of attachment with their sizes" width="820">
</p>

<p align="center">
  <img src="docs/img/ask.png" alt="a question answered by the local model, citing the messages it used" width="820">
</p>

<sub>Screenshots from synthetic mailboxes (`tests/mailgen.py`), with the traps found in old backups: the same Inbox in
two profiles, a damaged copy, a sender's clock in 2031, a Message-ID reused by another message, a zip inside a zip.</sub>

## 🚀 Quick start

Not on PyPI yet. Python 3.10+, no other dependencies:

```bash
pip install git+https://github.com/isaacagudo/bitacora

bitacora --archive ~/bitacora import /media/old-disk/Users/me/AppData/Roaming/Thunderbird ~/old-mail.zip
bitacora --archive ~/bitacora web          # prints a link to http://127.0.0.1:8770
bitacora --archive ~/bitacora tui          # the same in the terminal, also over ssh
```

Set `BITACORA_ARCHIVE` to skip `--archive`.

With [archivero](https://github.com/isaacagudo/archivero), every mailbox of a backup, also inside tarballs and
disk images ([ADR 0009](docs/adr/0009-mail-from-archivero-and-receipts.md)):

```bash
archivero mail --db inventory.db --archives       # find and mark the mailboxes
archivero mail stage inbox --db inventory.db      # copy those inside archives to an inbox folder
bitacora import --inventory inventory.db --inbox inbox --max-gb 5    # in batches; run again to go on
bitacora sources --pending --inventory inventory.db --inbox inbox
bitacora backup /Volumes/Other/bitacora           # the mail in two places
bitacora receipt receipt.json                     # what is held in full
archivero mail release receipt.json --db inventory.db --inbox inbox
archivero mail prune receipt.json --db inventory.db   # deletes from the backup, asking for each file
```

The inventory and the inbox are only read. The receipt lists a mailbox only if it was read before a verified
backup, has not changed since, and every one of its messages is in the archive.

From the command line:

```bash
bitacora search cena from:ana after:2003
bitacora search --order oldest informe has:pdf       # who first wrote to me about…
bitacora people
bitacora label add "Trabajo/Proyecto X" from:ana subject:proyecto
bitacora space
bitacora remove has:pdf before:2006 --kind pdf --larger 2M            # shows what it would free
bitacora remove has:pdf before:2006 --kind pdf --larger 2M --replace extract --detach ~/old-pdfs --yes
bitacora trash
bitacora check ~/exported-from-server.mbox           # exit status 0: every message is in the archive
bitacora backup /media/backup-disk/bitacora
bitacora verify
bitacora stats                                       # numbers only, safe to share
```

Optional local model ([Ollama](https://ollama.com), changeable with `bitacora model`):

```bash
ollama pull qwen3-embedding:0.6b
ollama pull qwen3.5:9b
pip install 'bitacora[model] @ git+https://github.com/isaacagudo/bitacora'
bitacora model --test
bitacora embed
bitacora topics --build
bitacora ask "who first wrote to me about the trip?"
bitacora search --meaning "invoice for the flat" after:2003
```

The model only gets excerpts of the messages a question needs, at 127.0.0.1 unless you allow another host by name
([ADR 0006](docs/adr/0006-local-model-as-librarian.md)). Optional: `pdftotext` (poppler) reads PDFs better when
attachments are replaced by their text.

In the text interface: `/` search, `m` by meaning, `a` ask, Enter open, `t` thread, `f` all mail with the sender,
`L` labels, `x` remove attachments, `R` restore them, `e` all labels, `S` space, `r` recently opened, `p` people,
`l` lists, `T` topics, `o` order, `q` back. From another computer: `ssh -L 8770:127.0.0.1:8770 host` and open the
printed link.

## 🧭 How it works

```mermaid
flowchart LR
    B[(Old backups<br/>profiles · mbox · emlx · dbx · msg · zip)] -->|read only| I[bitacora import]
    I --> S[(Skeletons<br/>each copy, attachments cut out)]
    I --> BL[(blobs/<br/>each attachment once)]
    S --> A[Analysis<br/>dates · duplicates · threads]
    A --> Q[Search · people · labels · space]
    Q <--> UI[Text interface · web page on 127.0.0.1]
    Q <-.->|optional, local| M[Model<br/>meaning · topics · answers]
```

- **Skeletons and blobs.** Each copy is stored as a *skeleton*: its bytes with every base64 attachment replaced by
  a short marker naming the content by its BLAKE2b hash; the content goes once to `blobs/`. Every copy is rebuilt
  and compared with the original before it is stored ([ADR 0002](docs/adr/0002-skeletons-and-attachment-store.md)).
- **Evidence, not headers taken on trust.** Dates are checked against the Received headers, damaged copies are
  merged into the best copy of the same message, and a reply is linked to its message only if the subject or the
  people fit ([ADR 0003](docs/adr/0003-dates-duplicates-threads.md)).
- **One query layer.** The command line, the text interface and the web page use the same search, with an FTS5
  index and Gmail-like filters ([ADR 0004](docs/adr/0004-search-and-local-interfaces.md)).
- **Removing is reversible.** A removed attachment goes to a trash for 30 days; skeletons never change, so every view
  and export shows a short text attachment in its place, with its text or summary
  ([ADR 0008](docs/adr/0008-remove-attachments-keep-mail.md)).

## 🛡️ Safety promise

- bitácora **never writes to a mailbox** or to archivero's database: sources, inventories and inboxes are opened
  read-only. Deleting mail from a backup is archivero's `mail prune`, from bitácora's receipt, one file at a time.
  It writes only to its archive folder and to the export or backup paths you name, never over a file.
- **No network code**: no IMAP, no cloud, no telemetry, no update checks. A test fails if any module imports a
  networking library; the web page listens on 127.0.0.1 only, and the model client refuses any host but this machine
  unless you allow one by name.
- **Nothing stored that cannot be given back**: `verify` rebuilds every copy byte for byte; `backup` copies the
  archive and verifies the copy.
- **Deleting is the last step**: removing an attachment shows a plan first, keeps a trash period, and `purge` (the
  only command that deletes) runs only from the command line.

## 🗺️ Roadmap

| Milestone | What | |
|---|---|---|
| M1 | Archive and import: readers, skeletons and attachment store, dates, duplicates and threads, check, export, verify, backup, stats | ✅ |
| M2 | Search (FTS5, Gmail-like filters), people and mailing lists, text and web interfaces | ✅ |
| M3 | Recently opened first, forgiving search; local model: search by meaning, topics, answers with citations | ✅ |
| M4 | Labels as in Gmail (own and folder), sizes, filters by size, space audit | ✅ |
| M5 | Remove attachments and keep the mail: text or summary in their place, checked copy, trash, restore | ✅ |
| M6 | One person across addresses; text of every attachment indexed; better topic names | |
| M7 | Mail from archivero: its list of mailboxes and its inbox for those inside archives and disk images, batches, receipts | ✅ |
| M8 | Outlook Express `.dbx` folders and Outlook `.msg` items (converted, the file kept byte for byte) | ✅ |
| Later | Outlook PST/OST and Outlook for Mac `.olm` (archivero already finds them) | |

Details in [`docs/DESIGN.md`](docs/DESIGN.md#milestones).

## 📚 Documentation

| Document | What it covers |
|---|---|
| [docs/DESIGN.md](docs/DESIGN.md) | Overview: principles, the archive, reading mail, analysis, search, labels, removing attachments, the model, commands |
| [docs/adr/](docs/adr/README.md) | Architecture decision records: what was decided and why |

## 🤝 Contributing

```bash
pip install -e '.[dev]'
python -m pytest -q
```

Tests build synthetic mailboxes with the traps found in old backups (`tests/mailgen.py`); no real mail is used. CI
runs them on Python 3.10 without numpy and on 3.13 with it.

## 🙏 Credits

Ideas from [msgvault](https://github.com/kenn-io/msgvault) (MIT): keeping the raw message, a content-addressed
attachment store, SQLite FTS5 search, and a terminal and a web interface over one archive. bitácora shares no code
with it; see [docs/DESIGN.md](docs/DESIGN.md#credits).

## 📄 License

[MIT](LICENSE) © 2026 Isaac Agudo
