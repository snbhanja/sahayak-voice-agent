/* Sahayak voice client. State-machine driven UI. Vanilla JS, no build.
 *
 * Audio path follows Google's Live API browser guidance:
 * - mic: AudioWorklet, 20 ms frames resampled to 16 kHz, sent as binary frames
 * - speaker: 24 kHz PCM, small jitter buffer, every scheduled source is
 *   tracked so an interrupt can silence it at once
 * - turns: the echo-aware speech gate in vad.js sends activity start / end
 */
"use strict";

/* ================= element handles ================= */
const feed = document.getElementById("feed");
const btnMic = document.getElementById("btn-mic");
const btnNoise = document.getElementById("btn-noise");
const btnStop = document.getElementById("btn-stop");
const dot = document.getElementById("status-dot");
const meter = document.getElementById("mic-meter-fill");
const orb = document.getElementById("orb");
const stateLabel = document.getElementById("state-label");
const stateHint = document.getElementById("state-hint");
const dbg = document.getElementById("dbg");
const echoHint = document.getElementById("echo-hint");
const textForm = document.getElementById("text-form");
const textInput = document.getElementById("text-input");

/* ================= state machine ================= */
const STATES = {
  boot:      { cls: "gray",  pulse: "",          label: "Connecting",            hint: "opening the voice session" },
  ready:     { cls: "blue",  pulse: "",          label: "Ready",                 hint: "speak your question, pause when you are done" },
  listening: { cls: "red",   pulse: "pulse-fast", label: "Listening",             hint: "go on, pause for a moment when you are done" },
  thinking:  { cls: "amber", pulse: "pulse",     label: "Thinking",              hint: "checking the SOPs and deciding what to do" },
  speaking:  { cls: "green", pulse: "pulse",     label: "Sahayak is speaking",   hint: "you can interrupt: just start talking" },
  micoff:    { cls: "gray",  pulse: "",          label: "Mic is off",            hint: "the session is live, press Start mic to talk" },
  error:     { cls: "red",   pulse: "",          label: "Problem",               hint: "see the message in the history" },
};
let uiState = "boot";
let stateChangedAt = performance.now();
function setState(name, hintOverride) {
  const s = STATES[name];
  if (!s) return;
  if (name !== uiState) stateChangedAt = performance.now();
  uiState = name;
  orb.className = "orb " + s.cls + (s.pulse ? " " + s.pulse : "");
  stateLabel.textContent = s.label;
  stateLabel.className = name;
  stateHint.textContent = hintOverride || s.hint;
}

/* ================= globals ================= */
let ws = null, wsReady = false;
let sessionReady = false;
let turnDone = true;             // did Sahayak finish the current turn?
let turnDoneAt = 0;
let warnedDead = false;
let captureCtx = null, playCtx = null, worklet = null, proc = null, mediaStream = null;
let noiseNode = null, noiseOn = false;
let micOn = false;
let micMode = "worklet";
let saidMicLive = false, saidQuiet = false;
let wsRetryDelay = 2000;
const latencies = [];

const FRAME_S = 0.02;            // one mic frame = 20 ms = 640 bytes
const PREROLL_FRAMES = 8;        // 160 ms kept before the gate opens
const JITTER_S = 0.22;           // playback buffer at the start of a turn
const MIN_CHUNK_S = 0.06;        // do not schedule pieces smaller than this

/* ================= speech gate (echo aware) ================= */
const gate = SahayakVad.createGate({ endHoldS: 0.55, bargeConfirmS: 0.30 });
let preroll = [];
let framesSeen = 0, framesSent = 0, dbgTimer = 0, lastOpen = false;

/* ================= websocket ================= */
function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.binaryType = "arraybuffer";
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
    btnMic.textContent = "Connecting";
    btnStop.disabled = true;
    if (micOn) stopMic();
    stopAll();
    setState("boot", "connection dropped, mobile networks do this. Reconnecting");
    setTimeout(connectWS, wsRetryDelay);
    wsRetryDelay = Math.min(wsRetryDelay * 2, 15000);
  };
  ws.onerror = () => {};
  ws.onmessage = (e) => {
    try {
      if (typeof e.data === "string") handleMsg(JSON.parse(e.data));
      else onPcm(e.data);
    } catch (err) { sysmsg("client error: " + err.message, true); console.error(err); }
  };
}

function send(obj) {
  if (wsReady) {
    ws.send(JSON.stringify(obj));
  } else if (obj.type === "activity" && !warnedDead) {
    warnedDead = true;
    sysmsg("network dropped, your voice did not reach the server", true);
  }
}

function sendActivity(state) { send({ type: "activity", state }); }

