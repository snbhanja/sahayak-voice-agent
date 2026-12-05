"""Rehearse the demo video storyline against the real model, in one session.

Plays the demo/*.wav lines in the order of DEMO_SCRIPT.md, prints what the
technician said, which tools ran, what Sahayak answered and how fast, and
checks each step. Use it before recording.

Run:  .venv/bin/python scripts/demo_rehearsal.py
"""
import asyncio
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, ".")

from scripts.e2e_test import Driver, calls  # noqa: E402

DEMO = Path(__file__).resolve().parent.parent / "demo"

# (audio file, what must happen)
STEPS = [
    ("hinglish-e217", "knowledge", "search_knowledge"),
    ("hinglish-motor", "zero stock", "check_inventory"),
    ("tamil-stock", "Tamil stock", "check_inventory"),
    ("hinglish-wo", "work order read-back", "propose_action"),
    ("hinglish-yes", "work order created", "create_work_order"),
    ("hinglish-log", "fault read-back", "propose_action"),
    ("hinglish-yes", "fault logged", "log_fault"),
]


def load(name):
    with wave.open(str(DEMO / f"{name}.wav"), "rb") as w:
        return w.readframes(w.getnframes())


def script_is(text, kind):
    tamil = sum("\u0B80" <= ch <= "\u0BFF" for ch in text)
    if kind == "tamil":
        return tamil >= 5
    return True


async def main():
    from app import cmms, rag
    from app.live import LiveAgent

    cmms.init_db()
    rag.reload()
    await rag.warmup()
    agent = LiveAgent("rehearsal")
    await agent.connect()
    drv = Driver(agent)
    pr = asyncio.create_task(drv.printer())
    rx = asyncio.create_task(agent.run())
    print(f"model {agent.model_used}\n")
    ok_all = True
    total_s = 0
    for i, (name, what, tool) in enumerate(STEPS, 1):
        pcm = load(name)
        total_s += len(pcm) / 32000
        t0 = time.time()
        evs = await drv.say(pcm)
        took = time.time() - t0
        total_s += took
        said = [e["payload"]["text"] for e in evs if e["type"] == "user_transcript"]
        answer = next((e["payload"]["text"] for e in reversed(evs) if e["type"] == "model_transcript"), "")
        held = [e for e in evs if e["type"] == "action" and e["payload"].get("held")]
        ran = calls(evs)
        ok = tool in ran and bool(answer) and not held
        if name == "tamil-stock":
            ok = ok and script_is(answer, "tamil")
        ok_all = ok_all and ok
        print(f"step {i} [{what}] {'PASS' if ok else 'FAIL'}  ({took:.0f}s)\n"
              f"   you said : {said[0] if said else ''}\n"
              f"   tools    : {ran}" + ("  (held by guard)" if held else "") + "\n"
              f"   Sahayak  : {answer[:230]}\n"
              f"   first audio {drv.first_audio_ms} ms after you stopped\n", flush=True)
    state = cmms.get_state()
    print("CMMS now: faults", len(state["faults"]), "| work orders", len(state["work_orders"]),
          "| MTTR", state["mttr"])
    print(f"spoken lines {total_s:.0f}s; VERDICT:", "DEMO FLOW WORKS" if ok_all else "FIX THE FAILED STEPS")
    pr.cancel()
    rx.cancel()
    await agent.close()


if __name__ == "__main__":
    asyncio.run(main())
