"""Text interface (ADR 0004): standard-library curses, so it runs in any terminal, also over ssh.

Screens: a list of messages (a search), one message, people, mailing lists. Keys are shown on the bottom line.
"""

import curses
import textwrap
import time

from . import history, labels, search, view
from .space import human

HELP = {
    "list": "/ search  m meaning  a ask  Enter open  o order  L label all  e labels  S space  r recent  p people  "
            "l lists  T topics  q back",
    "labels": "Enter its mail  o order by size/name  q back",
    "space": "↑↓ scroll  x remove an attachment (by its hash)  q back",
    "answer": "↑↓ choose a source  Enter open it  a ask again  q back",
    "topics": "Enter its mail  q back",
    "message": "↑↓ scroll  t thread  f mail with sender  L labels  x remove attachments  R restore them  q back",
    "people": "/ filter  Enter their mail (oldest first)  o order  q back",
    "lists": "Enter its mail  q back",
}
ORDERS = ("relevance", "newest", "oldest", "seen", "largest")
PEOPLE_ORDERS = ("messages", "first", "last", "name")


def _put(win, y, x, text, attr=0):
    h, w = win.getmaxyx()
    if 0 <= y < h and x < w:
        try:
            win.addnstr(y, x, text.replace("\t", " "), max(0, w - x - (1 if y == h - 1 else 0)), attr)
        except curses.error:
            pass


class Screen:
    kind = "list"

    def __init__(self, app):
        self.app = app
        self.pos = 0
        self.top = 0

    def rows(self):
        return []

    def title(self):
        return ""

    def line(self, row, width):
        return str(row)

    def draw(self, win):
        h, w = win.getmaxyx()
        rows = self.rows()
        body = h - 2
        if self.pos >= len(rows):
            self.pos = max(0, len(rows) - 1)
        if self.pos < self.top:
            self.top = self.pos
        elif self.pos >= self.top + body:
            self.top = self.pos - body + 1
        _put(win, 0, 0, self.title().ljust(w), curses.A_REVERSE)
        for i in range(body):
            j = self.top + i
            if j >= len(rows):
                break
            _put(win, i + 1, 0, self.line(rows[j], w).ljust(w), curses.A_REVERSE if j == self.pos and
                 self.kind != "message" else 0)
        _put(win, h - 1, 0, (self.app.status or HELP[self.kind])[:w - 1], curses.A_DIM)

    def key(self, k):
        rows = self.rows()
        h = self.app.win.getmaxyx()[0] - 2
        if k in (curses.KEY_DOWN, "j"):
            self.pos = min(len(rows) - 1, self.pos + 1)
        elif k in (curses.KEY_UP, "k"):
            self.pos = max(0, self.pos - 1)
        elif k in (curses.KEY_NPAGE, " "):
            self.pos = min(len(rows) - 1, self.pos + h)
        elif k == curses.KEY_PPAGE:
            self.pos = max(0, self.pos - h)
        elif k in (curses.KEY_HOME, "g"):
            self.pos = 0
        elif k in (curses.KEY_END, "G"):
            self.pos = max(0, len(rows) - 1)
        else:
            return False
        return True


