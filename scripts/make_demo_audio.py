"""Generate demo audio files: questions in Tamil, Hindi, Hinglish and English.

The user speaks Hinglish and Hindi but not Tamil, so Tamil lines for the demo
are produced with Gemini TTS and played into the mic from a speaker.

Run:  .venv/bin/python scripts/make_demo_audio.py
Output: demo/*.wav (16 kHz, 16-bit mono)
"""
import asyncio
import io
import struct
import sys
import wave
from pathlib import Path

sys.path.insert(0, ".")

OUT = Path(__file__).resolve().parent.parent / "demo"
TTS_MODELS = ["gemini-3.8-flash-tts", "gemini-2.5-flash-preview-tts"]

LINES = {
    # Tamil: "Line 3 has the E-217 error, what should I do?"
    "tamil-e217": ("Tamil line for the demo. Speak as a technician on a factory floor: "
                   "லைன் 3-ல இ-217 பிழை வந்திருக்கு, என்ன செய்யணும்?"),
    # Tamil: "Is the T280 belt in stock?"
    "tamil-stock": ("Tamil line for the demo. Speak as a technician on a factory floor: "
                    "டி280 பெல்ட் ஸ்டாக்கில இருக்கா?"),
    "hindi-e217": ("Hindi line for the demo. Speak as a technician on a factory floor: "
                   "लाइन 3 में ई-217 एरर आ गया है, क्या करना है?"),
    "hinglish-e217": ("Say exactly this in a natural spoken style, Hindi with English words: "
                      "Line 3 pe E-217 error aa gaya hai, kya karna hai?"),
    "hinglish-log": ("Say exactly this in a natural spoken style, Hindi with English words: "
                     "Iska fault log kar do."),
    "hinglish-yes": ("Say exactly this in a natural spoken style, Hindi with English words: "
                     "Haan, confirm karo."),
    "hinglish-belt": ("Say exactly this in a natural spoken style, Hindi with English words: "
                      "Belt T 280 ka stock kitna hai?"),
    "english-e217": ("Say exactly this in a natural spoken style: "
                     "Line 3 is showing error E 217. What should I do?"),
    "hinglish-motor": ("Say exactly this in a natural spoken style, Hindi with English words: "
                       "Motor five H P ka stock kitna hai?"),
    "hinglish-wo": ("Say exactly this in a natural spoken style, Hindi with English words: "
                    "Iske liye work order bana do."),
}


def convert_rate(pcm: bytes, src: int, dst: int) -> bytes:
    if src == dst:
        return pcm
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


async def synth(client, prompt, voice):
    from google.genai import types

    last = None
    for model in TTS_MODELS:
        try:
            resp = await client.aio.models.generate_content(
                model=model,
                contents=[prompt],
                config=types.GenerateContentConfig(
                    response_modalities=["AUDIO"],
                    speech_config=types.SpeechConfig(
                        voice_config=types.VoiceConfig(
                            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice))),
                ),
            )
            data = resp.candidates[0].content.parts[0].inline_data
            if data.data[:4] == b"RIFF" or (data.mime_type or "").endswith("wav"):
                raw = wave.open(io.BytesIO(data.data))
                return convert_rate(raw.readframes(raw.getnframes()), raw.getframerate(), 16000), model
            rate = 24000
            if "rate=" in (data.mime_type or ""):
                rate = int(data.mime_type.split("rate=")[1].split(";")[0])
            return convert_rate(data.data, rate, 16000), model
        except Exception as e:
            last = e
    raise RuntimeError(f"TTS failed: {last}")


async def main():
    from app import config

    OUT.mkdir(exist_ok=True)
    client = config._make_client("us-central1")
    for name, prompt in LINES.items():
        # male voice for the technician, so it never sounds like Sahayak (Aoede)
        pcm, model = await synth(client, prompt, "Charon")
        path = OUT / f"{name}.wav"
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(pcm)
        print(f"{name}.wav  {len(pcm) / 32000:4.1f}s  ({model})")
    (OUT / "LINES.md").write_text(
        "# Demo audio lines\n\n"
        "Play these from a laptop or a second phone into the mic. All are 16 kHz mono WAV.\n\n"
        "| File | Line |\n|---|---|\n"
        "| tamil-e217.wav | Tamil: Line 3 has the E-217 error, what should I do? |\n"
        "| tamil-stock.wav | Tamil: Is the T280 belt in stock? |\n"
        "| hindi-e217.wav | Hindi: Line 3 has the E-217 error, what should I do? |\n"
        "| hinglish-e217.wav | Hinglish: Line 3 pe E-217 error aa gaya hai, kya karna hai? |\n"
        "| hinglish-log.wav | Hinglish: Iska fault log kar do |\n"
        "| hinglish-yes.wav | Hinglish: Haan, confirm karo |\n"
        "| hinglish-belt.wav | Hinglish: Belt T 280 ka stock kitna hai? |\n"
        "| english-e217.wav | English: Line 3 is showing error E 217. What should I do? |\n",
        encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
