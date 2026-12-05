/* Sahayak voice client. State-machine driven UI. Vanilla JS, no build. */
"use strict";

/* ================= element handles ================= */
const feed = document.getElementById("feed");
const btnMic = document.getElementById("btn-mic");
const btnNoise = document.getElementById("btn-noise");
const dot = document.getElementById("status-dot");
const meter = document.getElementById("mic-meter-fill");
const orb = document.getElementById("orb");
const stateLabel = document.getElementById("state-label");
const stateHint = document.getElementById("state-hint");
const dbg = document.getElementById("dbg");

/* ================= state machine ================= */
const STATES = {
  boot:      { cls: "gray",   pulse: "",         label: "Connecting…",           hint: "opening voice session" },
  ready:     { cls: "blue",   pulse: "",         label: "Ready",                 hint: "hold near your mouth and speak — I'm listening for your voice" },
  listening: { cls: "red",    pulse: "pulse-fast", label: "Listening",           hint: "go on… pause for a moment when your question is done" },
  thinking:  { cls: "amber",  pulse: "pulse",    label: "Thinking",              hint: "searching the SOPs and deciding what to do" },
  speaking:  { cls: "green",  pulse: "pulse",    label: "Sahayak speaking",      hint: "you can interrupt me anytime — just start talking" },
  micoff:    { cls: "gray",   pulse: "",         label: "Mic off",               hint: "session is live · press Start mic to talk" },
  error:     { cls: "red",    pulse: "",         label: "Problem",               hint: "see the message in the history" },
};
let uiState = "boot";
function setState(name, hintOverride) {
  const s = STATES[name];
  if (!s) return;
  uiState = name;
  orb.className = "orb " + s.cls + (s.pulse ? " " + s.pulse : "");
  stateLabel.textContent = s.label;
  stateLabel.className = name;
  stateHint.textContent = hintOverride || s.hint;
}

/* ================= globals ================= */
let ws = null, wsReady = false;
let sessionReady = false;
let warnedDead = false;
let captureCtx = null, playCtx = null, proc = null, mediaStream = null;
let noiseNode = null, noiseOn = false;
let micOn = false;
let wsRetryDelay = 2000;
const latencies = [];

/* ================= websocket ================= */
function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen = () => {
    wsReady = true; dot.className = "dot on"; wsRetryDelay = 2000;
    if (warnedDead) sysmsg("connection restored");
    warnedDead = false;
    setState(sessionReady ? "micoff" : "boot");
  };
  ws.onclose = () => {
    wsReady = false; dot.className = "dot off";
    sessionReady = false;
    btnMic.disabled = true;
    btnMic.textContent = "Reconnecting…";
    if (micOn) stopMic();
    setState("boot", "connection dropped (mobile networks do this) · reconnecting…");
    setTimeout(connectWS, wsRetryDelay);
    wsRetryDelay = Math.min(wsRetryDelay * 2, 15000);
  };
  ws.onerror = () => {};
  ws.onmessage = (e) => {
    try { handleMsg(JSON.parse(e.data)); }
    catch (err) { sysmsg("client error: " + err.message, true); console.error(err); }
  };
}

function send(obj) {
  if (wsReady) {
    ws.send(JSON.stringify(obj));
  } else if (obj.type === "audio" && !warnedDead) {
    warnedDead = true;
    sysmsg("network dropped mid-sentence — your voice didn't reach the server", true);
  }
}

/* ================= mic: Safari/iOS safe, gate + activity signals ================= */
const ABS_MIN_GATE = 0.0025;
const FLOOR_MULT = 1.8;
const ABS_SPEECH_FLOOR = 0.012;
const END_DEBOUNCE_MS = 350;
const PREROLL_FRAMES = 5;

let lastSpoke = 0;
let noiseFloor = 0.0025;
let preroll = [];
let wasSpeaking = false;
let endTimer = null;
let framesSeen = 0;
let framesSent = 0;
let dbgTimer = 0;

function sendActivity(state) { send({ type: "activity", state }); }

function resampleTo16k(inp, srcRate) {
  if (srcRate === 16000) return inp;
  const ratio = srcRate / 16000;
  const n = Math.floor(inp.length / ratio);
  const out = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    const pos = i * ratio;
    const i0 = Math.floor(pos);
    const frac = pos - i0;
    const a = inp[i0];
    const b = inp[i0 + 1 < inp.length ? i0 + 1 : i0];
    out[i] = a + (b - a) * frac;
  }
  return out;
}

