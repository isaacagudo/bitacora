"""Command line: bitacora [--archive DIR] <command> ..."""

import argparse
import os
import sys

from . import __version__, analyze, importer, ops, search
from .store import Archive

DEFAULT_ARCHIVE = "~/bitacora"


def _archive(args, create=False):
    return Archive(args.archive, create=create)


def cmd_init(args):
    a = _archive(args, create=True)
    print("Archive ready in %s" % a.path)
    a.close()


def cmd_import(args):
    if not args.paths and not args.inventory:
        sys.exit("Give folders or files to read, or --inventory with an archivero database.")
    a = _archive(args, create=True)
    if args.inventory:
        specs, later = importer.inventory_sources(args.inventory, args.paths or None)
        if later:
            print("Mailboxes inside archives not read yet (formats other than zip): %s" % later)
    else:
        specs = importer.find_sources(args.paths)
    importer.import_sources(a, specs, force=args.force)
    merged = analyze.analyze(a.con)
    print("Analysis done (%d damaged copies merged into a better one)." % merged)
    search.index(a, quiet=False)
    a.close()


def cmd_analyze(args):
    a = _archive(args)
    print("Analysis done (%d damaged copies merged into a better one)." % analyze.analyze(a.con))
    a.close()


def cmd_index(args):
    a = _archive(args)
    if args.rebuild:
        a.con.execute("DELETE FROM search_fts")
        a.con.execute("DELETE FROM search_ids")
    n = search.index(a, quiet=False)
    print("Search index up to date (%d added)." % n)
    a.close()


def _line(r, width=150):
    who = r["sender_name"] or r["sender"] or "-"
    flags = ("@" if r["n_attachments"] else " ") + ("x" if r["deleted"] else " ")
    return ("%-10s %-24.24s %s %s  %s" % ((r["date"] or "undated")[:10], who, flags, r["hash"][:10],
                                          r["subject"] or "(no subject)"))[:width]


def cmd_search(args):
    a = _archive(args)
    q = " ".join(args.query)
    try:
        rows = search.search(a.con, q, limit=args.limit, order=args.order)
        total = search.count(a.con, q)
    except (ValueError, Exception) as err:
        sys.exit("Search not understood: %s" % err)
    for r in rows:
        print(_line(r))
        if args.snippets and r["snippet"]:
            print("            " + " ".join(r["snippet"].split())[:140])
    print("%d of %d messages." % (len(rows), total))
    a.close()


def cmd_people(args):
    a = _archive(args)
    for p in search.people(a.con, args.query or "", limit=args.limit, order=args.order):
        print("%-36.36s %-28.28s from %-5d to %-5d %s .. %s" % (p["address"], p["name"] or "", p["n_from"],
                                                               p["n_to"], (p["first"] or "-")[:10],
                                                               (p["last"] or "-")[:10]))
    a.close()


def cmd_lists(args):
    a = _archive(args)
    for li in search.lists(a.con):
        print("%-50.50s %5d messages %4d senders  %s .. %s" % (li["list_id"], li["n"], li["senders"],
                                                             (li["first"] or "-")[:10], (li["last"] or "-")[:10]))
    a.close()


def cmd_owner(args):
    a = _archive(args)
    if args.addresses:
        a.set_meta("owner", ",".join(x.lower() for x in args.addresses))
        search.refresh_people(a.con)
        a.con.commit()
    print("Owner addresses: %s" % (", ".join(search.owner_addresses(a.con)) or "(none found)"))
    a.close()


def cmd_tui(args):
    from . import tui
    a = _archive(args)
    tui.run(a, " ".join(args.query))
    a.close()


def cmd_web(args):
    from . import web
    a = _archive(args)
    web.serve(a, port=args.port, open_token=not args.no_token)


def cmd_check(args):
    a = _archive(args)
    total, found, missing = ops.check(a, args.paths, show=args.show)
    a.close()
    sys.exit(1 if missing else 0)


def cmd_export(args):
    a = _archive(args)
    sel = dict(source=args.source, folder=args.folder, with_hidden=args.all, with_deleted=args.with_deleted)
    if args.format == "mbox":
        ops.export_mbox(a, args.out, **sel)
    else:
        ops.export_eml(a, args.out, **sel)
    a.close()


def cmd_verify(args):
    a = _archive(args)
    problems = ops.verify(a)
    a.close()
    sys.exit(1 if problems else 0)


def cmd_backup(args):
    a = _archive(args)
    problems = ops.backup(a, args.dest)
    a.close()
    sys.exit(1 if problems else 0)


def cmd_stats(args):
    a = _archive(args)
    ops.stats(a)
    a.close()


def cmd_sources(args):
    a = _archive(args)
    for row in a.con.execute(
            "SELECT id, format, status, n_copies, n_unique, n_elsewhere, n_deleted, date_min, date_max, path, "
            "inner_path FROM sources ORDER BY path, inner_path, id"):
        sid, fmt, st, nc, nu, ne, nd, dmin, dmax, path, inner = row
        print("%4d %-7s %-6s copies %-6s unique %-6s elsewhere %-6s deleted %-5s %s .. %s  %s%s" % (
            sid, fmt, st, nc, nu, ne, nd, (dmin or "-")[:10], (dmax or "-")[:10], path, "!" + inner if inner else ""))
    a.close()


