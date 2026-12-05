"""Probe what Vertex AI accepts for the Live API with the current SDK.

Run:  .venv313/bin/python scripts/probe_vertex.py [models|features|resume|quota|all]

Prints facts only. Never prints credentials.
"""
import asyncio
import json
import os
import sys
import time

from dotenv import load_dotenv

load_dotenv()

from google import genai
from google.genai import types

PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT", "")
SA_KEY = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "")


def client_for(location):
    creds = None
    if SA_KEY and os.path.exists(SA_KEY):
        import google.auth
        creds, _ = google.auth.load_credentials_from_file(
            SA_KEY, scopes=["https://www.googleapis.com/auth/cloud-platform"])
    return genai.Client(vertexai=True, project=PROJECT, location=location,
                        credentials=creds)


VOCAB = ["Sahayak", "SOP-217", "SOP-402", "SOP-118", "SOP-701", "E-217", "E-402",
         "BELT-T280", "VALVE-P16", "SENSOR-PT12", "MOTOR-5HP", "COUPLING-L3",
         "Hinglish", "CMMS", "work order", "Line 3", "LOTO", "maintenance",
         "technician", "conveyor", "hydraulic", "tension", "torque"]

TOOLS = [{"function_declarations": [{
    "name": "search_knowledge",
    "description": ("Search enterprise SOPs when the user asks about a machine error, "
                    "a spare part or a repair procedure. Invocation condition: the "
                    "question mentions an error code, a machine, a part or a procedure."),
    "behavior": "BLOCKING",
    "parameters_json_schema": {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    },
}]}]


def full_config(handle=None, blocking=True):
    tools = json.loads(json.dumps(TOOLS))
    if not blocking:
        tools[0]["function_declarations"][0].pop("behavior")
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction="You are Sahayak, a voice helper for factory technicians.",
        tools=tools,
        speech_config=types.SpeechConfig(
            language_code="en-IN",
            voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(
                voice_name="Aoede"))),
        input_audio_transcription=types.AudioTranscriptionConfig(
            language_codes=["en-IN", "hi-IN", "ta-IN"],
            custom_vocabulary=VOCAB),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(disabled=True),
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
            turn_coverage=types.TurnCoverage.TURN_INCLUDES_ONLY_ACTIVITY),
        session_resumption=types.SessionResumptionConfig(handle=handle, transparent=True),
        context_window_compression=types.ContextWindowCompressionConfig(
            trigger_tokens=100_000,
            sliding_window=types.SlidingWindow(target_tokens=4_000)),
    )


def minimal_config():
    return types.LiveConnectConfig(response_modalities=["AUDIO"])


def short(e):
    s = str(e).replace("\n", " ")
    return s[:300]


async def try_connect(label, location, model, cfg):
    t0 = time.time()
    cm = None
    try:
        client = client_for(location)
        cm = client.aio.live.connect(model=model, config=cfg)
        session = await asyncio.wait_for(cm.__aenter__(), timeout=20)
        ms = round((time.time() - t0) * 1000)
        print(f"  OK    {label:42s} {ms} ms  session_id={session.session_id}")
        await cm.__aexit__(None, None, None)
        return True
    except Exception as e:
        ms = round((time.time() - t0) * 1000)
        print(f"  FAIL  {label:42s} {ms} ms  {short(e)}")
        if cm is not None:
            try:
                await cm.__aexit__(None, None, None)
            except Exception:
                pass
        return False


async def probe_models():
    print("\n[models] minimal config, connect only")
    for location, model in [("us-central1", "gemini-3.8-live"),
                            ("us-central1", "gemini-4-live"),
                            ("asia-south1", "gemini-3.8-live"),
                            ("asia-south1", "gemini-4-live"),
                            ("global", "gemini-3.8-live"),
                            ("us-central1", "gemini-live-2.5-flash-native-audio")]:
        await try_connect(f"{model} @ {location}", location, model, minimal_config())


async def run_turn(session, text, max_s=25):
    """Send one text turn, print the message stream until turn_complete."""
    print(f"  -> user: {text}")
    t0 = time.time()
    await session.send_client_content(
        turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=True)
    last = t0
    seen = []
    while True:
        try:
            async for msg in session.receive():
                sc = msg.server_content
                if msg.setup_complete:
                    print("     setup_complete", msg.setup_complete.session_id)
                if msg.session_resumption_update:
                    u = msg.session_resumption_update
                    seen.append("resume_update")
                    print(f"     resumption_update resumable={u.resumable} "
                          f"handle={'yes' if u.new_handle else 'no'} "
                          f"last_consumed={u.last_consumed_client_message_index}")
                if msg.tool_call:
                    calls = msg.tool_call.function_calls
                    print(f"     tool_call {[c.name for c in calls]} "
                          f"args={calls[0].args} (+{round((time.time()-t0)*1000)} ms)")
                    resp = [types.FunctionResponse(
                        id=c.id, name=c.name,
                        response={"status": "ok", "retryable": False,
                                  "message": "found 1 document",
                                  "results": [{"doc_id": "SOP-217", "section": "Reset steps",
                                               "text": "E-217 means belt tension out of range. "
                                                       "Stop the line, loosen the tensioner, "
                                                       "set to 4.2 mm, restart."}]})
                            for c in calls]
                    await session.send_tool_response(function_responses=resp)
                if msg.tool_call_cancellation:
                    print("     tool_call_cancellation", list(msg.tool_call_cancellation.ids or []))
                if msg.usage_metadata:
                    um = msg.usage_metadata
                    print(f"     usage prompt={um.prompt_token_count} "
                          f"response={um.response_token_count} total={um.total_token_count} "
                          f"details={um.response_tokens_details}")
                if msg.go_away:
                    print("     go_away", msg.go_away.time_left)
                if sc:
                    if sc.interrupted:
                        print("     interrupted")
                    if sc.input_transcription and sc.input_transcription.text:
                        print("     user_transcript:", sc.input_transcription.text)
                    if sc.output_transcription and sc.output_transcription.text:
                        print("     model:", sc.output_transcription.text.strip())
                    if sc.model_turn and sc.model_turn.parts:
                        for p in sc.model_turn.parts:
                            if p.inline_data and p.inline_data.data:
                                if not any(s.startswith("audio") for s in seen):
                                    seen.append("audio")
                                    print(f"     first audio at +{round((time.time()-t0)*1000)} ms, "
                                          f"mime={p.inline_data.mime_type}")
                    if sc.turn_complete:
                        print(f"     turn_complete reason={sc.turn_complete_reason} "
                              f"(+{round((time.time()-t0)*1000)} ms)")
                        return
                if time.time() - last > max_s:
                    print("     (timeout waiting)")
                    return
                last = time.time()
        except Exception as e:
            print("     receive error:", short(e))
            return
        await asyncio.sleep(0.01)