function sendAudio(buffer) {
  framesSent++;
  if (wsReady) ws.send(buffer);
}

/* ================= mic ================= */
function legacyFrame(inp, rate) {
  // ScriptProcessor fallback: resample to 320 samples with carry-over
  const ratio = rate / 16000;
  const all = legacyCarry.length ? concatFloat(legacyCarry, inp) : inp;
  const n = Math.floor(all.length / ratio);
  const out = new Float32Array(n);
  let sum = 0;
  for (let i = 0; i < n; i++) {
    const pos = i * ratio;
    const i0 = Math.floor(pos);
    const v = all[i0] + (all[i0 + 1] - all[i0]) * (pos - i0);
    out[i] = v;
    sum += v * v;
  }
  legacyCarry = all.slice(n * ratio);
  return { pcm: floatToInt16(out).buffer, rms: Math.sqrt(sum / n) };
}
let legacyCarry = new Float32Array(0);
function concatFloat(a, b) {
  const out = new Float32Array(a.length + b.length);
  out.set(a, 0); out.set(b, a.length);
  return out;
}
function floatToInt16(f) {
  const out = new Int16Array(f.length);
  for (let i = 0; i < f.length; i++) {
    let v = f[i];
    if (v > 1) v = 1; else if (v < -1) v = -1;
    out[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
  }
  return out;
}

async function startMic() {
  // Safari on iOS needs the AudioContext created inside the tap gesture
  const AC = window.AudioContext || window.webkitAudioContext;
  captureCtx = new AC();
  if (captureCtx.state === "suspended") captureCtx.resume().catch(() => {});
  saidMicLive = false; saidQuiet = false;
  gate.reset();
  preroll = [];
  framesSeen = 0; framesSent = 0;

  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch (err) {
    sysmsg("mic error: " + err.message, true);
    setState("error", err.message);
    return;
  }
  mediaStream = stream;
  const src = captureCtx.createMediaStreamSource(stream);
  // iOS Safari only pulls audio through a graph that reaches the speaker
  const mute = captureCtx.createGain();
  mute.gain.value = 0;
  mute.connect(captureCtx.destination);

  let mode = "worklet";
  if (captureCtx.audioWorklet) {
    try {
      await captureCtx.audioWorklet.addModule("/static/pcm-worklet.js");
      worklet = new AudioWorkletNode(captureCtx, "sahayak-pcm",
        { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] });
      // window.__muteRealMic lets the automated test feed synthetic frames instead
      worklet.port.onmessage = (e) => { if (!window.__muteRealMic) onFrame(e.data); };
      src.connect(worklet);
      worklet.connect(mute);
    } catch (err) {
      worklet = null;
    }
  }
  if (!worklet) {
    mode = "script";
    proc = captureCtx.createScriptProcessor(1024, 1, 1);
    proc.onaudioprocess = (e) => {
      if (!window.__muteRealMic) onFrame(legacyFrame(e.inputBuffer.getChannelData(0), captureCtx.sampleRate));
    };
    src.connect(proc);
    proc.connect(mute);
  }

  micOn = true;
  micMode = mode;
  turnDone = true;
  btnMic.textContent = "Stop mic";
  btnMic.classList.add("live");
  setState("ready", `mic live (${captureCtx.sampleRate} Hz), speak your question now`);
}

function onFrame(data) {
  if (!micOn) return;
  const rms = data.rms;
  framesSeen++;
  meter.style.width = Math.min(100, rms * 900) + "%";

  const ev = gate.step(rms, FRAME_S, playAudible());
  if (ev.started) {
    for (const f of preroll) sendAudio(f);
    sendActivity("start");
    turnDone = false;
    hidePartialModel();
    setState("listening");
  }
  if (ev.ended) {
    dropTurn = false;                 // the technician's turn is complete
    turnDone = false;
  }
  preroll.push(data.pcm);
  if (preroll.length > PREROLL_FRAMES) preroll.shift();
  if (ev.open) sendAudio(data.pcm);
  if (ev.ended) {
    sendActivity("end");
    setState("thinking");
  }
  lastOpen = ev.open;

  const now = performance.now();
  if (!saidMicLive && framesSeen === 30) {
    saidMicLive = true;
    sysmsg(`mic live (${micMode}, ${captureCtx.sampleRate} Hz)`);
  }
  if (!saidQuiet && framesSeen === 400 && framesSent === 0) {
    saidQuiet = true;
    sysmsg("still quiet: hold the phone closer and speak up", true);
  }
  if (now - dbgTimer > 400) {
    dbgTimer = now;
    const g = gate.info();
    if (dbg) {
      dbg.textContent =
        `${micMode} ${captureCtx.sampleRate}Hz · ambient ${g.ambient.toFixed(4)} · ` +
        `barge gate ${g.bargeGate.toFixed(3)} · echo ${g.echo.toFixed(3)} · level ${rms.toFixed(4)} · ` +
        `sent ${framesSeen}/${framesSent}` + (ev.open ? " · SPEAKING" : "");
    }
  }
}

