# Architecture decision records

One file per decision: the context, what was decided and what follows. A record is not rewritten when the decision
changes; a new record supersedes it and the old one's status points to the new one. Copy
[0000-template.md](0000-template.md) to start a new one. *Proposed* means decided but not implemented yet.

| ADR | Decision | Status |
| --- | --- | --- |
| [0001](0001-read-only-and-offline.md) | Read-only on the sources, and no network | Accepted |
| [0002](0002-skeletons-and-attachment-store.md) | Every copy kept byte for byte, attachments stored once | Accepted |
| [0003](0003-dates-duplicates-threads.md) | Dates, duplicates and threads checked, not trusted | Accepted |
| [0004](0004-search-and-local-interfaces.md) | Search index and two local interfaces on one query layer | Accepted |
| [0005](0005-recently-opened-and-forgiving-search.md) | Recently opened messages first, and a forgiving search | Accepted |
| [0006](0006-local-model-as-librarian.md) | A local model as librarian: search by meaning, topics and cited answers | Accepted |
| [0007](0007-labels-and-space.md) | Labels as in Gmail, and an audit of where the space goes | Accepted |
| [0008](0008-remove-attachments-keep-mail.md) | Remove attachments and keep the mail, with a trash period and a text in their place | Accepted |
| [0009](0009-mail-from-archivero-and-receipts.md) | Mail handed over by archivero, read in batches, and a receipt handed back | Accepted |
| [0010](0010-outlook-express-and-outlook-msg.md) | Outlook Express folders read as they are, Outlook `.msg` items converted and kept | Accepted |
