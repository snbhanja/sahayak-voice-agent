"""Take real screenshots of the running app for the deck.

Run (server must be up):  python3 tests/screenshots.py [http://127.0.0.1:8080] [outdir]
Writes: voice-answer.png, voice-action.png, voice-phone.png, dashboard.png
"""
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

URL = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080").rstrip("/")
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "/tmp/sahayak_shots")
ROOT = Path(__file__).resolve().parent.parent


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


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    candidates = sorted(Path.home().glob(".cache/ms-playwright/chromium-*/chrome-linux64/chrome"),
                        reverse=True) + [Path("/usr/bin/google-chrome")]
    exe = next((c for c in candidates if c.exists()), None)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=str(exe) if exe else None,
                                    args=["--autoplay-policy=no-user-gesture-required"])

        # voice page, phone-like proportions
        page = browser.new_page(viewport={"width": 620, "height": 1040}, device_scale_factor=2)
        page.goto(URL)
        wait_for(page, "sessionReady === true", 45, "session ready")
        ask(page, "Line 3 pe E-217 error aa gaya hai, kya karna hai?")
        wait_for(page, "turnDone && !play.on", 60, "answer finished")
        page.screenshot(path=str(OUT / "voice-answer.png"))

        ask(page, "Iske liye work order bana do.")
        wait_for(page, "turnDone && !play.on", 60, "read-back finished")
        ask(page, "Haan, confirm karo.")
        wait_for(page, "turnDone && !play.on", 60, "action finished")
        time.sleep(0.5)
        page.screenshot(path=str(OUT / "voice-action.png"))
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
