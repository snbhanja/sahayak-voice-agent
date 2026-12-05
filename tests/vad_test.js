/* Unit tests for the speech gate (static/vad.js).
 * Runs in Node with simulated mic levels: room noise, speech and echo.
 * Run:  node tests/vad_test.js
 */
"use strict";

const { createGate, percentile } = require("../static/vad.js");

const DT = 0.02;   // one mic frame: 20 ms (see static/pcm-worklet.js)
let passed = 0;
let failed = 0;

function check(name, ok, detail) {
  const line = "  " + (ok ? "PASS " : "FAIL ") + name + (detail ? "   [" + detail + "]" : "");
  console.log(line);
  if (ok) passed++; else failed++;
}

function rng(seed) {
  let a = seed >>> 0;
  return function () {
    a |= 0; a = a + 0x6D2B79F5 | 0;
    let t = Math.imul(a ^ a >>> 15, 1 | a);
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
    return ((t ^ t >>> 14) >>> 0) / 4294967296;
  };
}

/* Syllable-like loudness: loud vowels, softer consonants, gaps.
 * `level` is the average loudness of the voice. */
function speech(t, level, r) {
  const ph = t % 0.25;
  const m = ph < 0.12 ? 1.5 : ph < 0.18 ? 0.5 : 0.14;
  return level * m * (0.85 + 0.3 * r());
}

function room(r) { return 0.003 * (0.7 + 0.6 * r()); }

/* Runs the gate for `seconds`.
 * level(t, r) -> frame loudness. agent(t, events) -> is Sahayak speaking. */
function run(gate, seconds, level, agent) {
  const r = rng(7);
  const events = [];
  let t = 0;
  while (t < seconds) {
    const active = agent ? agent(t, events) : false;
    const res = gate.step(level(t, r, active), DT, active);
    if (res.started) events.push({ t, type: "start" });
    if (res.ended) events.push({ t, type: "end" });
    t += DT;
  }
  return events;
}

const starts = (ev) => ev.filter((e) => e.type === "start");
const ends = (ev) => ev.filter((e) => e.type === "end");
const near = (a, b, tol) => Math.abs(a - b) <= tol;

console.log("1. quiet room");
{
  const ev = run(createGate(), 4, (t, r) => room(r));
  check("no turn opens in a quiet room", ev.length === 0, ev.length + " events");
}

console.log("2. a question with a short pause in the middle");
{
  const gate = createGate();
  const ev = run(gate, 5, (t, r) => {
    const talking = (t > 0.5 && t < 1.5) || (t > 1.75 && t < 3.0);
    return talking ? speech(t, 0.08, r) : room(r);
  });
  const s = starts(ev), e = ends(ev);
  check("exactly one turn", s.length === 1 && e.length === 1,
        s.length + " starts, " + e.length + " ends");
  if (s.length === 1 && e.length === 1) {
    check("opens about 0.12s after the first word", near(s[0].t, 0.63, 0.08), "opened at " + s[0].t.toFixed(2));
    check("a 250ms pause does not split the turn", e[0].t > 3.0, "closed at " + e[0].t.toFixed(2));
    check("closes about 0.55s after the last word", near(e[0].t, 3.55, 0.1), "closed at " + e[0].t.toFixed(2));
  }
}

console.log("3. Sahayak speaks, mic hears only her echo (no interrupt allowed)");
for (const E of [0.012, 0.02, 0.035, 0.06, 0.09]) {
  const ev = run(createGate(), 12,
    (t, r, active) => (active ? speech(t, E, r) : room(r)),
    (t) => t > 0.3);
  check("echo level " + E + ": no false turn", starts(ev).length === 0,
        starts(ev).length + " false turns");
}

console.log("4. the user interrupts while Sahayak speaks");
{
  const gate = createGate();
  const ev = run(gate, 7, (t, r, active) => {
    let v = active ? speech(t, 0.02, r) : room(r);
    if (t > 3.0 && t < 4.5) v += speech(t, 0.12, r);
    return v;
  }, (t, events) => {
    const s = events.find((e) => e.type === "start");
    return t < 3.0 || (s && t < s.t + 0.4);   // she stops 0.4s after the interrupt
  });
  const s = starts(ev), e = ends(ev);
  check("interrupt is detected once", s.length === 1, s.length + " starts");
  check("interrupt detected within 0.5s of speaking", s.length === 1 && s[0].t > 3.0 && s[0].t < 3.5,
        s.length ? "at " + s[0].t.toFixed(2) : "");
  check("interrupt turn closes after the user pauses", e.length === 1 && near(e[0].t, 5.05, 0.12),
        e.length ? "at " + e[0].t.toFixed(2) : "no end");
}

