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
    res = await api("search?" + new URLSearchParams({ q: state.q, order: state.order, offset }));
  } catch (e) {
    $("#count").textContent = "Search not understood: " + e.message;
    $("#results").replaceChildren();
    return;
  }
  if (!more) { state.rows = []; state.total = res.total; state.sel = -1; $("#results").replaceChildren(); }
  for (const r of res.rows) {
    const i = state.rows.length;
    state.rows.push(r);
    const li = el("li", { onclick: () => select(i) },
      el("div", { class: "top" },
        el("span", { class: "who" }, r.sender_name || r.sender || "-"),
        r.n_attachments ? el("span", { class: "tag" }, "📎 " + r.n_attachments) : null,
        r.deleted ? el("span", { class: "tag" }, "deleted") : null,
        r.date_flags ? el("span", { class: "tag warn", title: r.date_flags }, "date?") : null,
        el("span", { class: "date" }, day(r.date))),
      el("div", { class: "subj" }, r.subject || "(no subject)"),
      r.snippet ? el("div", { class: "snip" }, r.snippet.replace(/\s+/g, " ")) : null);
    $("#results").append(li);
  }
  $("#count").textContent = state.total + " messages" + (state.q ? " for " + state.q : "");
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
  $("#left").hidden = tab !== "mail";
  if (tab === "people") showPeople($("#q").value.trim());
  if (tab === "lists") showLists();
}

document.addEventListener("DOMContentLoaded", async () => {
  state.mailHint = $("#q").placeholder;
  for (const b of document.querySelectorAll("nav button")) b.addEventListener("click", () => setTab(b.dataset.tab));
  $("#searchform").addEventListener("submit", (e) => {
    e.preventDefault();
    if (state.tab === "people") showPeople($("#q").value.trim()); else { setTab("mail"); runSearch(); }
  });
  $("#order").addEventListener("change", () => state.tab === "mail" ? runSearch() : setTab(state.tab));
  $("#more").addEventListener("click", () => runSearch(true));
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
