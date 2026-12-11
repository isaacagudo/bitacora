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

function ago(t) {
  const d = (Date.now() / 1000 - t) / 86400;
  return d < 1 / 24 ? "less than an hour ago" : d < 1 ? Math.round(d * 24) + " h ago" : Math.round(d) + " days ago";
}

function day(d) { return d ? d.slice(0, 10) : "undated"; }
function size(n) { return n > 1e6 ? (n / 1e6).toFixed(1) + " MB" : n > 1e3 ? Math.round(n / 1e3) + " kB" : n + " B"; }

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
      r.snippet ? el("div", { class: "snip" }, r.snippet.replace(/\s+/g, " ")) : null);
    $("#results").append(li);
  }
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
      const row = el("div", {},
        el("a", { href: "/api/attachment/" + v.hash + "/" + a.part }, a.filename || "attachment " + a.part),
        " ", el("span", { class: "muted" }, (a.kind || a.mime) + ", " + size(a.size) + (a.truncated ? ", cut short" : "")));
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