console.log("5. quiet interrupt on top of echo");
{
  const ev = run(createGate(), 7, (t, r, active) => {
    let v = active ? speech(t, 0.02, r) : room(r);
    if (t > 3.0 && t < 4.8) v += speech(t, 0.045, r);
    return v;
  }, (t, events) => t < 3.0 || t < ((events.find((e) => e.type === "start") || { t: 9 }).t + 0.4));
  const s = starts(ev);
  check("quiet speech (0.045) still interrupts within 0.8s", s.length === 1 && s[0].t > 3.0 && s[0].t < 3.8,
        s.length ? "at " + s[0].t.toFixed(2) : "never");
}

console.log("6. noise that rises after the user stops (phone auto-gain)");
{
  const ev = run(createGate(), 6, (t, r) => {
    if (t > 0.5 && t < 2.0) return speech(t, 0.08, r);
    if (t > 2.0) return 0.014 * (0.7 + 0.6 * r());
    return room(r);
  });
  check("no second turn from pumped-up noise", starts(ev).length === 1,
        starts(ev).length + " starts");
}

console.log("7. quiet talker");
{
  const ev = run(createGate(), 3, (t, r) => (t > 0.5 && t < 1.8 ? speech(t, 0.016, r) : room(r)));
  check("quiet speech (0.016) opens a turn", starts(ev).length === 1 && starts(ev)[0].t < 0.8,
        starts(ev).length ? "at " + starts(ev)[0].t.toFixed(2) : "never");
}

console.log("8. interrupt during the echo learning window");
{
  const ev = run(createGate(), 4, (t, r, active) => {
    let v = active ? speech(t, 0.02, r) : room(r);
    if (t > 0.2 && t < 2.0) v += speech(t, 0.15, r);
    return v;
  }, (t, events) => t < ((events.find((e) => e.type === "start") || { t: 9 }).t + 0.4));
  const s = starts(ev);
  // the user's voice is learned as "echo" here, so the gate rises to its
  // ceiling and the interrupt takes a little longer than usual
  check("interrupt waits for the 0.6s learning window, then fires", s.length === 1 && s[0].t >= 0.6 && s[0].t < 1.5,
        s.length ? "at " + s[0].t.toFixed(2) : "never");
}

console.log("9. echo tail right after Sahayak stops");
{
  const ev = run(createGate(), 3, (t, r) => (t < 0.5 ? speech(t, 0.03, r) : room(r)),
    (t) => t < 0.35);
  check("the fading echo does not open a turn", starts(ev).length === 0, starts(ev).length + " starts");
}

console.log("10. a short click");
{
  const ev = run(createGate(), 2, (t, r) => (t > 0.5 && t < 0.56 ? 0.06 : room(r)));
  check("a 60ms click does not open a turn", starts(ev).length === 0, starts(ev).length + " starts");
}

console.log("11. random rooms and echo levels");
{
  let falseTurns = 0;
  for (let seed = 1; seed <= 300; seed++) {
    const r = rng(seed);
    const ambient = 0.002 + 0.004 * r();
    const E = 0.008 + 0.082 * r();
    const phase = r();
    const ev = run(createGate(), 10, (t, rr, active) => {
      const v = ambient * (0.7 + 0.6 * rr());
      return active ? v + speech(t + phase, E, rr) : v;
    }, (t) => t > 0.2);
    falseTurns += starts(ev).length;
  }
  check("300 random runs, echo up to 0.09: zero false turns", falseTurns === 0, falseTurns + " false turns");
}

console.log("12. interrupt button (forceStart)");
{
  const gate = createGate();
  const r = rng(3);
  let t = 0;
  const ev = [];
  let opened = false;
  while (t < 5) {
    if (!opened && t > 0.2) { gate.forceStart(); opened = true; ev.push({ t, type: "tap" }); }
    let v = room(r);
    if (t > 1.0 && t < 2.0) v = speech(t, 0.08, r);
    const res = gate.step(v, DT, false);
    if (res.ended) ev.push({ t, type: "end" });
    t += DT;
  }
  const e = ends(ev);
  check("tap opens a turn that waits for speech", e.length === 1 && near(e[0].t, 2.55, 0.1),
        e.length ? "closed at " + e[0].t.toFixed(2) : "never closed");
}
{
  const gate = createGate();
  const r = rng(3);
  let t = 0, closedAt = null;
  gate.forceStart();
  while (t < 5) {
    const res = gate.step(room(r), DT, false);
    if (res.ended) { closedAt = t; break; }
    t += DT;
  }
  check("tap with no speech gives up after 3s", closedAt !== null && near(closedAt, 3.0, 0.1),
        closedAt === null ? "never closed" : "closed at " + closedAt.toFixed(2));
}

console.log("13. helpers");
{
  check("percentile", percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.9) === 10
    && percentile([], 0.9) === 0);
}

console.log("\n" + passed + " passed, " + failed + " failed");
process.exit(failed ? 1 : 0);