class ListScreen(Screen):
    kind = "list"
    PAGE = 300

    def __init__(self, app, query, order=None, label=None, rows=None):
        super().__init__(app)
        self.query, self.order, self.label = query, order, label
        self.fixed = rows is not None
        if self.fixed:
            self.items, self.total, self.relaxed, self.error = rows, len(rows), False, None
        else:
            self.load()

    def load(self):
        if self.fixed:
            return
        try:
            res = search.find(self.app.con, self.query, limit=self.PAGE, order=self.order)
            self.items, self.total, self.relaxed = res["rows"], res["total"], res["relaxed"]
            self.error = None
        except Exception as err:
            self.items, self.total, self.relaxed, self.error = [], 0, False, str(err)

    def rows(self):
        if not self.fixed and self.pos >= len(self.items) - 20 and len(self.items) < self.total:
            self.items += search.search(self.app.con, self.query, limit=self.PAGE, offset=len(self.items),
                                        order=self.order, relax=self.relaxed)
        return self.items

    def title(self):
        if self.fixed:
            return " bitácora · %s · %d messages" % (self.label, self.total)
        order = self.order or ("relevance" if search.has_words(self.query) else "newest")
        if self.error:
            return " bitácora · %s · not understood: %s" % (self.query, self.error)
        some = " (none has all the words: these have some)" if self.relaxed else ""
        return " bitácora · %s · %d messages%s · %s" % (self.label or self.query or "all mail", self.total, some,
                                                        order)

    def line(self, r, w):
        who = r["sender_name"] or r["sender"] or "-"
        mark = ("@" if r["n_attachments"] else " ") + ("x" if r["deleted"] else " ") + ("*" if r["last_seen"]
                                                                                          else " ")
        return " %-10s  %-22.22s %s %8s  %s" % ((r["date"] or "undated")[:10], who, mark, human(r.get("size")),
                                               r["subject"] or "(no subject)")

    def key(self, k):
        if super().key(k):
            return True
        if k in ("\n", curses.KEY_ENTER) and self.items:
            self.app.push(MessageScreen(self.app, self.items[self.pos]["hash"]))
        elif k == "/":
            q = self.app.ask("Search: ", self.query)
            if q is not None:
                self.app.push(ListScreen(self.app, q))
        elif k == "L" and self.items:
            n = self.total
            if self.app.ask("Label all %d messages of this list? (y/n) " % n) in ("y", "s", "Y", "S"):
                hashes = [r["hash"] for r in search.search(self.app.con, self.query, limit=10_000_000,
                                                           relax=self.relaxed)] if not self.fixed else \
                    [r["hash"] for r in self.items]
                self.app.edit_labels(hashes)
        elif k == "o" and not self.fixed:
            cur = self.order or ("relevance" if search.has_words(self.query) else "newest")
            self.order = ORDERS[(ORDERS.index(cur) + 1) % len(ORDERS)]
            self.pos = self.top = 0
            self.load()
        else:
            return False
        return True


class MessageScreen(Screen):
    kind = "message"

    def __init__(self, app, h):
        super().__init__(app)
        self.h = h
        self.v = view.message_view(app.archive, h)
        history.record(app.con, h, "tui")
        self.width = None
        self.lines = []

    def build(self, w):
        v = self.v
        out = []
        for k in ("Date", "From", "To", "Cc", "Subject", "List-Id"):
            if v["headers"].get(k):
                out += textwrap.wrap("%s: %s" % (k, v["headers"][k]), w - 1, subsequent_indent="    ") or [""]
        labs = labels.of_message(self.app.con, v["hash"])
        out.append("Labels: %s%s" % (", ".join(labs["own"]) or "-", "   (folders: %s)" % ", ".join(labs["folders"])
                                     if labs["folders"] else ""))
        notes = []
        if v["date_flags"]:
            notes.append("date doubtful (%s), shown: %s from %s" % (v["date_flags"], v["date"], v["date_source"]))
        if v["all_deleted"]:
            notes.append("marked deleted in every copy")
        if v["thread_size"] > 1:
            notes.append("thread of %d messages (t)" % v["thread_size"])
        if v["thread_note"]:
            notes.append("links refused: " + v["thread_note"])
        out += ["[" + n + "]" for n in notes]
        out.append("─" * min(w - 1, 80))
        for para in (v["text"] or "").split("\n"):
            out += textwrap.wrap(para, w - 1, replace_whitespace=False, drop_whitespace=True) or [""]
        if v["attachments"]:
            out += ["", "Attachments:"]
            for a in v["attachments"]:
                r = a.get("removed")
                state = ""
                if r:
                    state = "  REMOVED, %s" % ("deleted" if r["purged_at"] else "in the trash until %s" %
                                               time.strftime("%Y-%m-%d", time.localtime(r["purge_after"])))
                out.append("  %s  %s (%s, %s bytes)%s%s" % (a["part"], a["filename"] or "-", a["kind"] or a["mime"],
                                                            a["size"], " cut short" if a["truncated"] else "", state))
                if r and r.get("summary"):
                    out += textwrap.wrap("Summary: " + r["summary"], w - 1, initial_indent="      ",
                                         subsequent_indent="      ")
                if r and r.get("extract"):
                    out += ["      Text (%d characters):" % len(r["extract"])]
                    for para in r["extract"].split("\n")[:400]:
                        out += textwrap.wrap(para, w - 1, initial_indent="        ", subsequent_indent="        ") \
                            or [""]
                for m in a["members"][:50]:
                    out.append("      %s" % m["inner_path"])
        out += ["", "Copies (%d):" % len(v["where"])]
        for c in v["where"]:
            out.append("  %s %s%s%s" % (c["path"], c["locator"], " deleted" if c["deleted"] else "",
                                        " damaged: " + c["damage"] if c["damage"] else ""))
        out.append("  hash " + v["hash"])
        return out

    def rows(self):
        w = self.app.win.getmaxyx()[1]
        if self.width != w:
            self.width, self.lines = w, self.build(w)
        return self.lines

    def title(self):
        return " " + (self.v["subject"] or "(no subject)")

    def line(self, r, w):
        return r

    def draw(self, win):
        h = win.getmaxyx()[0]
        self.top = min(self.pos, max(0, len(self.rows()) - (h - 2)))
        self.pos = self.top
        Screen.draw(self, win)

    def key(self, k):
        if k in (curses.KEY_DOWN, "j"):
            self.pos += 1
            return True
        if super().key(k):
            return True
        if k == "t" and self.v["thread"]:
            self.app.push(ListScreen(self.app, "thread:%s" % self.v["hash"], "oldest",
                                     label="thread of “%s”" % (self.v["subject"] or "")))
        elif k == "L":
            self.app.edit_labels([self.v["hash"]])
            self.width = None
        elif k == "f" and self.v["sender"]:
            self.app.push(ListScreen(self.app, "with:%s" % self.v["sender"], "oldest",
                                     label="mail with %s" % self.v["sender"]))
        elif k == "x":
            todo = [a for a in self.v["attachments"] if a["stored"] == "blob" and not a.get("removed")]
            if not todo:
                self.app.status = "no attachment here can be removed"
                return True
            which = self.app.ask("Remove attachment number (%s, Enter = all): " % " ".join(a["part"] for a in todo))
            if which is None:
                return True
            chosen = [a["hash"] for a in todo if not which.strip() or a["part"] in which.replace(",", " ").split()]
            if self.app.remove_attachments(chosen):
                self.reload()
        elif k == "R":
            from . import detach
            blobs = [a["hash"] for a in self.v["attachments"] if a.get("removed") and not a["removed"]["purged_at"]]
            if blobs and self.app.ask("Restore %d removed attachment(s)? [y/N] " % len(blobs)) in ("y", "Y", "s"):
                done, problems = detach.restore(self.app.archive, blobs)
                self.app.status = "restored %d" % done + ("; problems: %s" % problems if problems else "")
                self.reload()
        else:
            return False
        return True

    def reload(self):
        self.v = view.message_view(self.app.archive, self.h)
        self.width = None


