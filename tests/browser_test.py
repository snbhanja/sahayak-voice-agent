"""Browser end-to-end test in headless Chrome with a fake microphone.

Drives the real page the way a technician's phone would:
  A. mic path: a recorded Hinglish question plays into a fake microphone
     (AudioWorklet, binary frames, activity signals, spoken answer).
  B. echo: the mic hears only Sahayak's own voice from the speaker while she
     answers. It must not interrupt her. Then the Interrupt button is used.
  C. barge-in: the technician talks over Sahayak while her echo is present.
     She must stop at once and answer the new question.

Run (server must be up):  python3 tests/browser_test.py [http://127.0.0.1:8080]
"""
import base64
import hashlib
import json
import struct
import subprocess
import sys
import time
import urllib.request
import wave
from pathlib import Path

from playwright.sync_api import sync_playwright

URL = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080").rstrip("/")
ROOT = Path(__file__).resolve().parent.parent
TTS_DIR = Path("/tmp/sahayak_tts")
MIC_WAV = Path("/tmp/sahayak_mic.wav")

LINES = {
    "know": "Line 3 pe E-217 error aa gaya hai, kya karna hai?",
    "stock": "Belt T 280 ka stock kitna hai?",
}
TEXT_LONG = "Hydraulic system mein pressure low dikh raha hai, pehle kya check karun? Full steps batao."
TEXT_KNOW = "Line 3 pe E-217 error aa gaya hai, kya karna hai?"

results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}   [{detail}]", flush=True)


def tts_pcm(key):
    path = TTS_DIR / (hashlib.sha1(LINES[key].encode()).hexdigest()[:16] + ".pcm16")
    if not path.exists():
        subprocess.run([str(ROOT / ".venv/bin/python"), "-c",
                        "import asyncio,sys;sys.path.insert(0,'.');"
                        "from scripts.e2e_test import synth;from app import config;"
                        "asyncio.run(synth(config._make_client('us-central1'), %r))" % LINES[key]],
                       cwd=ROOT, check=True, capture_output=True)
    return path.read_bytes()


