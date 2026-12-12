# bitácora — notes for Claude

- Local, offline archive of old mail. Start from `docs/DESIGN.md`; decisions are in `docs/adr/`. Open only what the
  task needs.
- Conversation with the owner (Isaac) is in Spanish; code, docs, commits and PRs are in English.
- Never write to a source mailbox or to archivero's database (ADR 0001): sources and inventories are opened read-only.
- No networking code (ADR 0001): `tests/test_offline.py` fails on any network import or `subprocess` (only
  `extract.py` may run `pdftotext`, ADR 0008). Only `web.py` may serve HTTP,
  on 127.0.0.1 only (ADR 0004), and only `model.py` may call a model server: loopback, or a host the owner allowed
  by name (ADR 0006). The model only ever gets excerpts of the messages a question needs.
- Nothing is stored that cannot be rebuilt byte for byte (ADR 0002); removing an attachment never changes a
  skeleton, it goes to the trash first (ADR 0008). Any change to the skeleton format or the
  schema bumps `SCHEMA_VERSION` in `bitacora/store.py` and keeps old archives readable.
- Tests use synthetic mail only (`tests/mailgen.py`); nothing from real mailboxes goes into the repo.
- Run `python -m pytest -q` before committing. No third-party runtime dependencies (stdlib curses, http.server, sqlite3 FTS5); numpy is optional
  (`[model]`) and everything must work without it.
- A new or changed decision gets a new ADR (copy `docs/adr/0000-template.md`, next number, add it to the index);
  never rewrite an accepted one — supersede it.
- One PR per milestone; README and docs updated in the same PR.
- Commits as `Isaac Agudo <isaacagudo@users.noreply.github.com>`.