function updateDbg(speaking, gate, rms) {
  const now = performance.now();
  if (now - dbgTimer < 400) return;
  dbgTimer = now;
  if (dbg) {
    dbg.textContent =
      `ctx ${captureCtx ? captureCtx.sampleRate : "?"}Hz · ambient ${noiseFloor.toFixed(4)} · ` +
      `gate ${gate.toFixed(4)} · level ${rms.toFixed(4)} · frames ${framesSeen}/${framesSent}` +
      (speaking ? " · SPEAKING" : "");
  }
}

function startMic() {
  // Safari/iOS: create + resume the AudioContext synchronously inside the gesture
  captureCtx = new (window.AudioContext || window.webkitAudioContext)();
  if (captureCtx.state === "suspended") captureCtx.resume().catch(() => {});

  navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  }).then((stream) => {
    mediaStream = stream;
    const ctxRate = captureCtx.sampleRate; // iOS often gives 44.1k/48k; we resample
    const src = captureCtx.createMediaStreamSource(stream);
    proc = captureCtx.createScriptProcessor(1024, 1, 1);
    proc.onaudioprocess = (ev) => {
      const inp = ev.inputBuffer.getChannelData(0);
      framesSeen++;
      let sum = 0;
      for (let i = 0; i < inp.length; i++) sum += inp[i] * inp[i];
      const rms = Math.sqrt(sum / inp.length);
      meter.style.width = Math.min(100, rms * 900) + "%";

      if (rms < noiseFloor * 1.6) {
        noiseFloor = 0.95 * noiseFloor + 0.05 * rms;
      } else if (rms < 0.02) {
        noiseFloor = 0.99 * noiseFloor + 0.01 * rms;
      }
      const gate = Math.max(ABS_MIN_GATE, noiseFloor * FLOOR_MULT);
      const speaking = rms > gate || rms > ABS_SPEECH_FLOOR;
      updateDbg(speaking, gate, rms);

      if (framesSeen === 30) sysmsg(`mic live at ${ctxRate}Hz`);
      if (framesSeen === 200 && framesSent === 0) {
        sysmsg("still quiet — hold the phone closer and speak up", true);
      }

      if (speaking) {
        lastSpoke = performance.now();
        if (!wasSpeaking) {
          if (endTimer) { clearTimeout(endTimer); endTimer = null; }
          for (const frame of preroll) sendAudioFrame(frame, ctxRate);
          preroll = [];
          wasSpeaking = true;
          sendActivity("start");
          setState("listening");
        }
        sendAudioFrame(inp, ctxRate);
      } else {
        if (wasSpeaking) {
          wasSpeaking = false;
          preroll = [];
          endTimer = setTimeout(() => {
            endTimer = null;
            sendActivity("end");
            setState("thinking");
          }, END_DEBOUNCE_MS);
        } else if (preroll.length < PREROLL_FRAMES) {
          preroll.push(inp.slice());
        }
      }
    };
    src.connect(proc);
    // Safari/iOS: the graph must reach destination for onaudioprocess to fire
    const mute = captureCtx.createGain();
    mute.gain.value = 0;
    proc.connect(mute);
    mute.connect(captureCtx.destination);

    micOn = true;
    btnMic.textContent = "Stop mic";
    btnMic.classList.add("live");
    setState("ready", `mic live (${ctxRate}Hz) · speak your question now`);
    setTimeout(() => {
      if (micOn && framesSeen === 0) {
        sysmsg("mic produced no audio — reload the page or try Chrome on a laptop", true);
        setState("error");
      }
    }, 2500);
  }).catch((err) => {
    sysmsg("mic error: " + err.message, true);
    setState("error", err.message);
  });
}

function stopMic() {
  if (endTimer) { clearTimeout(endTimer); endTimer = null; }
  if (wasSpeaking) { wasSpeaking = false; sendActivity("end"); }
  if (proc) { proc.disconnect(); proc = null; }
  if (mediaStream) { mediaStream.getTracks().forEach((t) => t.stop()); mediaStream = null; }
  if (captureCtx) { captureCtx.close().catch(() => {}); captureCtx = null; }
  micOn = false;
  preroll = [];
  framesSeen = 0;
  framesSent = 0;
  noiseFloor = 0.0025;
  btnMic.textContent = "Start mic";
  btnMic.classList.remove("live");
  meter.style.width = "0%";
  setState("micoff");
}

function b64FromBytes(bytes) {
  let bin = "";
  const CHUNK = 0x8000;
  for (let i = 0; i < bytes.length; i += CHUNK) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK));
  }
  return btoa(bin);
}