class PeopleScreen(Screen):
    kind = "people"

    def __init__(self, app, q=""):
        super().__init__(app)
        self.q, self.order = q, "messages"
        self.load()

    def load(self):
        self.items = search.people(self.app.con, self.q, limit=5000, order=self.order)

    def rows(self):
        return self.items

    def title(self):
        return " People%s · %d · by %s" % (" matching " + self.q if self.q else "", len(self.items), self.order)

    def line(self, p, w):
        return " %-30.30s %-30.30s %5d sent %5d received  %s .. %s" % (
            p["name"] or "", p["address"], p["n_from"], p["n_to"], (p["first"] or "-")[:10], (p["last"] or "-")[:10])

    def key(self, k):
        if super().key(k):
            return True
        if k in ("\n", curses.KEY_ENTER) and self.items:
            p = self.items[self.pos]
            self.app.push(ListScreen(self.app, "with:%s" % p["address"], "oldest",
                                     label="mail with %s" % (p["name"] or p["address"])))
        elif k == "/":
            q = self.app.ask("Person: ", self.q)
            if q is not None:
                self.q, self.pos = q, 0
                self.load()
        elif k == "o":
            self.order = PEOPLE_ORDERS[(PEOPLE_ORDERS.index(self.order) + 1) % len(PEOPLE_ORDERS)]
            self.load()
        else:
            return False
        return True


class ListsScreen(Screen):
    kind = "lists"

    def __init__(self, app):
        super().__init__(app)
        self.items = search.lists(app.con, limit=5000)

    def rows(self):
        return self.items

    def title(self):
        return " Mailing lists · %d" % len(self.items)

    def line(self, li, w):
        return " %-50.50s %6d messages %5d senders  %s .. %s" % (li["list_id"], li["n"], li["senders"],
                                                               (li["first"] or "-")[:10], (li["last"] or "-")[:10])

    def key(self, k):
        if super().key(k):
            return True
        if k in ("\n", curses.KEY_ENTER) and self.items:
            self.app.push(ListScreen(self.app, "list:%s" % self.items[self.pos]["list_id"]))
            return True
        return False