function stopMic() {
  if (gate.isOpen()) sendActivity("end");
  if (worklet) { try { worklet.port.close(); worklet.disconnect(); } catch (e) {} worklet = null; }
  if (proc) { try { proc.disconnect(); } catch (e) {} proc = null; }
  if (mediaStream) { mediaStream.getTracks().forEach((t) => t.stop()); mediaStream = null; }
  if (captureCtx) { captureCtx.close().catch(() => {}); captureCtx = null; }
  micOn = false;
  gate.reset();
  preroll = [];
  framesSeen = 0; framesSent = 0;
  btnMic.textContent = "Start mic";
  btnMic.classList.remove("live");
  meter.style.width = "0%";
  if (sessionReady) setState("micoff");
}

/* Interrupt button: silence Sahayak now and wait for the technician.
 * The rest of the current answer is dropped on this side. The model itself is
 * interrupted the moment the technician starts speaking (activity start),
 * which is a clean barge-in. A forced "silent turn" would make her repeat
 * the answer, so the button never opens a turn on its own. */
let dropTurn = false;
function tapInterrupt() {
  if (!sessionReady || !play.on) return;
  stopAll();
  hidePartialModel();
  dropTurn = true;
  turnDone = false;
  if (gate.isOpen()) return;          // the technician is already talking
  if (micOn) setState("ready", "Sahayak stopped. Speak when you are ready");
  else setState("micoff", "Sahayak stopped, press Start mic to talk");
}

/* ================= playback: 24 kHz model audio ================= */
const play = { on: false, startAt: 0, endAt: 0, sources: new Set(), pending: [], pendingBytes: 0, totalS: 0 };

function ensurePlayCtx() {
  if (!playCtx) playCtx = new (window.AudioContext || window.webkitAudioContext)();
  if (playCtx.state === "suspended") playCtx.resume().catch(() => {});
  return playCtx;
}

function playAudible() {
  if (!play.on || !playCtx) return false;
  const t = playCtx.currentTime;
  if (t < play.startAt) return false;
  if (t < play.endAt) return true;
  // a short gap inside one answer still counts as speaking, so the speech
  // gate keeps its learned echo level and does not re-learn on every gap
  return !turnDone && (t - play.endAt) < 1.5;
}

function stopAll() {
  for (const s of play.sources) {
    try { s.onended = null; s.stop(); } catch (e) {}
  }
  play.sources.clear();
  play.pending = [];
  play.pendingBytes = 0;
  play.on = false;
}

/* Int16 at 24 kHz -> Float32 at the device rate */
function toDeviceSamples(ints, dstRate) {
  if (dstRate === 24000) {
    const out = new Float32Array(ints.length);
    for (let i = 0; i < ints.length; i++) out[i] = ints[i] / 32768;
    return out;
  }
  const ratio = 24000 / dstRate;
  const n = Math.floor(ints.length / ratio);
  const out = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    const pos = i * ratio;
    const i0 = Math.floor(pos);
    const a = ints[i0] / 32768;
    const b = ints[Math.min(i0 + 1, ints.length - 1)] / 32768;
    out[i] = a + (b - a) * (pos - i0);
  }
  return out;
}

function onPcm(buffer) {
  if (dropTurn) return;
  const ctx = ensurePlayCtx();
  const bytes = new Uint8Array(buffer);
  play.pending.push(bytes);
  play.pendingBytes += bytes.length;
  if (play.pendingBytes < 4800) return;          // wait for at least 50 ms of audio

  const all = new Uint8Array(play.pendingBytes);
  let off = 0;
  for (const p of play.pending) { all.set(p, off); off += p.length; }
  play.pending = [];
  play.pendingBytes = 0;

  // a new answer begins while old audio still plays: drop the old audio
  if (turnDone && play.on) stopAll();
  const fresh = !play.on;
  if (fresh) {
    play.on = true;
    play.startAt = ctx.currentTime + JITTER_S;
    play.endAt = play.startAt;
  }
  const usableLen = all.length - (all.length % 2);   // whole samples only
  const ints = new Int16Array(all.buffer, 0, usableLen / 2);
  const samples = toDeviceSamples(ints, ctx.sampleRate);
  const buf = ctx.createBuffer(1, samples.length, ctx.sampleRate);
  buf.getChannelData(0).set(samples);
  const src = ctx.createBufferSource();
  src.buffer = buf;
  src.connect(ctx.destination);
  src.onended = () => play.sources.delete(src);
  const now = ctx.currentTime;
  // ran dry in the middle of a turn: buffer a little again
  if (play.endAt < now + MIN_CHUNK_S) play.endAt = now + MIN_CHUNK_S;
  src.start(play.endAt);
  play.endAt += buf.duration;
  play.totalS += buf.duration;
  play.sources.add(src);
  if (fresh) {
    hidePartialModel();
    setState("speaking");
  }
}

