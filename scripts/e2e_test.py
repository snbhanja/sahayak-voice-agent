#!/usr/bin/env python3
"""Headless end-to-end test: no browser needed.

1. Synthesizes the Hinglish test question with Gemini TTS.
2. Streams it into a LiveAgent exactly like browser mic audio would.
3. Prints every event so we can see if the agent answers and calls tools.

Run:  .venv/bin/python scripts/e2e_test.py
"""
import asyncio
import io
import json
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, ".")

TTS_MODELS = ["gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts"]
QUERY_TEXT = (
    "Line 3 pe E-217 error aa gaya hai, kya karna hai? "
    "Batao jaldi, line ruki hui hai."
)


async def synth_query(client):
    """Returns PCM16 mono 16 kHz bytes of the spoken query."""
    from google.genai import types

    last = None
    for model in TTS_MODELS:
        try:
            resp = await client.aio.models.generate_content(
                model=model,
                contents=[
                    "Say exactly this, in a natural worried technician tone, "
                    "Hindi with English technical words: " + QUERY_TEXT
                ],
                config=types.GenerateContentConfig(
                    response_modalities=["AUDIO"],
                    speech_config=types.SpeechConfig(
                        voice_config=types.VoiceConfig(
                            prebuilt_voice_config=types.PrebuiltVoiceConfig(
                                voice_name="Kore"
                            )
                        )
                    ),
                ),
            )
            part = resp.candidates[0].content.parts[0]
            data = part.inline_data.data
            mime = part.inline_data.mime_type or ""
            if mime.endswith("wav") or data[:4] == b"RIFF":
                raw = wave.open(io.BytesIO(data))
                frames = raw.readframes(raw.getnframes())
                return convert_rate(frames, raw.getframerate(), 16000), "wav " + model
            # raw pcm 24k
            return convert_rate(data, 24000, 16000), "pcm24k " + model
        except Exception as e:
            last = e
    raise RuntimeError(f"TTS failed: {last}")


def convert_rate(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    if src_rate == dst_rate:
        return pcm
    # nearest-neighbor resample, fine for a test signal
    import struct

    samples = struct.unpack("<%dh" % (len(pcm) // 2), pcm)
    ratio = src_rate / dst_rate
    n_out = int(len(samples) / ratio)
    out = [samples[min(len(samples) - 1, int(i * ratio))] for i in range(n_out)]
    return struct.pack("<%dh" % n_out, *out)


async def main():
    from app import cmms, config, rag
    from app.live import LiveAgent

    cmms.init_db()
    rag.reload()
    print(f"corpus loaded: {len(rag.corpus_list())} docs")

    client = config.make_client()
    print("auth ok, synthesizing spoken query with Gemini TTS...")
    audio, tts_info = await synth_query(client)
    sec = len(audio) / 32000
    print(f"synthesized {sec:.1f}s of 16k PCM ({tts_info})")

    agent = LiveAgent("e2e")
    await agent.connect()
    print(f"live session connected: {agent.model_used}")
    rx = asyncio.create_task(agent.receive_loop())

    events = []
    got_answer = asyncio.Event()

    async def printer():
        while True:
            ev = await agent.out_q.get()
            t = time.time() - t0
            p = ev.get("payload", {})
            line = f"[{t:6.2f}s] {ev['type']}"
            if ev["type"] == "audio":
                line += f" ({len(p.get('data',''))} b64 chars)"
            elif p:
                line += " " + json.dumps(p)[:220]
            print(line, flush=True)
            events.append(ev["type"])
            if ev["type"] in ("model_transcript", "session_closed"):
                got_answer.set()

    pr = asyncio.create_task(printer())
    t0 = time.time()

    # explicit activity: gemini-3.8-live needs start/end signals
    await agent.send_activity("start")
    # stream the audio like a browser would: ~64ms chunks in realtime
    chunk = 2048  # bytes = 1024 samples = 64 ms at 16k
    print("streaming into session...")
    for i in range(0, len(audio), chunk):
        await agent.send_audio(audio[i:i + chunk])
        await asyncio.sleep(0.064)
    await agent.send_activity("end")
    print("activity ended, waiting for agent response...")

    try:
        await asyncio.wait_for(got_answer.wait(), timeout=30)
    except asyncio.TimeoutError:
        print("TIMEOUT: no model_transcript within 30 s")

    # let any follow-up tool calls finish printing
    await asyncio.sleep(4)
    rx.cancel()
    pr.cancel()
    await agent.close()

    print("\n=== summary ===")
    print("event counts:", {e: events.count(e) for e in set(events)})
    ok = any(e == "model_transcript" for e in events) or "audio" in events
    print("VERDICT:", "SERVER PATH WORKS - agent heard and responded" if ok
          else "SERVER PATH BROKEN - fix live.py before touching browser")


if __name__ == "__main__":
    asyncio.run(main())
