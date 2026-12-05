#!/usr/bin/env python3
"""Headless end-to-end test: no browser, no microphone.

Speaks test sentences (Gemini TTS, cached in /tmp) into a LiveAgent exactly
like the browser gate would: activity start, streamed 16 kHz PCM, activity
end. Prints one line per event and checks what the agent did.

Scenarios: knowledge question, stock check, fault log with human approval,
a write without approval (must be held), barge-in.

Run:  .venv313/bin/python scripts/e2e_test.py [scenario ...]
      scenarios: know, stock, write, direct, barge   (default: all)
"""
import asyncio
import hashlib
import io
import json
import struct
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, ".")

TTS_MODELS = ["gemini-3.8-flash-tts", "gemini-2.5-flash-preview-tts"]
TTS_DIR = Path("/tmp/sahayak_tts")
FRAME = 640  # bytes = 320 samples = 20 ms at 16 kHz


def convert_rate(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    if src_rate == dst_rate:
        return pcm
    samples = struct.unpack("<%dh" % (len(pcm) // 2), pcm)
    ratio = src_rate / dst_rate
    n_out = int(len(samples) / ratio)
    out = [samples[min(len(samples) - 1, int(i * ratio))] for i in range(n_out)]
    return struct.pack("<%dh" % n_out, *out)


async def synth(client, text: str) -> bytes:
    """Spoken test sentence as 16 kHz PCM16 mono, cached on disk."""
    from google.genai import types

    TTS_DIR.mkdir(parents=True, exist_ok=True)
    path = TTS_DIR / (hashlib.sha1(text.encode()).hexdigest()[:16] + ".pcm16")
    if path.exists() and path.stat().st_size > 8000:
        return path.read_bytes()
    last = None
    for model in TTS_MODELS:
        try:
            resp = await client.aio.models.generate_content(
                model=model,
                contents=["Say exactly this sentence in a natural spoken style: " + text],
                config=types.GenerateContentConfig(
                    response_modalities=["AUDIO"],
                    speech_config=types.SpeechConfig(
                        voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(
                            voice_name="Kore"))),
                ),
            )
            part = resp.candidates[0].content.parts[0]
            data = part.inline_data.data
            mime = part.inline_data.mime_type or ""
            if mime.endswith("wav") or data[:4] == b"RIFF":
                raw = wave.open(io.BytesIO(data))
                pcm = convert_rate(raw.readframes(raw.getnframes()), raw.getframerate(), 16000)
            else:
                rate = 24000
                if "rate=" in mime:
                    rate = int(mime.split("rate=")[1].split(";")[0])
                pcm = convert_rate(data, rate, 16000)
            path.write_bytes(pcm)
            print(f"    (tts {model}: {len(pcm) / 32000:.1f}s)")
            return pcm
        except Exception as e:
            last = e
    raise RuntimeError(f"TTS failed: {last}")


class Driver:
    """Plays the role of the browser gate against a LiveAgent."""

    def __init__(self, agent):
        self.agent = agent
        self.events = []   # event types, in order
        self.log = []      # full event dicts
        self.turn_done = asyncio.Event()
        self.first_audio_ms = None
        self.audio_bytes = 0
        self.t0 = time.time()

    async def printer(self):
        while True:
            item = await self.agent.out_q.get()
            t = time.time() - self.t0
            if isinstance(item, tuple):
                self.audio_bytes += len(item[1])
                if not self.events or self.events[-1] != "pcm":
                    self.events.append("pcm")
                    print(f"[{t:6.2f}s] pcm (first chunk, {len(item[1])} bytes)")
                continue
            ev = item
            p = ev.get("payload", {})
            self.events.append(ev["type"])
            self.log.append(ev)
            if ev["type"] in ("model_transcript_partial", "user_transcript_partial"):
                continue
            line = f"[{t:6.2f}s] {ev['type']}"
            if ev["type"] == "latency":
                self.first_audio_ms = p["first_audio_ms"]
            if p:
                line += " " + json.dumps(p, ensure_ascii=False)[:230]
            print(line, flush=True)
            if ev["type"] == "turn_complete":
                print(f"          (model audio this turn: {self.audio_bytes / 48000:.1f}s)")
                self.audio_bytes = 0
                self.turn_done.set()

    async def say(self, pcm: bytes, speed=1.0):
        """Send one spoken turn the way the browser gate does."""
        self.events.clear()
        self.log.clear()
        self.turn_done.clear()
        self.first_audio_ms = None
        await self.agent.send_activity("start")
        for i in range(0, len(pcm), FRAME):
            await self.agent.send_audio(pcm[i:i + FRAME])
            await asyncio.sleep(0.02 / speed)
        await self.agent.send_activity("end")
        try:
            await asyncio.wait_for(self.turn_done.wait(), timeout=40)
        except asyncio.TimeoutError:
            print("    TIMEOUT waiting for turn_complete")
        await asyncio.sleep(0.6)   # tail events (usage, final transcript)
        return list(self.log)

    async def interrupt(self):
        self.agent.out_q.put_nowait({"type": "note", "payload": {"text": "--- barge-in now ---"}})
        await self.agent.send_activity("start")
        # 300 ms of speech-like audio is enough for the server to register it
        await self.agent.send_audio(b"\x00\x01" * 4800)
        await asyncio.sleep(1.2)


def transcript(evs):
    for ev in reversed(evs):
        if ev["type"] == "model_transcript":
            return ev["payload"]["text"]
    return ""


def user_said(evs):
    return [ev["payload"]["text"] for ev in evs if ev["type"] == "user_transcript"]


def calls(evs):
    return [ev["payload"]["name"] for ev in evs if ev["type"] == "tool_call"]


async def main():
    from app import cmms, config, rag
    from app.live import LiveAgent

    wanted = sys.argv[1:] or ["know", "stock", "write", "direct", "barge"]
    cmms.init_db()
    rag.reload()
    await rag.warmup()
    print(f"corpus: {len(rag.corpus_list())} docs, embeddings ready")

    tts = config._make_client("us-central1")
    lines = {
        "know": "Line 3 pe E-217 error aa gaya hai, kya karna hai?",
        "stock": "Belt T 280 ka stock kitna hai?",
        "log": "Line 3 par E-217 ka fault log karo.",
        "yes": "Haan, confirm karo.",
        "resolve": "Work order WO 4821 resolve kar do.",
        "sure": "Haan, pakka karo.",
        "long": "Motor band ho gaya hai, pura check karke batao kya problem hai?",
        "stop": "Ruko, yeh mat karo.",
    }
    print("synthesizing test lines...")
    audio = {}
    for k, text in lines.items():
        audio[k] = await synth(tts, text)

    results = []

    def check(name, ok, detail):
        results.append((name, ok))
        print(f"  => {'PASS' if ok else 'FAIL'}  {name}: {detail}")

    if any(w in wanted for w in ("know", "stock", "barge")):
        agent = LiveAgent("e2e-read")
        await agent.connect()
        print(f"\n== session on {agent.model_used} ==")
        drv = Driver(agent)
        pr = asyncio.create_task(drv.printer())
        rx = asyncio.create_task(agent.run())
        if "know" in wanted:
            print("\n-- know: Hinglish question about an error code --")
            evs = await drv.say(audio["know"])
            text = transcript(evs)
            check("knowledge", "search_knowledge" in calls(evs) and "217" in text,
                  f"tools={calls(evs)} latency={drv.first_audio_ms} ms | {text[:150]}")
        if "stock" in wanted:
            print("\n-- stock: spare part availability --")
            evs = await drv.say(audio["stock"])
            text = transcript(evs)
            check("stock", "check_inventory" in calls(evs),
                  f"tools={calls(evs)} latency={drv.first_audio_ms} ms | {text[:150]}")
        if "barge" in wanted:
            print("\n-- barge: interrupt a long answer --")
            drv.events.clear()
            drv.turn_done.clear()
            await agent.send_activity("start")
            for i in range(0, len(audio["long"])[:-1], FRAME):
                await agent.send_audio(audio["long"][i:i + FRAME])
                await asyncio.sleep(0.02)
            await agent.send_activity("end")
            # wait for Sahayak to start talking, then cut in
            for _ in range(100):
                await asyncio.sleep(0.1)
                if "pcm" in drv.events:
                    break
            await asyncio.sleep(1.5)
            n_audio_before = drv.audio_bytes
            await drv.interrupt()
            await asyncio.sleep(2.5)
            interrupted = "interrupted" in drv.events
            stopped = drv.audio_bytes - n_audio_before < 20000   # < ~0.4 s more audio
            check("barge", interrupted and stopped,
                  f"interrupted event={interrupted}, audio kept flowing={not stopped}")
        pr.cancel()
        rx.cancel()
        await agent.close()

    if "write" in wanted or "direct" in wanted:
        agent = LiveAgent("e2e-write")
        await agent.connect()
        drv = Driver(agent)
        pr = asyncio.create_task(drv.printer())
        rx = asyncio.create_task(agent.run())
        if "write" in wanted:
            print("\n-- write: fault log with read-back and approval --")
            before = len(cmms.get_state()["faults"])
            evs = await drv.say(audio["log"])
            c1 = calls(evs)
            proposed = "propose_action" in c1
            not_yet = "log_fault" not in c1 or any(
                ev["payload"].get("held") for ev in evs if ev["type"] == "action")
            print("     Sahayak:", transcript(evs)[:160])
            evs2 = await drv.say(audio["yes"])
            c2 = calls(evs2)
            after = len(cmms.get_state()["faults"])
            print("     Sahayak:", transcript(evs2)[:160])
            check("write", proposed and not_yet and "log_fault" in c2 and after == before + 1,
                  f"turn1 tools={c1} | turn2 tools={c2} | faults {before} -> {after}")
        if "direct" in wanted:
            print("\n-- direct: a write command with no read-back must be held --")
            before = len([w for w in cmms.get_state()["work_orders"] if w["status"] == "resolved"])
            evs = await drv.say(audio["resolve"])
            c1 = calls(evs)
            held = any(ev["payload"].get("held") for ev in evs if ev["type"] == "action")
            after = len([w for w in cmms.get_state()["work_orders"] if w["status"] == "resolved"])
            print("     Sahayak:", transcript(evs)[:160])
            asked_first = "propose_action" in c1 and "resolve_work_order" not in c1
            check("guard", after == before and (held or asked_first),
                  f"tools={c1} server held it={held} resolved {before} -> {after}")
            if not any(w["id"] == "WO-4821" for w in cmms.get_state()["work_orders"]):
                cmms.create_work_order("Line 3", "BELT-T280", "test job for e2e", "normal")
            evs2 = await drv.say(audio["sure"])
            c2 = calls(evs2)
            after2 = len([w for w in cmms.get_state()["work_orders"] if w["status"] == "resolved"])
            print("     Sahayak:", transcript(evs2)[:160])
            check("approve", "resolve_work_order" in c2 and after2 == after + 1,
                  f"tools={c2} resolved {after} -> {after2}")
        pr.cancel()
        rx.cancel()
        await agent.close()

    print("\n=== summary ===")
    for name, ok in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    print("VERDICT:", "ALL PASS" if all(ok for _, ok in results) else "SOME CHECKS FAILED")


if __name__ == "__main__":
    asyncio.run(main())
