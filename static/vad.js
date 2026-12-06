/* Speech gate for Sahayak.
 * Pure logic, no DOM: runs in the browser (window.SahayakVad) and in Node tests.
 *
 * Sahayak uses it as the turn controller. It decides when the user starts and
 * stops speaking, both for a new question and for an interrupt (barge-in).
 * The hard part is echo: on a phone the mic also hears Sahayak's own voice
 * from the speaker. So while Sahayak is talking the gate measures that echo
 * and only lets clearly louder speech through.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.SahayakVad = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var DEFAULTS = {
    ambientInit: 0.003,   // starting guess for room noise (RMS)
    startFloor: 0.012,    // lowest level that can open a turn
    startMult: 2.6,       // ... or this times the measured room noise
    holdFloor: 0.006,     // once talking, stay talking above this
    holdMult: 1.9,
    bargeFloor: 0.030,    // lowest level that can interrupt Sahayak
    bargeEchoMult: 1.6,   // ... or this times the measured echo
    bargeUserMult: 0.45,  // ... or this times the user's own normal speech
    bargeCeiling: 0.16,   // never demand more than this to interrupt
    startConfirmS: 0.12,  // talk this long before a turn opens (a click is shorter)
    bargeConfirmS: 0.30,  // talk this long before an interrupt opens (ignores "hmm", "ok")
    confirmWindowS: 0.6,  // confirmation time is measured inside this window
    endHoldS: 0.55,       // silence this long closes the turn (Google advises 500 ms or more)
    rearmS: 0.30,         // stricter gate right after a turn closes
    echoWarmupS: 0.6,     // learn the echo level before interrupts are allowed
    forceWaitS: 3         // after a tap, wait this long for the user to speak
  };

  function percentile(values, p) {
    if (!values.length) return 0;
    var sorted = values.slice().sort(function (a, b) { return a - b; });
    var idx = Math.min(sorted.length - 1, Math.floor(p * sorted.length));
    return sorted[idx];
  }

  function createGate(options) {
    var P = {};
    Object.keys(DEFAULTS).forEach(function (k) { P[k] = DEFAULTS[k]; });
    if (options) {
      Object.keys(options).forEach(function (k) { if (k in P) P[k] = options[k]; });
    }

    var state = "idle";       // "idle" | "speaking"
    var ambient = P.ambientInit;
    var userLevel = 0;        // learned level of the user's own speech
    var echoBuf = [];         // levels heard while Sahayak was talking
    var echoWarm = 0;
    var echoWasActive = false;
    var win = [];             // recent frames, for the start confirmation
    var winSpan = 0;
    var winHi = 0;
    var below = 0;            // seconds spent below the hold gate
    var rearm = 0;
    var turnLevels = [];
    var mustHear = false;     // set by forceStart: do not close before real speech
    var forcedFor = 0;

    function resetWindow() {
      win = [];
      winSpan = 0;
      winHi = 0;
    }

    function bargeGate() {
      var g = P.bargeFloor;
      if (echoBuf.length >= 8) g = Math.max(g, percentile(echoBuf, 0.9) * P.bargeEchoMult);
      if (userLevel > 0) g = Math.max(g, userLevel * P.bargeUserMult);
      return Math.min(g, P.bargeCeiling);
    }

    /* Called once per mic frame.
     * rms: frame loudness, dt: frame seconds, agentSpeaking: is Sahayak's
     * voice playing (or about to play) right now.
     * Returns { started, ended, open }. While open, send every frame. */
    function step(rms, dt, agentSpeaking) {
      var ev = { started: false, ended: false, open: state === "speaking" };
      var active = !!agentSpeaking;

      if (active && !echoWasActive) {
        // Sahayak starts a new answer: learn its echo from scratch
        echoBuf = [];
        echoWarm = 0;
        resetWindow();
      } else if (!active && echoWasActive) {
        // answer finished: its echo needs a moment to die out
        rearm = Math.max(rearm, P.rearmS);
        resetWindow();
      }
      echoWasActive = active;
      if (rearm > 0) rearm -= dt;

      var startGate = Math.max(P.startFloor, ambient * P.startMult);
      var holdGate = Math.max(P.holdFloor, ambient * P.holdMult);

      if (state === "idle") {
        // learn the room noise from frames that are not speech
        if (rms < startGate * 1.5) ambient = ambient * 0.96 + rms * 0.04;
        else if (rms < 0.03) ambient = ambient * 0.995 + rms * 0.005;

        var g;
        var warming = false;
        if (active) {
          var wasWarming = echoWarm > 0 && echoWarm < P.echoWarmupS;
          echoWarm += dt;
          warming = echoWarm < P.echoWarmupS;
          g = bargeGate();
          // loud frames during warm-up teach the echo level; after warm-up
          // only non-interrupt frames do, so real speech cannot raise its
          // own bar mid-sentence
          if (warming) {
            echoBuf.push(rms);
            if (echoBuf.length > 120) echoBuf.shift();
          } else {
            if (wasWarming) resetWindow();   // learning done: confirm against the learned gate
            if (rms <= g) {
              echoBuf.push(rms);
              if (echoBuf.length > 120) echoBuf.shift();
            }
          }
        } else {
          g = rearm > 0 ? startGate * 2 : startGate;
        }

        var hi = rms > g;
        win.push({ dt: dt, hi: hi });
        winSpan += dt;
        if (hi) winHi += dt;
        while (win.length && winSpan - win[0].dt >= P.confirmWindowS) {
          var f = win.shift();
          winSpan -= f.dt;
          if (f.hi) winHi -= f.dt;
        }
        var need = active ? P.bargeConfirmS : P.startConfirmS;
        if (!warming && winHi >= need) {
          state = "speaking";
          below = 0;
          turnLevels = [];
          mustHear = false;
          forcedFor = 0;
          ev.started = true;
          ev.open = true;
        }
      } else {
        if (mustHear) {
          forcedFor += dt;
          if (rms > startGate * 0.8) mustHear = false;
        }
        if (rms > holdGate) {
          below = 0;
          if (!active && rms < 0.6) turnLevels.push(rms);
          if (turnLevels.length > 400) turnLevels.shift();
        } else {
          below += dt;
        }
        if (below >= P.endHoldS && (!mustHear || forcedFor >= P.forceWaitS)) {
          state = "idle";
          mustHear = false;
          rearm = P.rearmS;
          resetWindow();
          var p70 = percentile(turnLevels, 0.7);
          if (p70 > 0) userLevel = userLevel > 0 ? 0.5 * (userLevel + p70) : p70;
          ev.ended = true;
          ev.open = false;
        }
      }
      return ev;
    }

    /* Open a turn by hand (the Interrupt button). The turn stays open
     * until the user has spoken and paused, or forceWaitS passes. */
    function forceStart() {
      if (state === "speaking") return false;
      state = "speaking";
      below = 0;
      turnLevels = [];
      mustHear = true;
      forcedFor = 0;
      return true;
    }

    /* Close an open turn from outside (the app's stuck-turn watchdog).
     * Keeps what was learned about the room and the user's voice. */
    function forceEnd() {
      if (state !== "speaking") return false;
      state = "idle";
      mustHear = false;
      rearm = P.rearmS;
      resetWindow();
      var p70 = percentile(turnLevels, 0.7);
      if (p70 > 0) userLevel = userLevel > 0 ? 0.5 * (userLevel + p70) : p70;
      return true;
    }

    function isOpen() { return state === "speaking"; }

    function info() {
      return {
        state: state,
        ambient: ambient,
        userLevel: userLevel,
        echo: percentile(echoBuf, 0.9),
        bargeGate: bargeGate(),
        warm: echoWarm
      };
    }

    function reset() {
      state = "idle";
      ambient = P.ambientInit;
      userLevel = 0;
      echoBuf = [];
      echoWarm = 0;
      echoWasActive = false;
      below = 0;
      rearm = 0;
      turnLevels = [];
      mustHear = false;
      forcedFor = 0;
      resetWindow();
    }

    return { step: step, info: info, reset: reset, forceStart: forceStart,
      forceEnd: forceEnd, isOpen: isOpen, params: P };
  }

  return { createGate: createGate, DEFAULTS: DEFAULTS, percentile: percentile };
});
