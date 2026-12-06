/* Sahayak ops dashboard: polls /api/state every second. */
"use strict";

function fmtT(ts) {
  return new Date(ts * 1000).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata" });
}
function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

/* ---------- event feed, grouped per voice session ----------
 * Each session is one block: a header line, then its events in time order.
 * A spoken question starts a turn, and everything that belongs to that answer
 * (tool calls, sources, latency, tokens) is indented under it. */
const SYSTEM = "_system";                 // events that belong to no voice session
const openedByHand = new Set(), closedByHand = new Set();
let lastEvents = [], showQuiet = false;   // sessions without any question are folded away

function detailOf(e) {
  const p = e.payload || {};
  let detail = "";
  if (e.type === "action") {
    const a = p.args || {};
    detail = p.held
      ? `${p.tool} HELD: waiting for the technician's yes`
      : p.tool === "propose_action"
        ? `${a.action}: read-back ready, waiting for the technician's yes`
        : `${p.tool}: ${p.result && p.result.message ? p.result.message : JSON.stringify(p.result).slice(0, 90)}`;
  }
  else if (e.type === "tool_call") detail = `${p.name} (${p.since_turn_end_ms ?? 0} ms after the question ended)`;
  else if (e.type === "tool_result") detail = `${p.name} ${p.status} in ${p.ms} ms`;
  else if (e.type === "citations") detail = "query: " + (p.query || "");
  else if (e.type === "user_said") detail = (p.echo ? "ECHO of Sahayak: " : p.typed ? "typed: " : "") + '"' + (p.text || "") + '"';
  else if (e.type === "echo_detected") detail = "Sahayak heard her own voice. Use earbuds or lower the volume";
  else if (e.type === "barge_in") detail = "technician interrupted, Sahayak stopped";
  else if (e.type === "latency") detail = p.first_audio_ms + " ms to first audio";
  else if (e.type === "turn_complete") detail = `${p.tokens || 0} tokens this session, answer done ${p.turn_end_to_now_ms || 0} ms after the question`;
  else if (e.type === "rag_search") detail = `"${p.query || ""}" top score ${Number(p.top || 0).toFixed(2)} in ${p.ms} ms`;
  else if (e.type === "reconnect") detail = `link dropped (${p.reason || ""}), restoring in ${p.delay_s}s`;
  else if (e.type === "session_rotate") detail = "server asked to rotate, reconnecting with the saved session";
  else if (e.type === "session_started") detail = "model " + (p.model || "") + (p.reconnect ? ` (restored, reconnect ${p.reconnect})` : "");
  else if (e.type === "session_ended") detail = `${p.tokens || 0} tokens, ${p.reconnects || 0} reconnects`;
  else if (e.type === "model_fallback") detail = `could not use ${p.model}: ${p.error || ""}`;
  else if (e.type === "audio_frames") detail = `${p.frames} frames (about ${p.seconds}s of mic audio received)`;
  else if (e.type === "audio_summary") detail = `${p.frames} frames / ${p.seconds}s of mic audio in this session`;
  else if (e.type === "activity") detail = p.state === "start" ? "user started speaking" : "turn ended, processing";
  else if (e.type === "work_order") detail = (p.result || p).work_order_id || "";
  else if (e.type === "escalation") detail = (p.result || p).escalation_id || "";
  else if (e.type === "kb_entry") detail = (p.result || p).title || "";
  else if (e.type === "reset") detail = "demo data cleared: " +
    Object.entries(p).map(([k, v]) => `${v} ${k}`).join(", ");
  else if (e.type === "corpus_loaded") detail = `${p.chunks} chunks in ${p.files} files`;
  else if (e.type === "rag_mode") detail = `mode ${p.mode}` + (p.model ? " (" + p.model + ")" : "");
  return detail;
}

function eventLine(e, cls) {
  return `<div class="ev ${cls}"><span class="t">${fmtT(e.ts)}</span>
    <span class="ev-type t-${e.type}">${esc(e.type.replace(/_/g, " "))}</span>${esc(detailOf(e))}</div>`;
}

/* the events of one session: a question opens a turn, later lines are indented under it */
function renderTurns(events) {
  let html = "", inTurn = false;
  for (const e of events) {
    const p = e.payload || {};
    if (e.type === "user_said") {
      if (inTurn) html += "</div>";
      html += `<div class="turn">${eventLine(e, "q" + (p.echo ? " echo" : ""))}`;
      inTurn = true;
    } else if (e.type.startsWith("session_") || e.type === "reset") {
      if (inTurn) { html += "</div>"; inTurn = false; }
      html += eventLine(e, "sys");
    } else {
      html += eventLine(e, inTurn ? "sub" : "sys");
    }
  }
  if (inTurn) html += "</div>";
  return html;
}