/* back to "ready" once Sahayak finished speaking and the turn is complete */
setInterval(() => {
  if (!sessionReady) return;
  const now = performance.now();
  if (play.on && playCtx && turnDone && playCtx.currentTime >= play.endAt + 0.25) {
    play.on = false;
  }
  if (!play.on && turnDone &&
      (uiState === "speaking" || (uiState === "thinking" && now - turnDoneAt > 1500))) {
    if (micOn) {
      setState("ready", uiState === "thinking" ? "I did not catch any words, please try again"
                                               : "ready for your next question");
    } else {
      setState("micoff");
    }
  }
  // nothing came back for a long time: let the technician try again
  if (micOn && uiState === "thinking" && !play.on && now - stateChangedAt > 12000) {
    setState("ready", "no answer came back, please repeat your question");
  }
}, 120);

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
    sysmsg("plant noise on, demo mode");
  } else {
    if (noiseNode) { noiseNode.stop(); noiseNode = null; }
    noiseOn = false;
    btnNoise.textContent = "Noise";
    btnNoise.classList.remove("noise-on");
  }
}

/* ================= feed widgets ================= */
function scrollFeed() {
  feed.parentElement.scrollTop = feed.parentElement.scrollHeight;
}

function sysmsg(text, isError) {
  const el = document.createElement("div");
  el.className = "sysmsg" + (isError ? " interrupted" : "");
  el.textContent = text;
  feed.appendChild(el);
  scrollFeed();
}

function bubble(role, text, partial, cls) {
  const el = document.createElement("div");
  el.className = "bubble " + role + (partial ? " partial" : "") + (cls ? " " + cls : "");
  const who = document.createElement("div");
  who.className = "who";
  who.textContent = role === "user" ? "you" : "sahayak";
  const body = document.createElement("div");
  body.textContent = text;
  el.appendChild(who); el.appendChild(body);
  feed.appendChild(el);
  scrollFeed();
  return el;
}

function citationsUI(results) {
  if (!results || !results.length) return;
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
  scrollFeed();
}

function actionCard(p) {
  const el = document.createElement("div");
  el.className = "action-card" + (p.held ? " held" : "");
  const t = document.createElement("div");
  t.className = "t";
  const a = p.args || {};
  t.textContent = p.held ? "waiting for your yes · " + p.tool
    : p.tool === "propose_action" ? "confirm · " + (a.action || "")
    : "action · " + p.tool;
  const body = document.createElement("div");
  body.className = "mono";
  body.textContent = p.held ? "held until you confirm: " + describeArgs(p.args)
    : p.tool === "propose_action"
      ? "Sahayak will do this only after you say yes: " + (a.summary || describeArgs(a.args))
      : summarizeAction(p);
  el.appendChild(t); el.appendChild(body);
  feed.appendChild(el);
  scrollFeed();
}

function describeArgs(a) {
  const parts = [];
  for (const k of ["machine_id", "error_code", "work_order_id", "part_id", "issue", "title"]) {
    if (a && a[k]) parts.push(a[k]);
  }
  return parts.join(" · ") || JSON.stringify(a || {}).slice(0, 120);
}

function summarizeAction(p) {
  const r = p.result || {};
  switch (p.tool) {
    case "check_inventory":
      return r.found
        ? `${r.part_id} · qty ${r.qty} at ${r.location}` + (r.low_stock ? " (low stock)" : "")
        : `part not found: ${r.query || ""}`;
    case "log_fault":
      return `fault ${r.fault_id} logged on ${r.machine_id} (${r.error_code})`;
    case "create_work_order":
      return `work order ${r.work_order_id} created · ${r.issue}`;
    case "resolve_work_order":
      return r.resolved ? `${r.work_order_id} resolved · repair time ${r.mttr_minutes ?? "?"} min` : "resolve failed";
    case "escalate_to_engineer":
      return `${r.escalation_id}: ${r.reason}`;
    case "save_kb_entry":
      return `saved to knowledge base: ${r.title}`;
    case "list_work_orders":
      return (r.work_orders || []).map((w) => `${w.id} ${w.machine_id}: ${w.issue}`).join("; ") || "no open work orders";
    default:
      return (r.message || JSON.stringify(r)).slice(0, 160);
  }
}