async def probe_features(location="us-central1"):
    print(f"\n[features] full documented config on gemini-3.8-live @ {location}")
    client = client_for(location)
    try:
        cm = client.aio.live.connect(model="gemini-3.8-live", config=full_config())
        session = await asyncio.wait_for(cm.__aenter__(), timeout=20)
    except Exception as e:
        print("  connect FAIL:", short(e))
        return None
    print("  connect OK: language_code=en-IN, resumption transparent, compression, "
          "custom vocabulary, turn_coverage, BLOCKING tool")
    try:
        await run_turn(session, "Line 3 par E-217 error aa gaya, kya karna hai?")
    finally:
        await cm.__aexit__(None, None, None)
    return session


async def probe_features_plain():
    """Same turn with the fallback model and a config stripped of 3.8-only fields."""
    print("\n[features-fallback] gemini-live-2.5-flash-native-audio @ us-central1")
    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction="You are Sahayak, a voice helper for factory technicians.",
        tools=json.loads(json.dumps(TOOLS)),
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Aoede"))),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(disabled=True),
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
            turn_coverage=types.TurnCoverage.TURN_INCLUDES_ONLY_ACTIVITY),
        session_resumption=types.SessionResumptionConfig(transparent=True),
    )
    client = client_for("us-central1")
    try:
        cm = client.aio.live.connect(model="gemini-live-2.5-flash-native-audio", config=cfg)
        session = await asyncio.wait_for(cm.__aenter__(), timeout=20)
    except Exception as e:
        print("  connect FAIL:", short(e))
        return
    print("  connect OK")
    try:
        await run_turn(session, "Line 3 par E-217 error aa gaya, kya karna hai?")
    finally:
        await cm.__aexit__(None, None, None)


async def probe_resume():
    print("\n[resume] transparent session resumption")
    client = client_for("us-central1")
    cm = client.aio.live.connect(model="gemini-3.8-live", config=full_config())
    session = await asyncio.wait_for(cm.__aenter__(), timeout=20)
    handle = {"v": None}

    async def watch():
        try:
            while True:
                msg = await session._receive()  # continuous stream, no interaction boundary
                u = msg.session_resumption_update
                if u and u.resumable and u.new_handle:
                    handle["v"] = u.new_handle
                if msg.go_away:
                    print("     go_away", msg.go_away.time_left)
        except Exception:
            pass

    watcher = asyncio.create_task(watch())
    await asyncio.sleep(2.0)
    print("  handle before any turn:", "yes" if handle["v"] else "no")
    await session.send_client_content(
        turns=types.Content(role="user", parts=[types.Part(
            text="My name is Ravi and I am on Line 3. Just reply with one short sentence.")]),
        turn_complete=True)
    await asyncio.sleep(8)
    print("  handle after one turn:", "yes" if handle["v"] else "no")
    await cm.__aexit__(None, None, None)
    watcher.cancel()
    if not handle["v"]:
        print("  no handle received, cannot test resumption")
        return
    cm2 = client.aio.live.connect(model="gemini-3.8-live",
                                  config=full_config(handle=handle["v"]))
    session2 = await asyncio.wait_for(cm2.__aenter__(), timeout=20)
    print("  reconnected with handle OK")
    try:
        await run_turn(session2, "What is my name and which line am I on? One short sentence.")
    finally:
        await cm2.__aexit__(None, None, None)


async def probe_quota():
    print("\n[quota] how many parallel gemini-3.8-live sessions can this project hold?")
    client = client_for("us-central1")
    held = []
    limit = None
    for i in range(1, 41):
        try:
            cm = client.aio.live.connect(model="gemini-3.8-live", config=minimal_config())
            s = await asyncio.wait_for(cm.__aenter__(), timeout=20)
            held.append((cm, s))
        except Exception as e:
            limit = i - 1
            print(f"  session {i} refused: {short(e)}")
            break
        await asyncio.sleep(0.2)
    if limit is None:
        print(f"  opened all {len(held)} test sessions without error")
    else:
        print(f"  limit looks like {limit} concurrent sessions")
    for cm, _ in reversed(held):
        try:
            await cm.__aexit__(None, None, None)
        except Exception:
            pass


async def main():
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    if what in ("models", "all"):
        await probe_models()
    if what in ("features", "all"):
        await probe_features(os.getenv("PROBE_LOCATION", "us-central1"))
    if what in ("fallback", "all"):
        await probe_features_plain()
    if what in ("resume", "all"):
        await probe_resume()
    if what in ("quota", "all"):
        await probe_quota()


if __name__ == "__main__":
    asyncio.run(main())
