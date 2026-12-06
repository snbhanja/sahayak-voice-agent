"""Take real screenshots of the running app for the deck.

Run (server must be up):  python3 tests/screenshots.py [http://127.0.0.1:8080] [outdir]
Writes: voice-answer.png, voice-confirm.png, voice-action.png, dashboard.png
The voice shots are framed on the chat rows of one exchange (saved at 2x).
"""
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

URL = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080").rstrip("/")
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "/tmp/sahayak_shots")
W, H = 620, 1040      # phone-like screen in CSS pixels, saved at 2x
# picture height in CSS pixels: keeps the shape the deck expects
SHOT_H = {"voice-answer.png": 303, "voice-confirm.png": 330, "voice-action.png": 391}


def wait_for(page, expr, timeout, what):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if page.evaluate(expr):
                return
        except Exception:
            pass
        time.sleep(0.1)
    raise TimeoutError(f"timed out waiting for {what} ({timeout}s)")


def ask(page, text):
    page.fill("#text-input", text)
    page.keyboard.press("Enter")
    wait_for(page, "uiState !== 'thinking' && !play.on || (turnDone && !play.on)", 60, "answer")


def shot_exchange(page, name, start_text):
    """Picture of the chat rows from your line that starts with start_text to the bottom."""
    box = page.evaluate("""(startText) => {
        const all = [...document.querySelectorAll('#feed > *')];
        const mine = [...document.querySelectorAll('#feed > .msg.user')]
          .filter((r) => r.querySelector('.txt').textContent.startsWith(startText)).pop();
        if (!mine) return null;
        const first = all.indexOf(mine);
        const bottoms = all.slice(first).map((r) => r.getBoundingClientRect().bottom);
        return { top: mine.getBoundingClientRect().top - 12, bottom: Math.max(...bottoms) + 12,
                 header: document.querySelector('header').getBoundingClientRect().bottom };
      }""", start_text)
    if not box:
        raise RuntimeError(f"no line starting with {start_text!r}")
    want = SHOT_H[name]
    height = max(want, box["bottom"] - box["top"])
    y = box["bottom"] - height
    if y < box["header"]:
        y = box["header"]
        height = box["bottom"] - y
    page.screenshot(path=str(OUT / name), clip={"x": 0, "y": y, "width": W, "height": height})
    print(f"{name}: {height:.0f} css px tall (deck shape {want})")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    candidates = sorted(Path.home().glob(".cache/ms-playwright/chromium-*/chrome-linux64/chrome"),
                        reverse=True) + [Path("/usr/bin/google-chrome")]
    exe = next((c for c in candidates if c.exists()), None)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=str(exe) if exe else None,
                                    args=["--autoplay-policy=no-user-gesture-required"])

        # voice page, phone-like proportions
        page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=2)
        page.goto(URL)
        wait_for(page, "sessionReady === true", 45, "session ready")
        ask(page, "Line 3 pe E-217 error aa gaya hai, kya karna hai?")
        wait_for(page, "turnDone && !play.on", 60, "answer finished")
        time.sleep(0.4)
        shot_exchange(page, "voice-answer.png", "Line 3 pe E-217")

        ask(page, "Iske liye work order bana do.")
        wait_for(page, "turnDone && !play.on", 60, "read-back finished")
        wait_for(page, "document.querySelector('.action-card.confirm') !== null", 30, "confirm card")
        time.sleep(0.4)
        shot_exchange(page, "voice-confirm.png", "Iske liye")

        ask(page, "Haan, confirm karo.")
        wait_for(page, "turnDone && !play.on", 60, "action finished")
        time.sleep(0.5)
        shot_exchange(page, "voice-action.png", "Iske liye")
        page.close()

        # dashboard, wide
        page = browser.new_page(viewport={"width": 1440, "height": 1000}, device_scale_factor=1.5)
        page.goto(URL + "/dashboard")
        time.sleep(2.5)
        page.screenshot(path=str(OUT / "dashboard.png"))
        page.close()
        browser.close()
    for f in sorted(OUT.glob("*.png")):
        print(f.name, f.stat().st_size // 1024, "KB")

if __name__ == "__main__":
    main()