function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

let partialUser = null, partialModel = null, partialModelText = "";
let echoHintTimer = 0;

function hidePartialModel() {
  if (partialModel) { partialModel.remove(); partialModel = null; }
  partialModelText = "";
}

function showEchoHint() {
  if (!echoHint) return;
  echoHint.classList.add("show");
  if (echoHintTimer) clearTimeout(echoHintTimer);
  echoHintTimer = setTimeout(() => echoHint.classList.remove("show"), 12000);
}

/* ================= server messages ================= */
const DROPPED_EVENTS = new Set(["model_transcript_partial", "model_transcript", "tool_call",
  "tool_result", "citations", "latency", "audio_start"]);

function handleMsg(m) {
  const p = m.payload || {};
  if (dropTurn && DROPPED_EVENTS.has(m.type)) return;   // belongs to the answer the technician skipped
  switch (m.type) {
    case "status":
      if (p.state === "reconnecting") {
        setState("boot", "voice link was reset, restoring the conversation");
        sysmsg("reconnecting and restoring the conversation");
      }
      break;
    case "session_ready":
      sessionReady = true;
      btnMic.disabled = false;
      btnStop.disabled = false;
      btnMic.textContent = micOn ? "Stop mic" : "Start mic";
      if (p.reconnect) sysmsg(`conversation restored (${p.reconnect})`);
      setState(micOn ? "ready" : "micoff",
               `${p.model} in ${p.location || "Vertex AI"}, ${micOn ? "speak now" : "press Start mic and speak"}`);
      break;
    case "audio_start":
      break;
    case "user_transcript_partial":
      if (!partialUser) partialUser = bubble("user", p.text, true);
      else partialUser.lastChild.textContent = p.text;
      break;
    case "user_transcript":
      if (partialUser) { partialUser.remove(); partialUser = null; }
      bubble("user", p.text, false, p.echo ? "echo" : "");
      if (p.echo) {
        sysmsg("that was Sahayak's own voice coming back into the mic", true);
        showEchoHint();
      }
      break;
    case "model_transcript_partial":
      if (!partialModel) partialModel = bubble("model", "", true);
      partialModelText += p.text;
      partialModel.lastChild.textContent = partialModelText;
      break;
    case "model_transcript":
      hidePartialModel();
      if (p.text) bubble("model", p.text);
      break;
    case "citations":
      citationsUI(p.results);
      break;
    case "tool_call":
      setState("thinking", "running " + p.name + " ...");
      break;
    case "action":
      actionCard(p);
      break;
    case "latency":
      pushLatency(p.first_audio_ms);
      break;
    case "interrupted":
      stopAll();
      hidePartialModel();
      turnDone = false;
      turnDoneAt = 0;
      sysmsg("interrupted, listening to you");
      document.getElementById("hud-barge").textContent =
        String(Number(document.getElementById("hud-barge").textContent || "0") + 1);
      if (micOn) setState("listening");
      break;
    case "turn_complete":
      if (uiState === "listening") break;   // this completes the answer that was interrupted
      turnDone = true;
      turnDoneAt = performance.now();
      if (dropTurn) {
        dropTurn = false;
        if (micOn) setState("ready", "ready for your next question");
      }
      break;
    case "go_away":
      break;   // the server reconnects by itself and restores the session
    case "session_closed":
      // the server gave up on this Live session: drop the socket so the
      // normal reconnect logic opens a fresh one
      sessionReady = false;
      setState("boot", "voice session ended, opening a new one");
      try { ws.close(); } catch (e) {}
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
  if (micOn) { stopMic(); return; }
  ensurePlayCtx();                       // unlock audio in the same gesture
  startMic().catch((err) => {
    sysmsg("mic error: " + err.message, true);
    setState("error", err.message);
  });
};
btnStop.onclick = tapInterrupt;
btnNoise.onclick = toggleNoise;
textForm.onsubmit = (e) => {
  e.preventDefault();
  const text = textInput.value.trim();
  if (!text || !sessionReady) return;
  textInput.value = "";
  bubble("user", text);
  stopAll();
  dropTurn = false;
  turnDone = false;
  send({ type: "text", text });
  setState("thinking");
};
setInterval(() => send({ type: "ping" }), 10000);
window.onerror = (msg) => sysmsg("page error: " + msg, true);

setState("boot");
connectWS();