class AnswerScreen(Screen):
    kind = "answer"

    def __init__(self, app, question, res):
        super().__init__(app)
        self.question, self.res = question, res
        self.width = None

    def rows(self):
        w = self.app.win.getmaxyx()[1]
        if self.width != w:
            self.width = w
            lines = [("", None)]
            for para in self.res["answer"].split("\n"):
                lines += [(x, None) for x in (textwrap.wrap(para, w - 2) or [""])]
            lines += [("", None), ("Sources (* = cited):", None)]
            for src in self.res["sources"]:
                lines.append(("%s[%d] %s  %-22.22s %s" % ("*" if src.get("cited") else " ", src["n"],
                                                        (src["date"] or "undated")[:10],
                                                        src["sender_name"] or src["sender"] or "-",
                                                        src["subject"] or ""), src["hash"]))
            self.lines = lines
            self.pos = next((i for i, (_, h) in enumerate(lines) if h), 0)
        return self.lines

    def title(self):
        return " Question: " + self.question

    def line(self, r, w):
        return " " + r[0]

    def key(self, k):
        if super().key(k):
            return True
        if k in ("\n", curses.KEY_ENTER):
            h = self.lines[self.pos][1] if self.lines else None
            if h:
                self.app.push(MessageScreen(self.app, h))
            return True
        return False


class TopicsScreen(Screen):
    kind = "topics"

    def __init__(self, app):
        super().__init__(app)
        from . import meaning
        self.items = meaning.topics(app.con)

    def rows(self):
        return self.items

    def title(self):
        return " Topics · %d%s" % (len(self.items), "" if self.items else " · build them: bitacora embed, "
                                                                          "then bitacora topics --build")

    def line(self, t, w):
        return " %-36.36s %6d messages  %s .. %s  %s" % (t["label"], t["n"], (t["first"] or "-")[:10],
                                                         (t["last"] or "-")[:10], t["words"])

    def key(self, k):
        if super().key(k):
            return True
        if k in ("\n", curses.KEY_ENTER) and self.items:
            t = self.items[self.pos]
            self.app.push(ListScreen(self.app, "topic:%d" % t["id"], label="topic “%s”" % t["label"]))
            return True
        return False


class LabelsScreen(Screen):
    kind = "labels"

    def __init__(self, app):
        super().__init__(app)
        self.by_size = False
        self.load()

    def load(self):
        self.items = labels.all_labels(self.app.con)
        if self.by_size:
            self.items.sort(key=lambda e: -e["size"])

    def rows(self):
        return self.items

    def title(self):
        return " Labels · %d (own, then folders)%s" % (len(self.items), " · by size" if self.by_size else "")

    def line(self, e, w):
        name = ("  " * e["label"].count("/") + e["label"].rsplit("/", 1)[-1]) if not self.by_size else e["label"]
        return " %-6s %-40.40s %7d messages %10s  attachments %10s" % (e["kind"], name, e["n"], human(e["size"]),
                                                                     human(e["attachments"]))

    def key(self, k):
        if super().key(k):
            return True
        if k in ("\n", curses.KEY_ENTER) and self.items:
            e = self.items[self.pos]
            self.app.push(ListScreen(self.app, 'label:"%s"' % e["label"], label="label %s" % e["label"]))
        elif k == "o":
            self.by_size = not self.by_size
            self.load()
        else:
            return False
        return True


class SpaceScreen(Screen):
    kind = "space"

    def __init__(self, app):
        super().__init__(app)
        import contextlib
        import io
        from . import space
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            space.print_report(space.report(app.archive))
        self.lines = buf.getvalue().split("\n")

    def rows(self):
        return self.lines

    def title(self):
        return " Space"

    def line(self, r, w):
        return r

    def draw(self, win):
        MessageScreen.draw(self, win)

    def key(self, k):
        if k in (curses.KEY_DOWN, "j"):
            self.pos += 1
            return True
        if k == "x":
            h = self.app.ask("Attachment hash to remove (from the list above): ")
            if h and len(h.strip()) >= 6:
                rows = self.app.con.execute("SELECT DISTINCT hash FROM attachments WHERE hash LIKE ?",
                                            (h.strip().lower() + "%",)).fetchall()
                if len(rows) != 1:
                    self.app.status = "%d attachments match: type more of the hash" % len(rows)
                elif self.app.remove_attachments([rows[0][0]]):
                    self.__init__(self.app)
            return True
        return super().key(k)