function renderEvents(events) {
  const groups = new Map();
  for (const e of events.slice().sort((a, b) => a.ts - b.ts)) {
    const key = e.session || SYSTEM;
    if (!groups.has(key)) {
      groups.set(key, { key, events: [], started: null, ended: null, model: "",
                        tokens: null, reconnects: 0, questions: 0 });
    }
    const g = groups.get(key), p = e.payload || {};
    g.events.push(e);
    if (e.type === "session_started") { g.started = e.ts; g.model = p.model || ""; }
    if (e.type === "session_ended") { g.ended = e.ts; g.reconnects = p.reconnects || 0; }
    if (p.tokens != null && (e.type === "turn_complete" || e.type === "session_ended")) g.tokens = p.tokens;
    if (e.type === "user_said" && !p.echo) g.questions++;
  }
  const sessions = [...groups.values()].filter((g) => g.key !== SYSTEM)
    .sort((a, b) => a.events[0].ts - b.events[0].ts);          // oldest first
  // a page that was opened and closed without any question or answer (for
  // example a phone tab in the background) is folded into one summary line
  const isQuiet = (g) => g.questions === 0 && !g.events.some((e) => e.type === "turn_complete");
  const quiet = sessions.filter(isQuiet);
  const sys = groups.get(SYSTEM);
  const list = [];
  if (sys) list.push(sys);
  if (quiet.length) list.push({ key: "_quiet", quiet });
  for (const g of sessions) {
    if (isQuiet(g) && !showQuiet && !openedByHand.has(g.key)) continue;
    list.push(g);
  }

  const el = document.getElementById("feed-events");
  el.innerHTML = list.map((g) => {
    if (g.quiet) {
      const first = g.quiet[0].events[0].ts, lastTs = g.quiet[g.quiet.length - 1].events.slice(-1)[0].ts;
      return `<div class="quietline" onclick="toggleQuiet()" title="Click to ${showQuiet ? "hide" : "show"} them">
        ${showQuiet ? "Hide" : "Show"} ${g.quiet.length} short session${g.quiet.length === 1 ? "" : "s"} without a question or an answer
        (${fmtT(first)} to ${fmtT(lastTs)})</div>`;
    }
    const isSys = g.key === SYSTEM;
    const newest = sessions.length - 1 - sessions.indexOf(g);  // 0 = the newest session
    const open = isSys || openedByHand.has(g.key) ||
                 (!closedByHand.has(g.key) && newest >= 0 && newest < 3);
    const name = isSys ? "System notes (knowledge base and CMMS)" : "Session " + g.key;
    const meta = isSys ? `${g.events.length} events` : [
      fmtT(g.started ?? g.events[0].ts) + (g.started ? "" : " (started earlier)"),
      g.model,
      g.questions === 1 ? "1 question" : `${g.questions} questions`,
      g.tokens ? g.tokens.toLocaleString("en-IN") + " tokens" : "",
      g.reconnects ? g.reconnects + (g.reconnects === 1 ? " reconnect" : " reconnects") : "",
      g.ended ? "ended" : "live",
    ].filter(Boolean).join(" · ");
    const light = isSys ? "" : `<span class="dot ${g.ended ? "done" : "on"}"></span>`;
    return `<div class="sess ${open ? "open" : "closed"} ${isSys ? "system" : ""}" data-key="${esc(g.key)}">
      <div class="sess-head" onclick="toggleSession('${g.key}')" title="Click to open or close">
        <span class="caret"></span>${light}
        <span class="sess-id">${esc(name)}</span>
        <span class="sess-meta">${esc(meta)}</span>
      </div>
      <div class="sess-body">${renderTurns(g.events)}</div>
    </div>`;
  }).join("") || `<span class="sub">no events yet</span>`;
}

/* the choice is kept in a Set, so the refresh every second does not undo it */
function toggleSession(key) {
  const el = document.getElementById("feed-events");
  const stick = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  const block = el.querySelector(`.sess[data-key="${key}"]`);
  if (block && block.classList.contains("open")) {
    closedByHand.add(key); openedByHand.delete(key);
  } else {
    openedByHand.add(key); closedByHand.delete(key);
  }
  renderEvents(lastEvents);
  if (stick) el.scrollTop = el.scrollHeight;
}

function toggleQuiet() {
  showQuiet = !showQuiet;
  renderEvents(lastEvents);
}