def resample(pcm, src, dst):
    s = struct.unpack("<%dh" % (len(pcm) // 2), pcm)
    n = int(len(s) * dst / src)
    ratio = src / dst
    out = [0] * n
    for i in range(n):
        pos = i * ratio
        i0 = int(pos)
        i1 = min(i0 + 1, len(s) - 1)
        out[i] = int(s[i0] + (s[i1] - s[i0]) * (pos - i0))
    return struct.pack("<%dh" % n, *out)


def noise(seconds, rate=48000, amp=18):
    import random
    random.seed(1)
    return struct.pack("<%dh" % int(seconds * rate), *[random.randint(-amp, amp) for _ in range(int(seconds * rate))])


def build_mic_wav(question_pcm16_16k):
    """Room noise, then the question every 10 s, for 5 minutes.

    Chrome starts playing this file when the fake device is created, not when
    the mic is switched on, so the test cannot know the file position. With the
    question repeated the next one is always a few seconds away. As soon as the
    gate has heard one full question the test feeds synthetic room noise."""
    q48 = resample(question_pcm16_16k, 16000, 48000)
    data = noise(1.0) + (q48 + noise(9.0)) * 30
    with wave.open(str(MIC_WAV), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(data)
    return (0.8, 0.8 + len(question_pcm16_16k) / 32000)


def api_events(n=300):
    with urllib.request.urlopen(f"{URL}/api/state?events={n}", timeout=10) as r:
        return json.load(r)["events"]


def events_since(t0, types):
    """Server feed items of the given types, from this run only."""
    return [e for e in api_events() if e["ts"] >= t0 and e["type"] in types]


def wait_for(page, expr, timeout, what):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if page.evaluate(expr):
                return time.time() - t0
        except Exception:
            pass
        time.sleep(0.1)
    raise TimeoutError(f"timed out waiting for {what} ({timeout}s)")


# Synthetic microphone driven by the test. Replaces the real (fake) mic frames
# so the loudness can be scripted:
#   "off"   no frames at all
#   "room"  room noise only
#   "echo"  room noise plus Sahayak's voice leaking from the phone speaker
#   "user"  echo plus a recorded question, then back to "echo"
DRIVER_JS = """
window.__muteRealMic = true;
window.__t = { mode: "off", echo: 0.0, data: null, idx: 0, echoFrames: 0 };
setInterval(() => {
  const t = window.__t;
  if (t.mode === "off") return;
  const now = performance.now() / 1000;
  let rms = 0.003 * (0.7 + 0.6 * Math.random());
  if (t.mode !== "room" && playAudible()) {
    // Sahayak's voice coming out of the phone speaker and back into the mic
    const ph = now % 0.25;
    const m = ph < 0.12 ? 1.5 : ph < 0.18 ? 0.5 : 0.14;
    rms += t.echo * m * (0.85 + 0.3 * Math.random());
    t.echoFrames++;
  }
  let pcm = new Int16Array(320).buffer;
  if (t.mode === "user" && t.data) {
    const left = t.data.byteLength / 2 - t.idx;
    if (left < 320) { t.mode = "echo"; t.data = null; }   // the question is finished
    else {
      const s = new Int16Array(t.data, t.idx * 2, 320);
      let sum = 0;
      const copy = new Int16Array(320);
      for (let k = 0; k < 320; k++) { copy[k] = s[k]; const v = s[k] / 32768; sum += v * v; }
      pcm = copy.buffer;
      rms = Math.max(rms, Math.sqrt(sum / 320));
      t.idx += 320;
    }
  }
  onFrame({ pcm: pcm, rms: rms });
}, 20);
"""


def model_bubbles(page):
    return page.evaluate("[...document.querySelectorAll('.bubble.model:not(.partial):not(.cut)')].map(b => b.querySelector('.txt').textContent)")


def user_bubbles(page):
    return page.evaluate("[...document.querySelectorAll('.bubble.user:not(.partial)')].map(b => b.querySelector('.txt').textContent + (b.classList.contains('echo') ? ' [echo]' : ''))")


def state(page):
    return page.evaluate("({ ui: uiState, mic: micOn, mode: micMode, seen: framesSeen, sent: framesSent, playing: play.on, played: play.totalS, barge: document.getElementById('hud-barge').textContent, lat: document.getElementById('hud-lat').textContent })")


def ask_by_text(page, text):
    page.fill("#text-input", text)
    page.keyboard.press("Enter")


def main():
    know = tts_pcm("know")
    stock = tts_pcm("stock")
    q_seconds = len(know) / 32000
    build_mic_wav(know)
    print(f"fake mic file: a {q_seconds:.1f}s question every 10s")

    with sync_playwright() as p:
        # use a browser that is already on this machine (no download)
        candidates = sorted(Path.home().glob(".cache/ms-playwright/chromium-*/chrome-linux64/chrome"),
                            reverse=True) + [Path("/usr/bin/google-chrome")]
        exe = next((c for c in candidates if c.exists()), None)
        browser = p.chromium.launch(headless=True, executable_path=str(exe) if exe else None, args=[
            "--use-fake-device-for-media-stream",
            "--use-fake-ui-for-media-stream",
            f"--use-file-for-fake-audio-capture={MIC_WAV}",
            "--autoplay-policy=no-user-gesture-required",
        ])
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        # ---------------- A. real mic path ----------------
        print("\nA. real mic path: AudioWorklet, binary frames, activity signals")
        t0 = time.time()
        page.goto(URL)
        wait_for(page, "sessionReady === true", 45, "session ready")
        check("session ready, mic off state shown", state(page)["ui"] in ("micoff", "ready"), state(page)["ui"])
        welcome = page.evaluate("({ hello: !!document.querySelector('.bubble.model.hello'), chips: document.querySelectorAll('#quick-asks button').length })")
        check("chat opens with her welcome line and three quick questions", welcome["hello"] and welcome["chips"] == 3, str(welcome))
        page.click("#btn-mic")
        wait_for(page, "micOn && framesSeen > 60", 15, "mic frames")
        check("mic uses the AudioWorklet", state(page)["mode"] == "worklet", state(page)["mode"])
        t_open = wait_for(page, "uiState === 'listening'", 25, "listening state")
        check("gate opens on the spoken question", True, f"{t_open:.1f}s after mic start")
        # let the whole recorded question flow from the real (fake) mic, then
        # replace it with synthetic room noise so the file cannot start a
        # second question in the middle of Sahayak's answer
        time.sleep(q_seconds + 0.3)
        page.evaluate(DRIVER_JS)
        page.evaluate("window.__t.mode = 'room';")
        t_think = wait_for(page, "uiState === 'thinking'", 20, "turn end")
        check("gate closes when the question ends", True, f"{t_think:.2f}s later")
        wait_for(page, "uiState === 'speaking'", 30, "Sahayak speaking")
        wait_for(page, "uiState === 'ready' && !play.on", 45, "answer finished")
        st = state(page)
        text = ((model_bubbles(page) or [""])[-1]).lower()
        users = user_bubbles(page)
        check("the question was heard", any("217" in u or "error" in u for u in users), str(users)[-90:])
        check("answer is about the error (SOP-217 / belt tension)",
              any(k in text for k in ("217", "belt", "tension", "टेंशन", "बेल्ट")), text[:110])
        check("answer audio was played", st["played"] > 3.0, f"{st['played']:.1f}s scheduled")
        check("latency shown in the HUD", st["lat"].endswith("ms"), st["lat"])
        bad = events_since(t0, ("barge_in", "echo_detected"))
        check("no false interrupt during turn A", st["barge"] == "0" and not bad, f"barge={st['barge']} {len(bad)} events")

        # ---------------- B. echo only ----------------
        print("\nB. speaker echo while Sahayak answers: must not interrupt her")
        t0 = time.time()
        page.evaluate("window.__t.mode = 'echo'; window.__t.echo = 0.04;")
        ask_by_text(page, TEXT_LONG)
        wait_for(page, "uiState === 'speaking'", 30, "speaking")
        time.sleep(5.0)
        st = state(page)
        echo_frames = page.evaluate("window.__t.echoFrames")
        check("she keeps talking through 5s of echo", st["playing"] and st["ui"] == "speaking", st["ui"])
        check("echo was present at the gate", echo_frames > 150, f"{echo_frames} echo frames")
        check("no interrupt caused by echo", st["barge"] == "0" and not events_since(t0, ("barge_in",)), st["barge"])
        check("no echo bubble shown as user speech", not any("[echo]" in u for u in user_bubbles(page)))
        page.click("#btn-stop")
        st = state(page)
        check("Interrupt button silences her at once", not st["playing"], f"playing={st['playing']}")
        hint = page.evaluate("document.getElementById('state-hint').textContent")
        check("after the tap she waits for the technician", st["ui"] == "ready" and "stopped" in hint.lower(), hint)
        wait_for(page, "turnDone === true && !play.on && uiState === 'ready'", 45, "calm after tap")
        time.sleep(2.0)
        st = state(page)
        later = [b for b in model_bubbles(page)]
        check("she does not repeat the answer after a silent tap", not st["playing"], f"playing={st['playing']}")
        check("no interrupt is counted for a button tap", st["barge"] == "0", st["barge"])

        # ---------------- C. barge-in over echo ----------------
        print("\nC. the technician talks over Sahayak while echo is present")
        t0 = time.time()
        barge_before = int(state(page)["barge"])
        page.evaluate("window.__t.mode = 'echo'; window.__t.echo = 0.03;")
        ask_by_text(page, TEXT_LONG)
        wait_for(page, "uiState === 'speaking'", 30, "speaking")
        wait_for(page, "playCtx.currentTime - play.startAt > 2.5", 20, "2.5s into her answer")
        page.evaluate(
            "b64 => { const bin = atob(b64); const u = new Uint8Array(bin.length);"
            " for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);"
            " window.__t.data = u.buffer; window.__t.idx = 0; window.__t.mode = 'user'; }",
            base64.b64encode(stock).decode())
        t_click = time.time()
        t_barge = wait_for(
            page,
            f"Number(document.getElementById('hud-barge').textContent) > {barge_before}",
            6, "interrupt")
        st = state(page)
        check("interrupt arrives fast", t_barge < 2.0, f"{t_barge:.2f}s after the technician starts")
        check("her audio stops on interrupt", not st["playing"] and st["ui"] == "listening",
              f"playing={st['playing']} ui={st['ui']}")
        wait_for(page, "uiState === 'ready' && !play.on", 50, "new answer")
        st = state(page)
        text = ((model_bubbles(page) or [""])[-1]).lower()
        users = user_bubbles(page)
        said = [e["payload"]["text"].lower() for e in events_since(t0, ("user_said",))]
        check("exactly one interrupt for the barge-in", int(st["barge"]) == barge_before + 1, st["barge"])
        check("the new question was heard", any("stock" in x or "belt" in x for x in said), str(said)[-110:])
        check("she answers the new question (stock)",
              any(k in text for k in ("3", "three", "stock", "store", "उपलब्ध", "स्टोक")), text[:110])
        check("no page errors", not errors, str(errors)[:200])

        # ---------------- D. chat screen ----------------
        print("\nD. chat screen: your side, her side, cards under her line, confirm button")
        page.evaluate("window.__t.mode = 'off';")
        layout = page.evaluate("""(() => {
          const box = (el) => el.getBoundingClientRect();
          const feedBox = box(document.getElementById('feed'));
          const users = [...document.querySelectorAll('.msg.user .bubble:not(.partial)')];
          const models = [...document.querySelectorAll('.msg.model .bubble:not(.partial):not(.cut)')];
          const lu = users[users.length - 1], lm = models[models.length - 1];
          return {
            userGap: Math.round(feedBox.right - box(lu).right),
            modelGap: Math.round(box(lm).left - feedBox.left),
            userWide: box(lu).width > feedBox.width * 0.9,
            modelWide: box(lm).width > feedBox.width * 0.9,
            times: !!lu.querySelector('.time') && !!lm.querySelector('.time'),
            picture: !!lm.closest('.msg').querySelector('.avatar:not(.ghost)'),
            overflow: document.documentElement.scrollWidth > window.innerWidth,
            head: document.getElementById('head-sub').textContent,
          };
        })()""")
        check("your lines sit on the right", 0 <= layout["userGap"] <= 20 and not layout["userWide"],
              f"gap {layout['userGap']}px")
        check("her lines sit on the left, after her picture",
              layout["modelGap"] >= 40 and not layout["modelWide"], f"gap {layout['modelGap']}px")
        check("every line shows the time and she has her picture", layout["times"] and layout["picture"])
        check("no sideways scrolling on a phone screen", not layout["overflow"])
        check("the header names the model and the region", "gemini" in layout["head"], layout["head"])

        t0 = time.time()
        ask_by_text(page, TEXT_KNOW)
        wait_for(page, "turnDone && !play.on", 60, "answer finished")
        sources = page.evaluate("""(() => {
          const card = document.querySelector('.msg.model .attach.citations');
          if (!card) return { under: false, after: false, text: "" };
          const kids = [...card.parentElement.children];
          const bubble = kids.filter((k) => k.classList.contains('bubble'))[0];
          return { under: !!bubble && kids.indexOf(card) > kids.indexOf(bubble), after: true,
                   text: card.textContent };
        })()""")
        check("the sources sit under her answer", sources["under"], sources["text"][:80])
        check("source codes are shown once", "SOP-217 SOP-217" not in sources["text"], sources["text"][:80])

        ask_by_text(page, "Iske liye work order bana do.")
        wait_for(page, "document.querySelector('.action-card.confirm') !== null", 60, "confirm card")
        where = page.evaluate("""(() => {
          const card = document.querySelector('.action-card.confirm');
          const kids = [...card.parentElement.children];
          const bubble = kids.filter((k) => k.classList.contains('bubble'))[0];
          return { under: !!bubble && kids.indexOf(card) > kids.indexOf(bubble),
                   herSide: card.closest('.msg').classList.contains('model'),
                   buttons: card.querySelectorAll('button').length };
        })()""")
        check("the confirm card sits under her line, on her side",
              where["under"] and where["herSide"], str(where))
        check("the card offers Yes and No buttons", where["buttons"] == 2, where["buttons"])
        wait_for(page, "turnDone && !play.on", 60, "read-back finished")
        page.click(".action-card.confirm .btn.yes")
        wait_for(page, "document.querySelector('.action-card.done:not(.confirm)') !== null", 60, "work order card")
        wait_for(page, "turnDone && !play.on", 60, "confirmation finished")
        after = page.evaluate("""(() => {
          const done = document.querySelector('.action-card.done:not(.confirm)');
          const said = [...document.querySelectorAll('.bubble.user:not(.partial) .txt')].map((e) => e.textContent).pop();
          return { text: done ? done.textContent : "", said: said,
                   buttonsGone: !document.querySelector('.action-card.confirm.done .a-btns') ||
                                getComputedStyle(document.querySelector('.action-card.confirm.done .a-btns')).display === 'none' };
        })()""")
        check("tapping Yes sends your yes as a line on your side", after["said"] == "Haan, confirm karo", after["said"])
        check("the work order is created and marked done after your yes",
              "WO-" in after["text"] and after["buttonsGone"], after["text"][:90])

        # ---------------- E. reset ----------------
        print("\nE. reset: clean demo data again from the buttons")
        page.on("dialog", lambda d: d.accept())
        page.click("#btn-reset")
        wait_for(page, "document.querySelectorAll('#feed .msg').length === 1 && !!document.querySelector('.bubble.model.hello')",
                 15, "chat restarted")
        hud = page.evaluate("({ barge: document.getElementById('hud-barge').textContent, lat: document.getElementById('hud-lat').textContent })")
        check("the reset button on the voice screen starts the chat again",
              hud["barge"] == "0" and hud["lat"] == "...", str(hud))
        clean = json.loads(urllib.request.urlopen(URL + "/api/state?events=50", timeout=10).read())
        # the reset itself and the knowledge base reload may be in the feed, nothing else
        types = [e["type"] for e in clean["events"]]
        check("work orders, faults, escalations and events are cleared",
              not clean["cmms"]["work_orders"] and not clean["cmms"]["faults"]
              and not clean["cmms"]["escalations"] and "reset" in types
              and all(t in ("reset", "rag_mode", "corpus_loaded") for t in types),
              f"{len(types)} events {types}, {clean['stats']['barge_ins']} interrupts")
        check("stock is back at its starting values",
              [i["qty"] for i in clean["cmms"]["inventory"]] == [3, 2, 8, 0, 6, 1],
              str([i["qty"] for i in clean["cmms"]["inventory"]]))
        check("no page errors after the reset", not errors, str(errors)[:200])

        dash = browser.new_page(viewport={"width": 1440, "height": 1000})
        dash.on("dialog", lambda d: d.accept())
        dash.goto(URL + "/dashboard")
        wait_for(dash, "document.getElementById('c-open').textContent === '0'", 15, "dashboard is clean")
        check("the dashboard has a reset button and shows the clean state",
              dash.evaluate("!!document.getElementById('btn-reset') && document.getElementById('c-faults').textContent === '0'"))
        dash.click("#btn-reset")
        wait_for(dash, "document.getElementById('feed-events').textContent.includes('demo data cleared')",
                 15, "reset line on the dashboard")
        check("the dashboard reset button reports the cleared data", True)
        dash.close()

        # ---------------- F. stuck turn watchdog ----------------
        print("\nF. a small hum near the mic must not keep the turn open forever")
        wait_for(page, "micOn === true && sessionReady === true", 20, "mic and session back")
        page.evaluate("stopAll(); turnDone = true; window.__muteRealMic = true; gate.reset();")
        time.sleep(0.3)   # a quiet room, like the technician's phone before a question
        page.evaluate("""(() => {
          let n = 0;
          window.__stuck = setInterval(() => {
            // 0.3 s of speech opens the turn, then a hum at 0.008: above the
            // hold gate (0.006) but clearly not speech. The old gate stayed
            // open forever on exactly this; the watchdog must close it.
            const rms = n++ < 15 ? 0.05 : 0.008;
            onFrame({ pcm: new Int16Array(320).buffer, rms: rms });
          }, 20);
        })()""")
        wait_for(page, "uiState === 'listening'", 10, "the turn opened")
        t0 = time.time()
        wait_for(page, "uiState === 'thinking'", 12, "the watchdog closed the turn")
        took = time.time() - t0
        page.evaluate("clearInterval(window.__stuck); window.__muteRealMic = false;")
        check("a small hum cannot keep the turn open", took < 5, f"closed {took:.1f}s after the hum began")
        wait_for(page, "turnDone === true || uiState === 'ready'", 45, "session calm again")
        check("no page errors after the watchdog", not errors, str(errors)[:200])
        browser.close()

    print("\n=== summary ===")
    for name, ok in results:
        if not ok:
            print("  FAIL", name)
    print(f"{sum(ok for _, ok in results)}/{len(results)} passed")
    sys.exit(0 if all(ok for _, ok in results) else 1)


if __name__ == "__main__":
    main()