function sendAudioFrame(inp, srcRate) {
  const pcm = resampleTo16k(inp, srcRate || 16000);
  const s16 = new Int16Array(pcm.length);
  for (let i = 0; i < pcm.length; i++) {
    const v = Math.max(-1, Math.min(1, pcm[i]));
    s16[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
  }
  framesSent++;
  send({ type: "audio", data: b64FromBytes(new Uint8Array(s16.buffer)) });
}

/* ================= playback (24k model audio -> device rate) ================= */
let nextTime = 0;
function ensurePlayCtx() {
  if (!playCtx) playCtx = new (window.AudioContext || window.webkitAudioContext)();
  if (playCtx.state === "suspended") playCtx.resume().catch(() => {});
  return playCtx;
}
function playChunk(b64) {
  const ctx = ensurePlayCtx();
  const raw = atob(b64);
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
  const ints = new Int16Array(bytes.buffer);
  const dstRate = ctx.sampleRate;
  let samples;
  if (24000 === dstRate) {
    samples = new Float32Array(ints.length);
    for (let i = 0; i < ints.length; i++) samples[i] = ints[i] / 32768;
  } else {
    const ratio = 24000 / dstRate;
    const n = Math.floor(ints.length / ratio);
    samples = new Float32Array(n);
    for (let i = 0; i < n; i++) {
      const pos = i * ratio;
      const i0 = Math.floor(pos);
      const frac = pos - i0;
      const a = ints[i0] / 32768;
      const b = ints[i0 + 1 < ints.length ? i0 + 1 : i0] / 32768;
      samples[i] = a + (b - a) * frac;
    }
  }
  const buf = ctx.createBuffer(1, samples.length, dstRate);
  buf.getChannelData(0).set(samples);
  const src = ctx.createBufferSource();
  src.buffer = buf;
  src.connect(ctx.destination);
  const now = ctx.currentTime;
  if (nextTime < now) nextTime = now;
  src.start(nextTime);
  nextTime += buf.duration;
}
function flushPlayback() { nextTime = playCtx ? playCtx.currentTime : 0; }

/* ================= plant noise toggle ================= */
function toggleNoise() {
  if (!noiseOn) {
    const ctx = ensurePlayCtx();
    const buf = ctx.createBuffer(1, ctx.sampleRate * 4, ctx.sampleRate);
    const d = buf.getChannelData(0);
    let last = 0;
    for (let i = 0; i < d.length; i++) {
      const white = Math.random() * 2 - 1;
      last = (last + 0.02 * white) / 1.02;
      d[i] = last * 3.5;
    }
    noiseNode = ctx.createBufferSource();
    noiseNode.buffer = buf;
    noiseNode.loop = true;
    const g = ctx.createGain(); g.gain.value = 0.12;
    noiseNode.connect(g); g.connect(ctx.destination);
    noiseNode.start();
    noiseOn = true;
    btnNoise.textContent = "Noise: on";
    btnNoise.classList.add("noise-on");
    sysmsg("plant noise on — demo mode");
  } else {
    if (noiseNode) { noiseNode.stop(); noiseNode = null; }
    noiseOn = false;
    btnNoise.textContent = "Noise";
    btnNoise.classList.remove("noise-on");
  }
}

/* ================= feed widgets ================= */
function sysmsg(text, isError) {
  const el = document.createElement("div");
  el.className = "sysmsg" + (isError ? " interrupted" : "");
  el.textContent = text;
  feed.appendChild(el);
  feed.parentElement.scrollTop = feed.parentElement.scrollHeight;
}

function bubble(role, text, partial) {
  const el = document.createElement("div");
  el.className = "bubble " + role + (partial ? " partial" : "");
  const who = document.createElement("div");
  who.className = "who";
  who.textContent = role === "user" ? "you" : "sahayak";
  const body = document.createElement("div");
  body.textContent = text;
  el.appendChild(who); el.appendChild(body);
  feed.appendChild(el);
  feed.parentElement.scrollTop = feed.parentElement.scrollHeight;
  return el;
}

function citationsUI(results) {
  const wrap = document.createElement("div");
  wrap.className = "citations";
  const label = document.createElement("div");
  label.className = "lbl";
  label.textContent = "grounded in:";
  wrap.appendChild(label);
  for (const r of results) {
    const chip = document.createElement("div");
    chip.className = "cite-chip";
    chip.innerHTML = "<b>" + esc(r.doc_id || "") + "</b> &nbsp;" + esc(r.title || "") +
      " · " + esc(r.section || "");
    wrap.appendChild(chip);
  }
  feed.appendChild(wrap);
  feed.parentElement.scrollTop = feed.parentElement.scrollHeight;
}

function actionCard(p) {
  const el = document.createElement("div");
  el.className = "action-card";
  const t = document.createElement("div");
  t.className = "t";
  t.textContent = "action · " + p.tool;
  const body = document.createElement("div");
  body.className = "mono";
  body.textContent = summarizeAction(p);
  el.appendChild(t); el.appendChild(body);
  feed.appendChild(el);
  feed.parentElement.scrollTop = feed.parentElement.scrollHeight;
}

function summarizeAction(p) {
  const r = p.result || {};
  switch (p.tool) {
    case "check_inventory":
      return r.found
        ? `${r.part_id} · qty ${r.qty} at ${r.location}` + (r.low_stock ? " (low stock!)" : "")
        : `part not found: ${r.query || ""}`;
    case "log_fault":
      return `fault ${r.fault_id} logged on ${r.machine_id} (${r.error_code})`;
    case "create_work_order":
      return `work order ${r.work_order_id} created · ${r.issue}`;
    case "resolve_work_order":
      return r.resolved ? `${r.work_order_id} resolved · MTTR ${r.mttr_minutes ?? "?"} min` : "resolve failed";
    case "escalate_to_engineer":
      return `${r.escalation_id}: ${r.reason}`;
    case "save_kb_entry":
      return `saved to knowledge base: ${r.title}`;
    default:
      return JSON.stringify(r).slice(0, 120);
  }
}

function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

/* ================= server messages ================= */
let partialUser = null, partialModel = null;

function handleMsg(m) {
  const p = m.payload || {};
  switch (m.type) {
    case "status":
      setState("boot", p.message || p.state || "");
      break;
    case "session_ready":
      sessionReady = true;
      btnMic.disabled = false;
      btnMic.textContent = micOn ? "Stop mic" : "Start mic";
      setState(micOn ? "ready" : "micoff", `session ready (${p.model}) · press Start mic and speak`);
      break;
    case "audio":
      if (uiState !== "listening") setState("speaking");
      playChunk(p.data);
      break;
    case "user_transcript_partial":
      if (!partialUser) partialUser = bubble("user", p.text, true);
      else partialUser.lastChild.textContent = p.text;
      break;
    case "user_transcript":
      if (partialUser) { partialUser.remove(); partialUser = null; }
      bubble("user", p.text);
      break;
    case "model_transcript_partial":
      if (!partialModel) partialModel = bubble("model", p.text, true);
      else partialModel.lastChild.textContent += p.text;
      break;
    case "model_transcript":
      if (partialModel) { partialModel.remove(); partialModel = null; }
      if (p.text) bubble("model", p.text);
      if (micOn) setState("ready", "ready for your next question");
      else setState("micoff");
      break;
    case "citations":
      citationsUI(p.results || []);
      break;
    case "tool_call":
      setState("thinking", "running " + p.name + " …");
      break;
    case "action":
      actionCard(p);
      break;
    case "latency":
      pushLatency(p.first_audio_ms);
      break;
    case "interrupted":
      flushPlayback();
      if (partialModel) { partialModel.remove(); partialModel = null; }
      sysmsg("barged in — stopped mid-sentence to hear you");
      document.getElementById("hud-barge").textContent =
        String(Number(document.getElementById("hud-barge").textContent || "0") + 1);
      break;
    case "go_away":
      sysmsg("session will end soon (" + p.minutes_left + " min) — reconnect when convenient", true);
      break;
    case "session_closed":
      setState("boot", "session ended · reconnecting…");
      break;
    case "error":
      sysmsg("error: " + (p.message || ""), true);
      setState("error", p.message || "unexpected error");
      console.error(p);
      break;
  }
}

function pushLatency(ms) {
  latencies.push(ms);
  if (latencies.length > 20) latencies.shift();
  const lastEl = document.getElementById("hud-lat");
  lastEl.textContent = ms + " ms";
  lastEl.className = "hud-val" + (ms > 2500 ? " warn" : "");
  const sorted = [...latencies].sort((a, b) => a - b);
  const mid = sorted[Math.floor(sorted.length / 2)];
  const p50El = document.getElementById("hud-p50");
  p50El.textContent = mid + " ms";
  p50El.className = "hud-val" + (mid > 2500 ? " warn" : "");
}

/* ================= wiring ================= */
btnMic.onclick = () => {
  if (!sessionReady) return;
  micOn ? stopMic() : startMic();
};
btnNoise.onclick = toggleNoise;
setInterval(() => send({ type: "ping" }), 10000);
window.onerror = (msg) => sysmsg("page error: " + msg, true);

setState("boot");
connectWS();