/* ---------- cards and tables, refreshed every second ---------- */
async function tick() {
  let s;
  try { s = await (await fetch("/api/state?events=200")).json(); } catch { return; }
  const st = s.stats || {};
  const cm = s.cmms || {};

  document.getElementById("c-lat").textContent =
    st.first_audio_ms_last ? st.first_audio_ms_last + " ms" : "–";
  document.getElementById("c-p50").textContent =
    st.first_audio_ms_median ? st.first_audio_ms_median + " ms" : "–";
  document.getElementById("c-barge").textContent = st.barge_ins ?? 0;
  document.getElementById("c-faults").textContent = (cm.faults || []).length;
  const wos = cm.work_orders || [];
  document.getElementById("c-open").textContent = wos.filter((w) => w.status === "open").length;
  document.getElementById("c-mttr").textContent =
    cm.mttr && cm.mttr.avg_minutes ? cm.mttr.avg_minutes + " min" : "–";
  document.getElementById("c-kb").textContent = (cm.kb_entries || []).length;
  document.getElementById("c-sess").textContent = st.sessions_started ?? 0;
  document.getElementById("c-tokens").textContent = (st.tokens_total ?? 0).toLocaleString("en-IN");
  document.getElementById("c-held").textContent = st.writes_held ?? 0;
  document.getElementById("c-recon").textContent = st.reconnects ?? 0;

  // work orders
  const woBody = document.querySelector("#t-wo tbody");
  woBody.innerHTML = (wos.length ? wos : []).map((w) => {
    const mttr = w.resolved_at && w.created_at
      ? Math.round((w.resolved_at - w.created_at) / 6) / 10 + " min" : "–";
    const btn = w.status === "open"
      ? `<button class="btn" onclick="resolveWO('${w.id}')">Resolve</button>` : "";
    return `<tr class="${w.status}">
      <td class="mono">${esc(w.id)}</td><td>${esc(w.machine_id || "")}</td>
      <td>${esc(w.issue || "")}</td><td class="mono">${esc(w.part_id || "")}</td>
      <td><span class="pill ${w.status}">${w.status}</span></td><td>${mttr}</td><td>${btn}</td>
    </tr>`;
  }).join("") || `<tr><td colspan="7" class="sub">no work orders yet</td></tr>`;

  // inventory
  const invBody = document.querySelector("#t-inv tbody");
  invBody.innerHTML = (cm.inventory || []).map((i) =>
    `<tr class="${i.qty <= i.min_qty ? "low" : ""}">
      <td class="mono">${esc(i.part_id)}</td><td>${esc(i.name)}</td>
      <td class="qty">${i.qty}</td><td>${i.min_qty}</td><td>${esc(i.location)}</td>
    </tr>`).join("");

  // escalations
  const escBody = document.querySelector("#t-esc tbody");
  escBody.innerHTML = (cm.escalations || []).map((e) =>
    `<tr><td class="mono">${esc(e.id)}</td><td>${esc(e.reason)}</td>
     <td><span class="pill ${e.status === "pending" ? "pending" : "resolved"}">${esc(e.status)}</span></td></tr>`
  ).join("") || `<tr><td colspan="3" class="sub">none</td></tr>`;

  // kb entries
  const kb = document.getElementById("kb-list");
  kb.innerHTML = (cm.kb_entries || []).map((k) =>
    `<div class="ev"><span class="t">${fmtT(k.created_at)}</span><b>${esc(k.title)}</b></div>`
  ).join("") || `<span class="sub">none yet</span>`;

  // events, grouped per session; keep following the newest line when the reader is at the bottom
  const ev = document.getElementById("feed-events");
  const stick = ev.scrollHeight - ev.scrollTop - ev.clientHeight < 40;
  lastEvents = s.events || [];
  renderEvents(lastEvents);
  if (stick) ev.scrollTop = ev.scrollHeight;

  // corpus
  const corpus = document.getElementById("corpus");
  corpus.innerHTML = (s.corpus || []).map((c) =>
    `<div class="ev"><b>${esc(c.doc_id)}</b> · ${esc(c.title)} · ${esc(c.language)}</div>`
  ).join("");

  document.getElementById("sub").textContent =
    `auth: ${s.auth_mode} · model: ${s.model || ""} · region ${s.location || ""} · auto refresh 1s`;
}

async function resolveWO(id) {
  await fetch(`/api/work_orders/${id}/resolve`, { method: "POST" });
  tick();
}

document.getElementById("btn-reset").onclick = async () => {
  if (!confirm("Clear all work orders, faults, escalations, events and counters? Every open screen is cleared too.")) return;
  await fetch("/api/reset", { method: "POST" });
  tick();
};

setInterval(tick, 1000);
tick();
