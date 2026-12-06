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
const headSub = document.getElementById("head-sub");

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
  updateTyping(name);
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
const TURN_MAX_S = 15;           // a turn can never stay open longer than this
const QUIET_FORCE_S = 2;         // this much near silence forces the turn end
const QUIET_LEVEL = 0.012;       // clearly quieter than any speech

/* ================= speech gate (echo aware) ================= */
const gate = SahayakVad.createGate({ endHoldS: 0.55, bargeConfirmS: 0.30 });
let preroll = [];
let framesSeen = 0, framesSent = 0, dbgTimer = 0, lastOpen = false;
let openS = 0, quietS = 0;       // watchdog: how long the turn has been open

/* ================= websocket ================= */
let reconnectTimer = 0, wsConnecting = false;
function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  wsConnecting = true;
  ws.binaryType = "arraybuffer";
  ws.onopen = () => {
    wsConnecting = false;
    wsReady = true; dot.className = "dot on"; wsRetryDelay = 2000;
    if (warnedDead) sysmsg("connection restored");
    warnedDead = false;
    setState(sessionReady ? "micoff" : "boot");
  };
  ws.onclose = () => {
    wsConnecting = false;
    wsReady = false; dot.className = "dot off";
    sessionReady = false;
    btnMic.disabled = true;
    btnMic.textContent = "Connecting";
    btnStop.disabled = true;
    if (micOn) stopMic();
    stopAll();
    setState("boot", document.visibilityState === "hidden"
      ? "voice session paused, it reopens when you come back to this page"
      : "connection dropped, mobile networks do this. Reconnecting");
    scheduleReconnect();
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

/* A tab that is in the background (phone locked, another app open) must not
 * open a new voice session again and again: it reconnects only when the page
 * is shown again. */
function scheduleReconnect() {
  clearTimeout(reconnectTimer);
  reconnectTimer = 0;
  if (document.visibilityState === "hidden") return;
  reconnectTimer = setTimeout(() => { reconnectTimer = 0; connectWS(); }, wsRetryDelay);
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && ws && !wsReady && !wsConnecting && !reconnectTimer) {
    connectWS();
  }
});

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
    openS = 0;
    quietS = 0;
  }
  // safety net: a turn must never stay open forever. If the device playing
  // the demo audio keeps a small hum near the mic (just above the hold gate),
  // the normal 0.55 s silence rule never fires and Sahayak waits forever.
  if (ev.open) {
    openS += FRAME_S;
    quietS = rms < QUIET_LEVEL ? quietS + FRAME_S : 0;
  }
  let ended = ev.ended;
  if (ev.open && (openS >= TURN_MAX_S || quietS >= QUIET_FORCE_S) && gate.forceEnd()) {
    ended = true;
    ev.open = false;
  }
  if (ended) {
    dropTurn = false;                 // the technician's turn is complete
    turnDone = false;
  }
  preroll.push(data.pcm);
  if (preroll.length > PREROLL_FRAMES) preroll.shift();
  if (ev.open) sendAudio(data.pcm);
  if (ended) {
    sendActivity("end");
    setState("thinking");
  }
  lastOpen = ev.open;

  const now = performance.now();
  if (!saidMicLive && framesSeen === 30) {
    saidMicLive = true;
    sysmsg("mic is on, speak your question");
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
        `sent ${framesSeen}/${framesSent}` +
        (ev.open ? ` · SPEAKING ${openS.toFixed(0)}s` : "");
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
  if (!cutModel("stopped")) pendingAttach = [];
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
    dropStalePartial();          // captions left over from an older turn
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
/* A chat layout: Sahayak's lines on the left under her picture, the
 * technician's lines on the right. Source chips and action cards arrive
 * before her answer does, so they wait and then sit under her line. */
function scrollFeed() {
  feed.parentElement.scrollTop = feed.parentElement.scrollHeight;
}

function clock() {
  return new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/* One chat row. Rows from the same side that follow each other form a group:
 * the picture shows once and the bubbles sit close together. */
let lastSide = "", lastRowAt = 0;
function newRow(side) {
  const group = side === lastSide && performance.now() - lastRowAt < 180000;
  const row = document.createElement("div");
  row.className = "msg " + side + (group ? " group" : " first");
  if (side === "model") {
    const av = document.createElement("div");
    av.className = "avatar" + (group ? " ghost" : "");
    av.innerHTML = "<span>S</span>";
    row.appendChild(av);
  }
  const stack = document.createElement("div");
  stack.className = "stack";
  row.appendChild(stack);
  feed.appendChild(row);
  lastSide = side;
  lastRowAt = performance.now();
  return { row, stack };
}

function dropRow(el) {
  const row = el.closest(".msg");
  if (row && row.parentNode === feed) row.remove();
  lastSide = "";
}

function sysmsg(text, isError) {
  const el = document.createElement("div");
  el.className = "sysmsg" + (isError ? " interrupted" : "");
  el.textContent = text;
  feed.appendChild(el);
  lastSide = "";
  scrollFeed();
}

function dateChip(text) {
  const el = document.createElement("div");
  el.className = "datechip";
  el.textContent = text;
  feed.appendChild(el);
  scrollFeed();
}

const MIC_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 14a3 3 0 0 0 3-3V5a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3z"/><path d="M19 11a7 7 0 0 1-14 0H3a9 9 0 0 0 8 8.94V22h2v-2.06A9 9 0 0 0 21 11z"/></svg>';

/* small grey line in the corner of a finished bubble: time, a mic icon for
 * spoken lines, and a short tag such as "echo" or "interrupted" */
function addMeta(el, spoken, tag) {
  const meta = document.createElement("span");
  meta.className = "meta";
  if (tag) {
    const t = document.createElement("span");
    t.className = "tag";
    t.textContent = tag;
    meta.appendChild(t);
  }
  if (spoken) meta.insertAdjacentHTML("beforeend", MIC_ICON);
  const time = document.createElement("span");
  time.className = "time";
  time.textContent = clock();
  meta.appendChild(time);
  el.querySelector(".body").appendChild(meta);
}

function setBubbleText(el, text) { el.querySelector(".txt").textContent = text; }

function bubble(role, text, partial, cls, spoken) {
  const { stack } = newRow(role);
  const el = document.createElement("div");
  el.className = "bubble " + role + (partial ? " partial" : "") + (cls ? " " + cls : "");
  el.innerHTML = '<div class="body"><span class="txt"></span></div>';
  setBubbleText(el, text);
  stack.appendChild(el);
  if (!partial) addMeta(el, spoken, cls === "echo" ? "echo" : "");
  if (role === "user" && !partial) {
    closeConfirmCards();
    removeChips();
  }
  scrollFeed();
  return el;
}

/* a live bubble becomes final, in the same row, so picture and spacing stay */
function finishBubble(el, text, spoken, tag) {
  el.classList.remove("partial");
  if (text) setBubbleText(el, text);
  addMeta(el, spoken, tag);
  return el;
}

/* "Sahayak is thinking" sign with three dots, shown while she works */
let typingRow = null, typingLabel = null, typingTimer = 0, typingText = "thinking";
const TOOL_TYPING = {
  search_knowledge: "looking up the SOPs...",
  check_inventory: "checking stock...",
  list_work_orders: "checking work orders...",
  propose_action: "preparing the details for your yes...",
  log_fault: "logging the fault...",
  create_work_order: "creating the work order...",
  resolve_work_order: "closing the work order...",
  escalate_to_engineer: "calling the senior engineer...",
  save_kb_entry: "saving the fix...",
};
function showTyping() {
  if (!typingRow) {
    const { row, stack } = newRow("model");
    row.classList.add("typing");
    const b = document.createElement("div");
    b.className = "bubble typing";
    b.innerHTML = '<span class="dots"><i></i><i></i><i></i></span><span class="tlabel"></span>';
    stack.appendChild(b);
    typingRow = row;
    typingLabel = b.querySelector(".tlabel");
  }
  typingLabel.textContent = typingText;
  scrollFeed();
}
function hideTyping() {
  if (typingTimer) { clearTimeout(typingTimer); typingTimer = 0; }
  if (!typingRow) return;
  typingRow.remove();
  typingRow = null;
  typingLabel = null;
  lastSide = "";
}
function updateTyping(state) {
  if (state !== "thinking") { hideTyping(); return; }
  if (typingRow) { typingLabel.textContent = typingText; return; }
  // wait a moment, so very fast answers do not make the sign flash
  if (!typingTimer) typingTimer = setTimeout(() => { typingTimer = 0; showTyping(); }, 250);
}

let partialUser = null, partialModel = null, partialModelText = "";
let echoHintTimer = 0, greeted = false;

function hidePartialModel() {
  if (partialModel) dropRow(partialModel);
  partialModel = null;
  partialModelText = "";
}

/* she was interrupted or stopped: keep what she said so far, faded and
 * tagged, and hang the cards of that answer under it */
function cutModel(tag) {
  if (!partialModel) return null;
  const el = partialModel;
  partialModel = null;
  partialModelText = "";
  if (!el.querySelector(".txt").textContent.trim()) { dropRow(el); return null; }
  el.classList.remove("partial");
  el.classList.add("cut");
  addMeta(el, false, tag);
  lastModelStack = el.closest(".stack");
  flushAttach(true);
  return el;
}

/* Cards (sources, actions) reach the browser before her answer does. They
 * wait here and are placed under her newest line of the same turn. */
let pendingAttach = [], lastModelStack = null;
let turnSeq = 0;                 // counts the technician's turns

function newUserTurn() {         // a new technician line starts a new turn
  lastModelStack = null;
  pendingAttach = [];
  turnSeq++;
}

function dropStalePartial() {    // live captions that belong to an older turn
  if (partialModel && partialModel.turnSeq !== turnSeq) hidePartialModel();
}

function flushAttach(force) {
  if (!pendingAttach.length) return;
  let stack = lastModelStack || (partialModel && partialModel.closest(".stack"));
  if (!stack) {
    if (!force) return;
    stack = newRow("model").stack;   // the turn ended and she said nothing
  }
  for (const node of pendingAttach) stack.appendChild(node);
  pendingAttach = [];
  scrollFeed();
}

/* "sop-217-belt-tension" -> "SOP-217", "ticket-1012" -> "TK-1012" */
function sourceCode(id) {
  const m = /^([a-z]+)-(\d+)(?:-(hindi|tamil|english))?/i.exec(id || "");
  if (!m) return "";
  return (m[1].toLowerCase() === "ticket" ? "TK" : m[1].toUpperCase()) + "-" + m[2];
}

function citationsUI(results) {
  if (!results || !results.length) return;
  const wrap = document.createElement("div");
  wrap.className = "attach citations";
  const label = document.createElement("div");
  label.className = "t";
  label.textContent = results.length === 1 ? "Source" : "Sources";
  wrap.appendChild(label);
  for (const r of results.slice(0, 3)) {
    const code = sourceCode(r.doc_id);
    let rest = String(r.title || "").trim();
    if (code && rest.toLowerCase().includes(code.toLowerCase())) {
      // the title repeats the code ("SOP-217 Conveyor..."): show the code once
      rest = rest.replace(new RegExp("\\b" + code + "\\b", "i"), "").replace(/^[\s:·-]+/, "").trim();
    }
    if (!rest && code) rest = String(r.doc_id || "");
    const chip = document.createElement("div");
    chip.className = "cite-chip";
    chip.innerHTML = (code ? "<b>" + esc(code) + "</b>" : "") + esc(rest) +
      (r.section ? " · " + esc(r.section) : "");
    wrap.appendChild(chip);
  }
  pendingAttach.push(wrap);
  flushAttach(false);
}

const WRITE_TOOLS = new Set(["log_fault", "create_work_order", "resolve_work_order", "save_kb_entry"]);
const TOOL_TITLES = {
  check_inventory: "Stock check",
  list_work_orders: "Open work orders",
  log_fault: "Fault logged",
  create_work_order: "Work order created",
  resolve_work_order: "Work order closed",
  escalate_to_engineer: "Engineer called",
  save_kb_entry: "Saved to knowledge base",
};
const ACTION_NAMES = {
  create_work_order: "New work order", log_fault: "Log a fault", resolve_work_order: "Close work order",
  escalate_to_engineer: "Call an engineer", save_kb_entry: "Save to knowledge base",
};
const ARG_LABELS = {
  machine_id: "machine", error_code: "error", part_id: "part", work_order_id: "work order",
  severity: "severity", priority: "priority", issue: "issue", title: "title",
  description: "note", note: "note", quantity: "qty", reason: "reason",
};

/* "machine: Line 3 · priority: normal" (one value can be left out) */
function prettyArgs(a, skip) {
  return Object.entries(a || {})
    .filter(([k, v]) => v && String(v) !== skip)
    .map(([k, v]) => (ARG_LABELS[k] || k.replace(/_/g, " ")) + ": " + v).join(" · ");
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

function actionCard(p) {
  const a = p.args || {};
  const propose = p.tool === "propose_action";
  const done = WRITE_TOOLS.has(p.tool) && !p.held;
  const el = document.createElement("div");
  el.className = "attach action-card" + (p.held ? " held" : propose ? " confirm" : done ? " done" : "");
  const t = document.createElement("div");
  t.className = "t";
  t.textContent = p.held ? "Held until you say yes" : propose ? "Confirm action" : (TOOL_TITLES[p.tool] || "Action");
  const body = document.createElement("div");
  body.className = "a-body";
  const d = a.args || {};
  const main = d.issue || d.title || d.description || d.reason || "";
  body.textContent = p.held
    ? "Nothing is written yet. Say yes to go ahead: " + describeArgs(p.args)
    : propose ? [ACTION_NAMES[a.action] || "", main || a.summary || describeArgs(d)]
        .filter(Boolean).join(": ")
    : summarizeAction(p);
  el.appendChild(t);
  el.appendChild(body);
  if (propose) {
    const meta = document.createElement("div");
    meta.className = "a-meta";
    meta.textContent = prettyArgs(d, main);
    if (meta.textContent) el.appendChild(meta);
    const btns = document.createElement("div");
    btns.className = "a-btns";
    for (const [label, cls, reply] of [["Yes, confirm", "yes", "Haan, confirm karo"],
                                       ["No, cancel", "no", "Nahi, cancel karo"]]) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "btn " + cls;
      b.textContent = label;
      b.onclick = () => answerCard(el, b, reply);
      btns.appendChild(b);
    }
    el.appendChild(btns);
  }
  pendingAttach.push(el);
  flushAttach(false);
}

/* the technician tapped a button: it is sent as a typed line */
function answerCard(card, btn, reply) {
  if (card.classList.contains("answered") || card.classList.contains("closed")) return;
  card.classList.add("answered");
  btn.classList.add("picked");
  submitText(reply);
}

/* the technician answered by voice or by typing: the buttons are of no use now */
function closeConfirmCards() {
  for (const c of document.querySelectorAll(".action-card.confirm")) {
    if (!c.classList.contains("done")) c.classList.add("closed");
  }
}

/* the write went through after a yes: mark the request card as done */
function markConfirmDone() {
  const cards = document.querySelectorAll(".action-card.confirm:not(.done)");
  const c = cards[cards.length - 1];
  if (!c || (!c.classList.contains("closed") && !c.classList.contains("answered"))) return;
  c.classList.add("done");
  c.querySelector(".t").textContent = "Done after your yes";
}

const REGION_NAMES = {
  "asia-south1": "Mumbai", "asia-southeast1": "Singapore", "us-central1": "Iowa",
  "us-east4": "N. Virginia", "europe-west1": "Belgium", "europe-west4": "Netherlands",
};
function regionName(loc) { return REGION_NAMES[loc] || loc || "Vertex AI"; }

const QUICK_ASKS = ["E-217 error ka solution kya hai?", "BELT-T280 ka stock kitna hai?",
                    "Line 3 pe kaunse work order open hain?"];
function greet() {
  dateChip("Today");
  bubble("model", "Namaste! Main Sahayak hoon. Mic start karke apna sawaal boliye, ya yahin type karein.",
         false, "hello");
  const chips = document.createElement("div");
  chips.id = "quick-asks";
  chips.className = "chips";
  for (const q of QUICK_ASKS) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = q;
    b.onclick = () => submitText(q);
    chips.appendChild(b);
  }
  feed.appendChild(chips);
  scrollFeed();
}
function removeChips() {
  const c = document.getElementById("quick-asks");
  if (c) c.remove();
}

/* Demo data was cleared (from this screen or another one): start the chat
 * again with her welcome line and the numbers at zero. The voice session
 * itself stays open. */
let lastResetAt = 0;
function applyReset() {
  lastResetAt = Date.now();
  latencies.length = 0;
  for (const id of ["hud-lat", "hud-p50"]) {
    const el = document.getElementById(id);
    el.textContent = "...";
    el.className = "hud-val";
  }
  document.getElementById("hud-barge").textContent = "0";
  hideTyping();
  hidePartialModel();
  if (partialUser) { dropRow(partialUser); partialUser = null; }
  feed.innerHTML = "";
  lastSide = ""; lastModelStack = null; pendingAttach = [];
  greeted = true;
  greet();
  sysmsg("demo data cleared: work orders, faults, events and counters");
}

function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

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
      if (headSub && p.model) headSub.textContent = p.model + " · " + regionName(p.location);
      if (!greeted) { greeted = true; greet(); }
      if (p.reconnect) sysmsg(`conversation restored (${p.reconnect})`);
      setState(micOn ? "ready" : "micoff",
               `${p.model} in ${p.location || "Vertex AI"}, ${micOn ? "speak now" : "press Start mic and speak"}`);
      break;
    case "audio_start":
      hideTyping();
      break;
    case "user_transcript_partial":
      if (!partialUser) { newUserTurn(); partialUser = bubble("user", p.text, true); }
      else setBubbleText(partialUser, p.text);
      break;
    case "user_transcript": {
      const echo = !!p.echo;
      if (partialUser) {
        finishBubble(partialUser, p.text, true, echo ? "echo" : "");
        partialUser.classList.toggle("echo", echo);
      } else {
        newUserTurn();
        bubble("user", p.text, false, echo ? "echo" : "", true);
      }
      partialUser = null;
      if (echo) {
        sysmsg("that was Sahayak's own voice coming back into the mic", true);
        showEchoHint();
      }
      break;
    }
    case "model_transcript_partial":
      hideTyping();
      if (!partialModel) { partialModel = bubble("model", "", true); partialModel.turnSeq = turnSeq; }
      partialModelText += p.text;
      setBubbleText(partialModel, partialModelText);
      break;
    case "model_transcript":
      typingText = "thinking";
      if (partialModel) {
        finishBubble(partialModel, p.text, false, "");
      } else if (p.text) {
        partialModel = bubble("model", p.text);
      }
      if (partialModel) {
        lastModelStack = partialModel.closest(".stack");
        flushAttach(false);
      }
      partialModel = null;
      partialModelText = "";
      break;
    case "citations":
      citationsUI(p.results);
      break;
    case "tool_call":
      typingText = TOOL_TYPING[p.name] || "working on it...";
      setState("thinking", typingText);
      break;
    case "action":
      if (!p.held && WRITE_TOOLS.has(p.tool)) markConfirmDone();
      actionCard(p);
      break;
    case "latency":
      pushLatency(p.first_audio_ms);
      break;
    case "interrupted":
      stopAll();
      if (!cutModel("interrupted")) pendingAttach = [];   // that answer will not come
      turnDone = false;
      turnDoneAt = 0;
      sysmsg("interrupted, listening to you");
      document.getElementById("hud-barge").textContent =
        String(Number(document.getElementById("hud-barge").textContent || "0") + 1);
      if (micOn) setState("listening");
      break;
    case "turn_complete":
      if (uiState === "listening") break;   // this completes the answer that was interrupted
      typingText = "thinking";
      hideTyping();
      turnDone = true;
      turnDoneAt = performance.now();
      if (partialModel) {                    // no final line came: keep what she said
        finishBubble(partialModel, "", false, "");
        lastModelStack = partialModel.closest(".stack");
        partialModel = null;
        partialModelText = "";
      }
      flushAttach(true);
      if (dropTurn) {
        dropTurn = false;
        if (micOn) setState("ready", "ready for your next question");
      }
      break;
    case "reset":
      if (Date.now() - lastResetAt >= 1500) applyReset();   // another screen asked for it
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
/* a typed line or a tapped quick question: shown on the right, then sent */
function submitText(value) {
  const text = (value || "").trim();
  if (!text || !sessionReady) return false;
  stopAll();
  newUserTurn();
  bubble("user", text);
  dropTurn = false;
  turnDone = false;
  send({ type: "text", text });
  setState("thinking");
  return true;
}
textForm.onsubmit = (e) => {
  e.preventDefault();
  if (submitText(textInput.value)) textInput.value = "";
};
document.getElementById("btn-reset").onclick = async () => {
  if (!confirm("Clear all work orders, faults, escalations, events and counters? Every open screen is cleared too.")) return;
  try {
    const r = await fetch("/api/reset", { method: "POST" });
    if (r.ok) { if (Date.now() - lastResetAt >= 1500) applyReset(); }
    else sysmsg("reset failed, try again", true);
  } catch (e) {
    sysmsg("reset failed: " + e.message, true);
  }
};
setInterval(() => send({ type: "ping" }), 10000);
window.onerror = (msg) => sysmsg("page error: " + msg, true);

setState("boot");
connectWS();
