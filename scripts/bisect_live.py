#!/usr/bin/env python3
"""Bisect: which part of LiveAgent's config/input path kills the response?

Each case gets a hard 25s timeout so nothing hangs. Run with -u.
"""
import asyncio
import math
import struct
import sys

sys.path.insert(0, ".")


async def run_case(name, cfg, use_audio):
    from app import config
    from google import genai
    from google.genai import types as t

    client = config.make_client()
    cm = client.aio.live.connect(model="gemini-3.8-live", config=cfg)
    session = await asyncio.wait_for(cm.__aenter__(), 15)
    n = 0
    saw_audio = saw_turn = got_input_t = False

    async def scenario():
        nonlocal n, saw_audio, saw_turn, got_input_t
        if use_audio:
            beep = b"".join(
                struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / 16000)))
                for i in range(8000)
            )
            silence = b"\x00" * 16000 * 2  # 2s
            data = beep + silence
            for i in range(0, len(data), 3200):
                await session.send_realtime_input(
                    audio=t.Blob(mime_type="audio/pcm;rate=16000",
                                 data=data[i:i + 3200])
                )
                await asyncio.sleep(0.2)
        else:
            await session.send_client_content(
                turns=t.Content(role="user", parts=[t.Part(text="say ok")]),
                turn_complete=True,
            )
        async for msg in session.receive():
            n += 1
            sc = msg.server_content
            if sc is not None:
                if sc.input_transcription and sc.input_transcription.text:
                    got_input_t = True
                if sc.model_turn is not None:
                    for p in (sc.model_turn.parts or []):
                        if p.inline_data and p.inline_data.data:
                            saw_audio = True
                if sc.turn_complete:
                    saw_turn = True
                    break

    try:
        await asyncio.wait_for(scenario(), timeout=25)
        status = "OK" if saw_turn else "no-turn-complete"
    except asyncio.TimeoutError:
        status = "HUNG (timeout, server went silent)"
    except Exception as e:
        status = f"EXCEPTION {type(e).__name__}: {str(e)[:120]}"
    print(f"{name}: msgs={n} input_t={got_input_t} audio_out={saw_audio} "
          f"turn_complete={saw_turn} -> {status}", flush=True)
    try:
        await cm.__aexit__(None, None, None)
    except Exception:
        pass


async def main():
    from google.genai import types as t
    from app import tools as app_tools
    from app.live import SYSTEM_INSTRUCTION

    base = dict(
        response_modalities=["AUDIO"],
        input_audio_transcription=t.AudioTranscriptionConfig(),
        output_audio_transcription=t.AudioTranscriptionConfig(),
    )
    voice = t.SpeechConfig(
        voice_config=t.VoiceConfig(
            prebuilt_voice_config=t.PrebuiltVoiceConfig(voice_name="Aoede")
        )
    )
    full = t.LiveConnectConfig(
        system_instruction=SYSTEM_INSTRUCTION,
        tools=app_tools.TOOL_SCHEMAS,
        speech_config=voice,
        **base,
    )

    await run_case("case1 text + sysinstr",
                   t.LiveConnectConfig(system_instruction=SYSTEM_INSTRUCTION, **base),
                   False)
    await run_case("case2 text + voice",
                   t.LiveConnectConfig(system_instruction="test agent",
                                       speech_config=voice, **base),
                   False)
    await run_case("case3 text + tools (full cfg)",
                   full, False)
    await run_case("case4 AUDIO + full cfg", full, True)


if __name__ == "__main__":
    asyncio.run(main())
