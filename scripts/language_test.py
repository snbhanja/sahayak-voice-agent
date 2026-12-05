"""Play the demo audio lines into Sahayak and check language matching.

For each line: what the technician said (transcript), which tools ran, what
Sahayak answered, and how fast her first sound came after the line ended.

Run:  .venv/bin/python scripts/language_test.py [tamil-e217 hindi-e217 ...]
"""
import asyncio
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, ".")

from scripts.e2e_test import Driver, calls  # noqa: E402

DEMO = Path(__file__).resolve().parent.parent / "demo"


def load(name):
    with wave.open(str(DEMO / f"{name}.wav"), "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        return w.readframes(w.getnframes())


def script_of(text):
    tamil = sum("\u0B80" <= ch <= "\u0BFF" for ch in text)
    deva = sum("\u0900" <= ch <= "\u097F" for ch in text)
    latin = sum("a" <= ch.lower() <= "z" for ch in text)
    if tamil >= 5 and tamil > deva:
        return "Tamil script"
    if deva >= 5 and deva > latin / 4:
        return "Hindi script"
    return "Latin script"


async def main():
    from app import cmms, config, rag
    from app.live import LiveAgent

    names = sys.argv[1:] or ["tamil-e217", "hindi-e217", "english-e217"]
    cmms.init_db()
    rag.reload()
    await rag.warmup()
    agent = LiveAgent("lang")
    await agent.connect()
    drv = Driver(agent)
    pr = asyncio.create_task(drv.printer())
    rx = asyncio.create_task(agent.run())
    print(f"model {agent.model_used} @ {config.VERTEX_LOCATION}")
    print("   (pcm lines are collapsed; read the transcripts)\n")
    for name in names:
        pcm = load(name)
        print(f"\n== {name} ({len(pcm) / 32000:.1f}s) ==")
        t0 = time.time()
        evs = await drv.say(pcm)
        said = [e["payload"]["text"] for e in evs if e["type"] == "user_transcript"]
        answer = ""
        for ev in reversed(evs):
            if ev["type"] == "model_transcript":
                answer = ev["payload"]["text"]
                break
        print(f"  heard   : {said}")
        print(f"  heard in: {script_of(said[0]) if said else '?'}")
        print(f"  tools   : {calls(evs)}")
        print(f"  answered: {answer}")
        print(f"  answered in: {script_of(answer)}")
        print(f"  first audio after the line ended: {drv.first_audio_ms} ms")
        await asyncio.sleep(1.0)
    pr.cancel()
    rx.cancel()
    await agent.close()


if __name__ == "__main__":
    asyncio.run(main())
