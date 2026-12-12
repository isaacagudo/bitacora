"use strict";
// bitácora web interface. Every value from the archive is put on the page as text (textContent), never as HTML.

const $ = (s) => document.querySelector(s);
const state = { tab: "mail", q: "", order: "", rows: [], total: 0, sel: -1 };

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const k of kids) if (k !== null && k !== undefined) e.append(k instanceof Node ? k : String(k));
  return e;
}

async function api(path) {
  const r = await fetch("/api/" + path, { credentials: "same-origin" });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.status);
  return r.json();
}

async function post(path, body) {
  const r = await fetch("/api/" + path, { method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Bitacora": "1" }, body: JSON.stringify(body) });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.status);
  return r.json();
}

function ago(t) {
  const d = (Date.now() / 1000 - t) / 86400;
  return d < 1 / 24 ? "less than an hour ago" : d < 1 ? Math.round(d * 24) + " h ago" : Math.round(d) + " days ago";
}

function day(d) { return d ? d.slice(0, 10) : "undated"; }
function size(n) {
  n = n || 0;
  return n >= 1073741824 ? (n / 1073741824).toFixed(1) + " GB" : n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" :
    n >= 1024 ? (n / 1024).toFixed(1) + " kB" : n + " B";
}

function quoteLabel(l) { return 'label:"' + l + '"'; }

async function loadLabels() {
  let rows;
  try { rows = await api("labels"); } catch (e) { return; }
  const bar = $("#labelsbar");
  bar.replaceChildren();
  const names = $("#labelnames");
  names.replaceChildren();
  for (const kind of ["own", "folder"]) {
    const these = rows.filter((r) => r.kind === kind);
    bar.append(el("h3", {}, kind === "own" ? "Labels" : "Folders"));
    if (!these.length && kind === "own") bar.append(el("div", { class: "muted lab" }, "none yet"));
    for (const r of these) {
      const depth = r.label.split("/").length - 1;
      const q = quoteLabel(r.label);
      bar.append(el("div", { class: "lab d" + Math.min(depth, 6) + (state.q === q ? " on" : ""),
        title: r.label + " · " + size(r.size), onclick: () => searchFor(q) },
        el("span", { class: "name" }, r.label.split("/").pop()), el("span", { class: "muted" }, r.n)));
      if (kind === "own") names.append(el("option", { value: r.label }));
    }
  }
}

async function changeLabels(target, add, remove) {
  try {
    const res = await post("labels", Object.assign({ add, remove }, target));
    loadLabels();
    return res;
  } catch (e) { alert("Labels not changed: " + e.message); }
}

function searchFor(q, order) {
  setTab("mail");
  $("#q").value = q;
  $("#order").value = order || "";
  runSearch();
}

async function runSearch(more) {
  state.q = $("#q").value.trim();
  state.order = $("#order").value;
  const offset = more ? state.rows.length : 0;
  let res;
  try {
    const params = { q: state.q, order: state.order, offset };
    if (more && state.relaxed) params.relaxed = "1";
    res = await api((state.order === "meaning" ? "meaning?" : "search?") + new URLSearchParams(params));
  } catch (e) {
    $("#count").textContent = "Search not understood: " + e.message;
    $("#results").replaceChildren();
    return;
  }
  if (!more) {
    state.rows = []; state.total = res.total; state.relaxed = res.relaxed; state.sel = -1;
    $("#results").replaceChildren();
  }
  for (const r of res.rows) {
    const i = state.rows.length;
    state.rows.push(r);
    const li = el("li", { onclick: () => select(i) },
      el("div", { class: "top" },
        el("span", { class: "who" }, r.sender_name || r.sender || "-"),
        r.n_attachments ? el("span", { class: "tag" }, "📎 " + r.n_attachments) : null,
        r.deleted ? el("span", { class: "tag" }, "deleted") : null,
        r.date_flags ? el("span", { class: "tag warn", title: r.date_flags }, "date?") : null,
        r.last_seen ? el("span", { class: "tag seen", title: "opened " + ago(r.last_seen) }, "seen") : null,
        el("span", { class: "date" }, day(r.date))),
      el("div", { class: "subj" }, r.subject || "(no subject)"),
      r.snippet ? el("div", { class: "snip" }, r.snippet.replace(/\s+/g, " ")) : null,
      r.size ? el("div", { class: "size" }, size(r.size)) : null);
    $("#results").append(li);
  }
  for (const d of document.querySelectorAll("#labelsbar .lab")) d.classList.remove("on");
  $("#count").textContent = state.total + " messages" + (state.q ? " for " + state.q : "") +
    (state.relaxed ? " (no message has all the words: these have some of them)" : "");
  $("#more").hidden = state.rows.length >= state.total;
}

async function select(i) {
  if (i < 0 || i >= state.rows.length) return;
  const lis = $("#results").children;
  if (state.sel >= 0 && lis[state.sel]) lis[state.sel].classList.remove("sel");
  state.sel = i;
  lis[i].classList.add("sel");
  lis[i].scrollIntoView({ block: "nearest" });
  showMessage(state.rows[i].hash);
}

async function showMessage(hash) {
  const v = await api("message/" + hash);
  const right = $("#right");
  right.replaceChildren();
  right.scrollTop = 0;
  right.append(el("h2", {}, v.subject || "(no subject)"));
  const dl = el("dl", { class: "head" });
  for (const k of ["Date", "From", "To", "Cc", "Reply-To", "List-Id"]) {
    if (v.headers[k]) dl.append(el("dt", {}, k), el("dd", {}, v.headers[k]));
  }
  right.append(dl);
  const links = el("div", {});
  if (v.sender) links.append(el("a", { class: "link", onclick: () => searchFor("with:" + v.sender, "oldest") },
    "All mail with " + (v.sender_name || v.sender)), " · ");
  if (v.thread_size > 1) links.append(el("a", { class: "link", onclick: () => searchFor("thread:" + v.hash, "oldest") },
    "Thread (" + v.thread_size + ")"), " · ");
  if (v.list_id) links.append(el("a", { class: "link", onclick: () => searchFor("list:" + v.list_id) }, "List"), " · ");
  links.append(el("a", { href: "/api/raw/" + v.hash }, "Download .eml"));
  right.append(links);
  const chips = el("div", { class: "chips" });
  for (const l of v.labels.own) {
    chips.append(el("span", { class: "chip" }, l, el("button", { title: "Remove this label",
      onclick: async () => { await changeLabels({ hashes: [v.hash] }, [], [l]); showMessage(v.hash); } }, "×")));
  }
  for (const f of v.labels.folders) chips.append(el("span", { class: "chip folder", title: "Folder it was found in" }, f));
  const input = el("input", { list: "labelnames", placeholder: "add label (A/B)…" });
  const form = el("form", { class: "addlabel", onsubmit: async (e) => {
    e.preventDefault();
    if (input.value.trim()) { await changeLabels({ hashes: [v.hash] }, [input.value.trim()], []); showMessage(v.hash); }
  } }, input);
  chips.append(form);
  right.append(chips);
  const notes = [];
  if (v.date_flags) notes.push("Date doubtful (" + v.date_flags + "): shown " + v.date + " from " + v.date_source);
  if (v.all_deleted) notes.push("Marked deleted in every copy");
  if (v.thread_note) notes.push("Thread links refused: " + v.thread_note);
  if (v.id_conflict) notes.push("Its Message-ID is also used by a different message");
  for (const n of notes) right.append(el("div", { class: "warn" }, n));
  right.append(el("pre", { class: "text" }, v.text || ""));
  if (v.attachments.length) {
    const box = el("div", { class: "box" }, el("strong", {}, "Attachments"));
    for (const a of v.attachments) {
      const info = (a.kind || a.mime) + ", " + size(a.size) + (a.truncated ? ", cut short" : "");
      if (a.removed) {
        box.append(removedRow(a, () => showMessage(v.hash)));
        continue;
      }
      const row = el("div", {},
        el("a", { href: "/api/attachment/" + v.hash + "/" + a.part }, a.filename || "attachment " + a.part),
        " ", el("span", { class: "muted" }, info));
      if (a.stored === "blob") {
        row.append(" ", el("button", { class: "small", title: "Remove it from the archive and keep the mail",
          onclick: () => row.after(removePanel({ blobs: [a.hash] }, a.filename || "this attachment", v.detach_dir,
            () => showMessage(v.hash))) }, "Remove…"));
      }
      box.append(row);
      for (const m of a.members) box.append(el("div", { class: "muted" }, "    " + m.inner_path));
    }
    right.append(box);
  }
  const copies = el("div", { class: "box muted" }, el("strong", {}, "Copies (" + v.where.length + ")"));
  for (const c of v.where) copies.append(el("div", {}, c.path + " " + c.locator + (c.deleted ? " · deleted" : "") +
    (c.damage ? " · damaged: " + c.damage : "")));
  right.append(copies);
}

function removedRow(a, refresh) {
  const r = a.removed;
  const when = r.purged_at ? "deleted " + new Date(r.purged_at * 1000).toISOString().slice(0, 10) :
    "in the trash until " + new Date(r.purge_after * 1000).toISOString().slice(0, 10);
  const row = el("div", { class: "removed" },
    el("span", { class: "strike" }, a.filename || "attachment " + a.part), " ",
    el("span", { class: "muted" }, (a.kind || a.mime) + ", " + size(a.size) + " · removed · " + when +
      (r.saved_to ? " · saved to " + r.saved_to : "")));
  if (!r.purged_at) {
    row.append(" ", el("button", { class: "small", onclick: async () => {
      await post("restore", { blobs: [r.blob] }); refresh();
    } }, "Restore"));
  }
  if (r.summary) row.append(el("div", { class: "summary" }, el("strong", {}, "Summary: "), r.summary));
  if (r.extract) {
    row.append(el("details", {}, el("summary", {}, "Text of the attachment (" + r.extract.length + " characters)"),
      el("pre", { class: "text" }, r.extract)));
  }
  return row;
}

// The removal panel: says what removing would free and touch (a dry run), then removes on confirmation.
function removePanel(target, what, detachDir, done) {
  const panel = el("div", { class: "box removepanel" }, el("div", { class: "muted" }, "Checking…"));
  const choice = el("select", {},
    el("option", { value: "extract" }, "keep its text in its place"),
    el("option", { value: "summary" }, "keep a summary by the local model and its text"),
    el("option", { value: "note" }, "keep only a note (name, size, date)"));
  const save = el("input", { type: "checkbox" });
  (async () => {
    let p;
    try { p = await post("remove", Object.assign({ dry_run: true }, target)); } catch (e) {
      panel.replaceChildren(el("div", { class: "warn" }, e.message)); return;
    }
    const shared = p.items.filter((x) => x.state === "shared").length;
    const lines = [el("strong", {}, "Remove " + what + "?"),
      el("div", {}, p.count + " attachment(s), " + size(p.size) + " (" + size(p.frees) + " on disk), from " +
        p.messages + " message(s). The mail stays; the file goes to the trash for " + p.trash_days +
        " days and can be restored until then.")];
    if (shared) lines.push(el("div", { class: "warn" }, shared + " attachment(s) also in messages outside this " +
      "search are left out."));
    const opts = el("div", {}, "In its place: ", choice);
    if (detachDir) opts.append(" ", el("label", {}, save, " save a copy to " + detachDir));
    const go = el("button", { class: "danger", onclick: async () => {
      go.disabled = true; go.textContent = "Removing…";
      try {
        const res = await post("remove", Object.assign({ dry_run: false, replace: choice.value,
          action: save.checked ? "detach" : "delete" }, target));
        panel.replaceChildren(el("div", {}, "Removed " + res.removed + " attachment(s)" +
          (res.errors.length ? "; not removed: " + res.errors.map((x) => x[1]).join("; ") : ".")));
        if (done) setTimeout(done, 600);
      } catch (e) { panel.replaceChildren(el("div", { class: "warn" }, e.message)); }
    } }, "Remove");
    const cancel = el("button", { class: "small", onclick: () => panel.remove() }, "Cancel");
    panel.replaceChildren(...lines, opts, el("div", {}, p.count ? go : null, " ", cancel));
  })();
  return panel;
}

async function showPeople(q) {
  const rows = await api("people?" + new URLSearchParams({ q: q || "", order: state.order === "oldest" ? "first" : "messages" }));
  const t = el("table", {}, el("tr", {}, el("th", {}, "Name"), el("th", {}, "Address"), el("th", {}, "Sent"),
    el("th", {}, "Received"), el("th", {}, "First"), el("th", {}, "Last")));
  for (const p of rows) {
    t.append(el("tr", {},
      el("td", {}, el("a", { class: "link", onclick: () => searchFor("with:" + p.address, "oldest") }, p.name || p.address)),
      el("td", {}, p.address), el("td", {}, p.n_from), el("td", {}, p.n_to), el("td", {}, day(p.first)),
      el("td", {}, day(p.last))));
  }
  $("#right").replaceChildren(el("h2", {}, "People" + (q ? " matching " + q : "")), t);
}

async function showLists() {
  const rows = await api("lists");
  const t = el("table", {}, el("tr", {}, el("th", {}, "List"), el("th", {}, "Messages"), el("th", {}, "Senders"),
    el("th", {}, "First"), el("th", {}, "Last")));
  for (const l of rows) {
    t.append(el("tr", {}, el("td", {}, el("a", { class: "link", onclick: () => searchFor("list:" + l.list_id) }, l.list_id)),
      el("td", {}, l.n), el("td", {}, l.senders), el("td", {}, day(l.first)), el("td", {}, day(l.last))));
  }
  $("#right").replaceChildren(el("h2", {}, "Mailing lists"), t);
}

async function showTopics() {
  let rows;
  try { rows = await api("topics"); } catch (e) { $("#right").replaceChildren(el("p", {}, e.message)); return; }
  const t = el("table", {}, el("tr", {}, el("th", {}, "Topic"), el("th", {}, "Messages"), el("th", {}, "First"),
    el("th", {}, "Last"), el("th", {}, "Words")));
  for (const x of rows) {
    t.append(el("tr", {}, el("td", {}, el("a", { class: "link", onclick: () => searchFor("topic:" + x.id) }, x.label)),
      el("td", {}, x.n), el("td", {}, day(x.first)), el("td", {}, day(x.last)), el("td", { class: "muted" }, x.words)));
  }
  $("#right").replaceChildren(el("h2", {}, "Topics"),
    rows.length ? t : el("p", { class: "muted" }, "No topics yet: run bitacora embed, then bitacora topics --build."));
}

function withCitations(text, sources) {
  // The answer as text nodes, with [n] turned into links to the message it cites.
  const out = el("div", { class: "answer" });
  const byN = Object.fromEntries(sources.map((s) => [s.n, s]));
  let last = 0;
  for (const m of text.matchAll(/\[(\d+)\]/g)) {
    out.append(text.slice(last, m.index));
    const s = byN[m[1]];
    out.append(s ? el("span", { class: "cite", title: (s.subject || "") + " · " + day(s.date),
      onclick: () => showMessage(s.hash) }, m[0]) : m[0]);
    last = m.index + m[0].length;
  }
  out.append(text.slice(last));
  return out;
}

async function runAsk() {
  const q = $("#question").value.trim();
  if (!q) return;
  const box = $("#answer");
  box.replaceChildren(el("p", { class: "muted" }, "Looking for the messages and asking the model…"));
  let res;
  try {
    res = await api("ask?" + new URLSearchParams({ q, filters: $("#askfilters").value.trim() }));
  } catch (e) { box.replaceChildren(el("p", { class: "warn" }, e.message)); return; }
  const src = el("div", { class: "sources" }, el("strong", {}, "Sources"));
  for (const s of res.sources) {
    src.append(el("div", { class: s.cited ? "" : "uncited", onclick: () => showMessage(s.hash) },
      "[" + s.n + "] " + day(s.date) + " · " + (s.sender_name || s.sender || "-") + " · " + (s.subject || "(no subject)")));
  }
  box.replaceChildren(withCitations(res.answer, res.sources), src);
}

function table(headers, rows, onclick) {
  const t = el("table", {}, el("tr", {}, ...headers.map((h) => el("th", {}, h))));
  for (const r of rows) {
    t.append(el("tr", {}, ...r.map((c, i) => {
      const num = typeof c === "number" || (typeof c === "string" && /^[\d.]+ (B|kB|MB|GB)$/.test(c));
      return el("td", num ? { class: "num" } : {}, i === 0 && onclick ? el("a", { class: "link",
        onclick: () => onclick(r) }, c) : c);
    })));
  }
  return t;
}

async function showSpace() {
  const r = await api("space");
  state.detachDir = (await api("trash")).detach_dir;
  const t = r.totals;
  const right = $("#right");
  right.replaceChildren(el("h2", {}, "Space"),
    el("p", {}, t.messages + " messages, " + size(t.messages_size) + " as read (" + t.copies + " copies, " +
      size(t.copies_size) + "). Attachments: " + t.attachments + ", " + size(t.attachments_size) + "; " +
      t.distinct_attachments + " distinct, " + size(t.distinct_attachments_size) + ". Stored by bitácora: " +
      size(t.stored) + "."),
    el("h3", {}, "Labels and folders"),
    table(["Label", "Kind", "Messages", "Size", "Attachments"],
      r.labels.slice().sort((a, b) => b.size - a.size).map((x) => [x.label, x.kind, x.n, size(x.size), size(x.attachments)]),
      (row) => searchFor(quoteLabel(row[0]), "largest")),
    el("h3", {}, "Senders taking most space"),
    table(["Sender", "Name", "Messages", "Size", "Attachments"],
      r.senders.map((x) => [x.address, x.name || "", x.n, size(x.size), size(x.attachments)]),
      (row) => searchFor("from:" + row[0], "largest")),
    el("h3", {}, "By year"),
    table(["Year", "Messages", "Size", "Attachments"], r.years.map((x) => [x.year, x.n, size(x.size), size(x.attachments)]),
      (row) => searchFor(row[0] === "undated" ? "is:undated" : "year:" + row[0], "largest")),
    el("h3", {}, "Attachments by kind"),
    table(["Kind", "Attached", "Size", "Distinct", "Stored once"],
      r.kinds.map((x) => [x.kind, x.n, size(x.size), x.distinct, size(x.distinct_size)]),
      (row) => searchFor("has:" + row[0], "largest")),
    el("h3", {}, "Largest attachments"),
    el("p", { class: "muted" }, "Remove one to free its space: the mail stays, with its text or a summary in place " +
      "of the file. Removed attachments wait in the trash before being deleted."),
    largestTable(r.largest_attachments),
    trashBox(r),
    el("h3", {}, "Attachments sent more than once (stored once here)"),
    table(["File", "Size", "Times", "Saved"], r.repeated_attachments.map((x) => [x.filename || "-", size(x.size), x.messages,
      size(x.saved)])),
    el("h3", {}, "Largest messages"),
    messagesTable(r.largest_messages));
}

function messagesTable(items) {
  const t = el("table", {}, el("tr", {}, ...["Subject", "Date", "From", "Size", "Attachments"].map((h) => el("th", {}, h))));
  for (const x of items) {
    t.append(el("tr", {}, el("td", {}, el("a", { class: "link", onclick: () => { setTab("mail"); showMessage(x.hash); } },
      x.subject || "(no subject)")), el("td", {}, day(x.date)), el("td", {}, x.sender_name || x.sender || "-"),
      el("td", { class: "num" }, size(x.size)), el("td", { class: "num" }, x.n_attachments)));
  }
  return t;
}

function largestTable(items) {
  const t = el("table", {}, el("tr", {}, ...["File", "Kind", "Size", "In messages", ""].map((h) => el("th", {}, h))));
  for (const x of items) {
    const tr = el("tr", {}, el("td", {}, el("a", { class: "link", onclick: () => { setTab("mail"); showMessage(x.message); } },
      x.filename || "-")), el("td", {}, x.kind || ""), el("td", { class: "num" }, size(x.size)),
      el("td", { class: "num" }, x.messages));
    tr.append(el("td", {}, el("button", { class: "small", onclick: () => {
      const cell = el("td", { colspan: "5" });
      const row = el("tr", {}, cell);
      cell.append(removePanel({ blobs: [x.hash] }, x.filename || "this attachment", state.detachDir, showSpace));
      tr.after(row);
    } }, "Remove…")));
    t.append(tr);
  }
  return t;
}

function trashBox(r) {
  const t = r.totals;
  const box = el("div", {}, el("h3", {}, "Removed attachments"));
  if (!t.removed) { box.append(el("p", { class: "muted" }, "None yet.")); return box; }
  box.append(el("p", {}, t.removed + " removed, " + size(t.removed_size) + ". In the trash: " + t.in_trash + " (" +
    size(t.in_trash_stored) + " still on disk until purged with bitacora purge). ",
    el("a", { class: "link", onclick: () => searchFor("has:removed", "largest") }, "Messages with removed attachments")));
  box.append(table(["File", "Size", "In its place", "State", ""], r.trash.map((x) => [x.filename || "-", size(x.size),
    x.replace, x.purged_at ? "deleted" : "in the trash until " + new Date(x.purge_after * 1000).toISOString().slice(0, 10),
    ""])));
  const rows = box.querySelectorAll("tr");
  r.trash.forEach((x, i) => {
    const tr = rows[i + 1];
    if (!tr) return;
    tr.firstChild.replaceChildren(el("a", { class: "link", onclick: () => { setTab("mail"); showMessage(x.message); } },
      x.filename || "-"));
    if (!x.purged_at) {
      tr.lastChild.append(el("button", { class: "small", onclick: async () => {
        await post("restore", { blobs: [x.blob] }); showSpace();
      } }, "Restore"));
    }
  });
  return box;
}

function setTab(tab) {
  const q = $("#q");
  if (state.tab === "mail" && tab !== "mail") state.mailQ = q.value;
  if (tab !== state.tab) {
    q.value = tab === "mail" ? (state.mailQ || "") : "";
    q.placeholder = tab === "people" ? "Filter people by name or address" :
      tab === "lists" ? "" : state.mailHint;
  }
  state.tab = tab;
  for (const b of document.querySelectorAll("nav button")) b.classList.toggle("on", b.dataset.tab === tab);
  if ($("#ask")) $("#ask").hidden = tab !== "ask";
  $("#left").hidden = tab !== "mail";
  if (tab === "ask") { $("#left").hidden = true; $("#question").focus(); }
  if (tab === "topics") showTopics();
  if (tab === "space") showSpace();
  $("#labelsbar").hidden = tab !== "mail";
  if (tab === "people") showPeople($("#q").value.trim());
  if (tab === "lists") showLists();
}

document.addEventListener("DOMContentLoaded", async () => {
  state.mailHint = $("#q").placeholder;
  for (const b of document.querySelectorAll("nav button")) {
    b.addEventListener("click", () => b.dataset.tab === "recent" ? searchFor("is:seen", "seen") : setTab(b.dataset.tab));
  }
  $("#searchform").addEventListener("submit", (e) => {
    e.preventDefault();
    if (state.tab === "people") showPeople($("#q").value.trim()); else { setTab("mail"); runSearch(); }
  });
  $("#order").addEventListener("change", () => state.tab === "mail" ? runSearch() : setTab(state.tab));
  $("#more").addEventListener("click", () => runSearch(true));
  $("#askform").addEventListener("submit", (e) => { e.preventDefault(); runAsk(); });
  $("#labelall").addEventListener("click", async () => {
    const text = prompt("Label all " + state.total + " messages of this list.\nWrite +Label to add, -Label to remove " +
      "(several separated by commas):");
    if (!text) return;
    const add = [], remove = [];
    for (const t of text.split(",").map((x) => x.trim()).filter(Boolean)) {
      if (t.startsWith("-")) remove.push(t.slice(1)); else add.push(t.replace(/^\+/, ""));
    }
    const target = state.order === "meaning" ? { hashes: state.rows.map((r) => r.hash) } :
      { query: state.q, relaxed: state.relaxed };
    const res = await changeLabels(target, add, remove);
    if (res) $("#count").textContent += " · labels changed on " + res.messages + " messages";
  });
  $("#removeall").addEventListener("click", async () => {
    const target = state.order === "meaning" ? null : { query: state.q, relaxed: state.relaxed };
    if (!target) { $("#removebox").replaceChildren(el("div", { class: "warn" }, "Use a normal search for this.")); return; }
    const dir = (await api("trash")).detach_dir;
    $("#removebox").replaceChildren(removePanel(target, "the attachments of these " + state.total + " messages", dir,
      () => { $("#removebox").replaceChildren(); runSearch(); }));
  });
  loadLabels();
  $("#helpbtn").addEventListener("click", () => { $("#help").hidden = !$("#help").hidden; });
  document.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") {
      if (e.key === "Escape") e.target.blur();
      return;
    }
    if (e.key === "/") { e.preventDefault(); $("#q").focus(); }
    else if (e.key === "j" || e.key === "ArrowDown") { e.preventDefault(); select(state.sel + 1); }
    else if (e.key === "k" || e.key === "ArrowUp") { e.preventDefault(); select(state.sel - 1); }
  });
  try {
    const s = await api("summary");
    $("#summary").textContent = s.messages + " messages from " + day(s.first) + " to " + day(s.last) + ", " +
      s.people + " people, " + s.lists + " mailing lists.";
  } catch (e) { $("#summary").textContent = e.message; }
  runSearch();
});