class App:
    def __init__(self, archive, win):
        self.archive, self.con, self.win = archive, archive.con, win
        self.stack = []
        self.status = ""

    def push(self, s):
        self.stack.append(s)

    def ask(self, prompt, initial=""):
        """A line of input on the bottom line; None if Esc."""
        buf = list(initial)
        curses.curs_set(1)
        try:
            while True:
                h, w = self.win.getmaxyx()
                text = prompt + "".join(buf)
                _put(self.win, h - 1, 0, text[-(w - 2):].ljust(w - 1))
                self.win.move(h - 1, min(len(text), w - 2))
                k = self.win.get_wch()
                if k in ("\n", "\r", curses.KEY_ENTER):
                    return "".join(buf)
                if k == "\x1b":
                    return None
                if k in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                    if buf:
                        buf.pop()
                elif k == "\x15":            # Ctrl-U
                    buf = []
                elif isinstance(k, str) and k.isprintable():
                    buf.append(k)
        finally:
            curses.curs_set(0)

    def edit_labels(self, hashes):
        """+Name adds, -Name removes, several separated by commas: '+Viajes/2004, -Pendiente'."""
        text = self.ask("Labels (+add -remove, commas): ")
        if not text:
            return
        done = []
        try:
            for item in text.split(","):
                item = item.strip()
                if not item:
                    continue
                if item.startswith("-"):
                    labels.remove(self.con, item[1:], hashes)
                    done.append("-" + labels.clean(item[1:]))
                else:
                    name = item.lstrip("+")
                    labels.add(self.con, name, hashes)
                    done.append("+" + labels.spelled(self.con, name))
            self.status = "%s on %d message(s)" % (" ".join(done), len(hashes))
        except ValueError as err:
            self.status = str(err)

    def remove_attachments(self, blobs):
        """Show what removing these attachments frees, ask what stays in their place, and remove them (ADR 0008)."""
        from . import detach, model
        from .space import human
        p = detach.plan(self.con, blobs)
        if not p["count"]:
            self.status = "nothing to remove (already removed, or kept inside the message text)"
            return False
        what = self.ask("Remove %d attachment(s), %s, from %d message(s)? In its place: t text, s summary, n note "
                        "(Esc cancels): " % (p["count"], human(p["size"]), p["messages"]))
        if what is None or what.strip().lower()[:1] not in ("t", "s", "n", ""):
            self.status = "nothing removed"
            return False
        replace = {"t": "extract", "s": "summary", "n": "note", "": "extract"}[what.strip().lower()[:1]]
        folder = self.archive.get_meta("detach_dir")
        action = "delete"
        if folder and self.ask("Save a copy to %s first? [y/N] " % folder) in ("y", "Y", "s", "S"):
            action = "detach"
        h, w = self.win.getmaxyx()
        _put(self.win, h - 1, 0, "Removing…".ljust(w - 1), curses.A_BOLD)
        self.win.refresh()
        todo = [d["blob"] for d in p["items"] if d["state"] == "ok"]
        try:
            res = detach.remove(self.archive, todo, action=action, to=folder, replace=replace)
        except model.ModelError as err:
            self.status = str(err)
            return False
        self.status = "removed %d (in the trash for %d days; R restores)%s" % (
            res["removed"], detach.trash_days(self.con), "; not removed: %s" % res["errors"][0][1]
            if res["errors"] else "")
        return True

    def model_action(self, k):
        from . import meaning, model
        q = self.ask("Ask: " if k == "a" else "By meaning (filters allowed): ")
        if not q:
            return
        h, w = self.win.getmaxyx()
        _put(self.win, h - 1, 0, "Asking the model…".ljust(w - 1), curses.A_BOLD)
        self.win.refresh()
        try:
            if k == "a":
                self.push(AnswerScreen(self, q, meaning.ask(self.archive, q)))
            else:
                text, filters = search.split_filters(q)
                rows = meaning.find_by_meaning(self.archive, text or q, filters=filters, limit=200)
                self.push(ListScreen(self, q, label="closest in meaning to “%s”" % q, rows=rows))
        except model.ModelError as err:
            self.status = str(err)

    def loop(self):
        while self.stack:
            self.win.erase()
            self.stack[-1].draw(self.win)
            self.win.refresh()
            self.status = ""
            k = self.win.get_wch()
            if k == curses.KEY_RESIZE:
                continue
            top = self.stack[-1]
            if top.key(k):
                continue
            if k in ("q", "\x1b"):
                self.stack.pop()
            elif k == "p":
                self.push(PeopleScreen(self))
            elif k == "l":
                self.push(ListsScreen(self))
            elif k == "r":
                self.push(ListScreen(self, "is:seen", "seen", label="recently opened"))
            elif k == "e":
                self.push(LabelsScreen(self))
            elif k == "S":
                self.push(SpaceScreen(self))
            elif k == "T":
                self.push(TopicsScreen(self))
            elif k in ("a", "m"):
                self.model_action(k)
            elif k == "?":
                self.status = HELP[top.kind]


def run(archive, query=""):
    def main(win):
        curses.curs_set(0)
        win.keypad(True)
        app = App(archive, win)
        app.push(ListScreen(app, query))
        app.loop()
    curses.wrapper(main)