def cmd_show(args):
    a = _archive(args)
    rows = a.con.execute("SELECT c.skeleton FROM copies c JOIN messages m ON m.hash=c.hash WHERE m.hash LIKE ? "
                         "ORDER BY c.deleted, coalesce(c.damage,'')<>'' LIMIT 2", (args.hash + "%",)).fetchall()
    if not rows:
        sys.exit("No message with a hash starting %s" % args.hash)
    sys.stdout.buffer.write(a.rebuild_copy(rows[0][0]))
    a.close()


def main(argv=None):
    p = argparse.ArgumentParser(prog="bitacora", description="A local, offline archive of old mail.")
    p.add_argument("--version", action="version", version="bitacora " + __version__)
    p.add_argument("--archive", default=os.environ.get("BITACORA_ARCHIVE", DEFAULT_ARCHIVE),
                   help="archive folder (default $BITACORA_ARCHIVE or %s)" % DEFAULT_ARCHIVE)
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init", help="create an empty archive")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("import", help="read mailboxes (never changed) and store their messages")
    s.add_argument("paths", nargs="*", help="folders or files: Thunderbird profiles, mbox, .mbx, emlx, maildir, "
                                            ".eml, zip")
    s.add_argument("--inventory", metavar="DB", help="take the mailboxes an archivero inventory found (read-only); "
                                                     "paths, if given, limit it to those folders")
    s.add_argument("--force", action="store_true", help="read sources again even if unchanged")
    s.set_defaults(func=cmd_import)

    s = sub.add_parser("analyze", help="redo dates, duplicates and threads (import does it already)")
    s.set_defaults(func=cmd_analyze)

    s = sub.add_parser("index", help="bring the search index up to date (import does it already)")
    s.add_argument("--rebuild", action="store_true", help="build it again from scratch")
    s.set_defaults(func=cmd_index)

    s = sub.add_parser("search", help="search messages; `bitacora search --help` for the syntax",
                       description=search.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s.add_argument("query", nargs="*")
    s.add_argument("--order", choices=("relevance", "newest", "oldest"),
                   help="default: relevance with words, newest without; oldest = who wrote first")
    s.add_argument("--limit", type=int, default=50)
    s.add_argument("--snippets", action="store_true", help="show where the words were found")
    s.set_defaults(func=cmd_search)

    s = sub.add_parser("people", help="people in the archive, most messages first")
    s.add_argument("query", nargs="?", help="part of a name or address")
    s.add_argument("--order", choices=("messages", "first", "last", "name"), default="messages")
    s.add_argument("--limit", type=int, default=100)
    s.set_defaults(func=cmd_people)

    s = sub.add_parser("lists", help="mailing lists in the archive")
    s.set_defaults(func=cmd_lists)

    s = sub.add_parser("owner", help="show or set the archive owner's addresses (left out of people)")
    s.add_argument("addresses", nargs="*")
    s.set_defaults(func=cmd_owner)

    s = sub.add_parser("tui", help="text interface (works over ssh)")
    s.add_argument("query", nargs="*", help="search to start with")
    s.set_defaults(func=cmd_tui)

    s = sub.add_parser("web", help="local web interface on 127.0.0.1 (over ssh: ssh -L PORT:127.0.0.1:PORT)")
    s.add_argument("--port", type=int, default=8770)
    s.add_argument("--no-token", action="store_true", help="do not require the secret link (any local user of "
                                                            "this machine could then read the archive)")
    s.set_defaults(func=cmd_web)

    s = sub.add_parser("check", help="is every message under these paths in the archive? (exit 1 if not)")
    s.add_argument("paths", nargs="+")
    s.add_argument("--show", type=int, default=20, help="missing messages to list (default 20)")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("export", help="write messages out as one mbox file or .eml files")
    s.add_argument("format", choices=("mbox", "eml"))
    s.add_argument("out", help="mbox file to create, or folder for .eml files")
    s.add_argument("--source", type=int, help="only messages of this source (see `sources`)")
    s.add_argument("--folder", help="only messages from mail folders with this name (Inbox, Sent...)")
    s.add_argument("--all", action="store_true", help="also damaged copies merged into a better one")
    s.add_argument("--with-deleted", action="store_true", help="also messages whose every copy is marked deleted")
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("verify", help="rebuild every stored copy and check every attachment (exit 1 if not OK)")
    s.set_defaults(func=cmd_verify)

    s = sub.add_parser("backup", help="copy the archive to a folder (incremental) and verify the copy")
    s.add_argument("dest")
    s.set_defaults(func=cmd_backup)

    s = sub.add_parser("stats", help="numbers only, no names, addresses, subjects or paths: safe to share")
    s.set_defaults(func=cmd_stats)

    s = sub.add_parser("sources", help="list what was read, with counts")
    s.set_defaults(func=cmd_sources)

    s = sub.add_parser("show", help="print a stored message exactly as it was read")
    s.add_argument("hash", help="message hash or its first characters")
    s.set_defaults(func=cmd_show)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
