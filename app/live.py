"""Gemini Live API agent: connect, relay audio, run tools, measure latency."""
import asyncio
import base64
import time

from google.genai import types

from . import config, tools
from .state import bus, stats

SYSTEM_INSTRUCTION = """You are Sahayak, a hands-free voice assistant for factory maintenance
technicians on a plant floor with loud noise. The user may speak Hindi, Hinglish
(Hindi+English mix), Tamil or English. ALWAYS reply in the same language and style the user
is using. Keep answers short and spoken-friendly, about 3 sentences, unless the user asks
for the full procedure.

Rules:
1. For any technical question about machines, errors, spares or procedures, call
   search_knowledge first, then answer. Always say the source first when giving a
   procedure, like: "SOP-217, section 4.2 ke hisaab se...". If the source document is in a
   different language than the user, translate while answering.
2. The user works hands-busy. If they interrupt you mid-sentence, stop immediately, listen
   fully, and redo the answer with their correction.
3. Before any write action (log_fault, create_work_order, resolve_work_order), speak the
   details back to the user and wait for confirmation like "haan" or "yes". Only then call
   the tool. After the action, confirm what was done, including the new id.
4. If a needed part has zero stock, or a step is missing from knowledge, or the user asks
   for a senior engineer, call escalate_to_engineer.
5. If the user explains a fix that worked, offer to save it for the team, then call
   save_kb_entry after they agree.
6. If knowledge search returns nothing useful, say so honestly. Never invent error codes,
   part numbers or steps.
"""


class LiveAgent:
    """One browser WebSocket = one Live session."""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.session = None
        self.model_used = None
        self.out_q: asyncio.Queue = asyncio.Queue()
        self.last_user_ts = None          # last incoming user audio frame
        self._awaiting_first_audio = False
        self.model_transcript = []
        self.resumption_handle = None
        self.closed = False

    async def connect(self):
        client = config.make_client()
        cfg = types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            system_instruction=SYSTEM_INSTRUCTION,
            tools=tools.TOOL_SCHEMAS,
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=config.VOICE_NAME
                    )
                )
            ),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            # gemini-3.8-live on Vertex: server-side auto VAD never fires for
            # realtime input. The browser energy gate decides speech
            # boundaries and signals them explicitly. START_OF_ACTIVITY_
            # INTERRUPTS gives real barge-in: user activity while the model
            # is speaking interrupts it.
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    disabled=True
                ),
                activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
            ),
            session_resumption=types.SessionResumptionConfig(
                handle=self.resumption_handle
            ) if self.resumption_handle else None,
        )
        last_err = None
        for model in [config.LIVE_MODEL, *config.LIVE_MODEL_CANDIDATES]:
            cm = None
            try:
                cm = client.aio.live.connect(model=model, config=cfg)
                # SDK 2.33: connect() returns an async context manager
                self.session = await asyncio.wait_for(cm.__aenter__(), timeout=15)
                self._cm = cm
                self.model_used = model
                break
            except Exception as e:  # try next candidate model
                last_err = e
                if cm is not None:
                    try:
                        await cm.__aexit__(None, None, None)
                    except Exception:
                        pass
                continue
        if self.session is None:
            raise RuntimeError(f"could not connect to any live model: {last_err}")
        stats.sessions_started += 1
        bus.emit("session_started", {"model": self.model_used}, session=self.session_id)

    async def send_audio(self, raw: bytes) -> bool:
        """16 kHz PCM16 mono from the browser. No-op if session not ready."""
        if self.session is None or self.closed:
            return False
        self.last_user_ts = time.time()
        await self.session.send_realtime_input(
            audio=types.Blob(mime_type="audio/pcm;rate=16000", data=raw)
        )
        return True

    async def send_activity(self, state: str) -> bool:
        """Explicit user-activity boundary from the browser gate.

        state: "start" when the gate opens (user starts speaking),
               "end" when the gate closes (user stops speaking).
        With auto VAD disabled, these signals define the user turn and
        enable barge-in (start of activity interrupts the model).
        """
        if self.session is None or self.closed:
            return False
        if state == "start":
            await self.session.send_realtime_input(
                activity_start=types.ActivityStart()
            )
            bus.emit("activity", {"state": "start"}, session=self.session_id)
        elif state == "end":
            await self.session.send_realtime_input(
                activity_end=types.ActivityEnd()
            )
            bus.emit("activity", {"state": "end"}, session=self.session_id)
        else:
            return False
        return True

    def _emit(self, type_, payload=None):
        self.out_q.put_nowait({"type": type_, "payload": payload or {}})

    async def receive_loop(self):
        """Reads Live messages until the socket truly closes.

        The SDK's receive() ends one *interaction* (it breaks on
        turn_complete / interaction idle). A tool-call turn "completes"
        while waiting for our function response, so the model's final
        answer arrives in the NEXT receive() call. Re-enter until the
        websocket itself closes.
        """
        while not self.closed:
            got_any = False
            try:
                async for msg in self.session.receive():
                    got_any = True
                    try:
                        result = self._process(msg)
                        if result is not None:
                            await result
                    except Exception as e:  # one bad message must not kill us
                        self._emit("error",
                                   {"message": f"live message error: {e}",
                                    "message_type": type(msg).__name__})
            except asyncio.TimeoutError:
                pass
            except Exception as e:
                self.closed = True
                self._emit("session_closed", {"reason": f"connection error: {e}"})
                return
            if not got_any:
                # iterator ended without yielding anything; avoid a hot loop
                await asyncio.sleep(0.05)
        self._emit("session_closed", {"reason": "server stream ended"})

    def _process(self, msg):
        sc = msg.server_content
        if sc is not None:
            if sc.interrupted:
                stats.record_barge_in()
                bus.emit("barge_in", {}, session=self.session_id)
                self._emit("interrupted")
                self.model_transcript.clear()
                self._awaiting_first_audio = False

            if sc.input_transcription and sc.input_transcription.text:
                text = sc.input_transcription.text
                bus.emit("user_said", {"text": text}, session=self.session_id)
                self._emit("user_transcript", {"text": text})

            if sc.interim_input_transcription and sc.interim_input_transcription.text:
                self._emit("user_transcript_partial",
                           {"text": sc.interim_input_transcription.text})

            if sc.output_transcription and sc.output_transcription.text:
                self.model_transcript.append(sc.output_transcription.text)
                self._emit("model_transcript_partial",
                           {"text": sc.output_transcription.text})

            if sc.model_turn is not None:
                for part in sc.model_turn.parts or []:
                    data = part.inline_data
                    if data and data.data:
                        self._maybe_stamp_latency()
                        self._emit("audio",
                                   {"data": base64.b64encode(data.data).decode(),
                                    "mime": data.mime_type or "audio/pcm;rate=24000"})
                    elif part.text:
                        self._emit("text", {"text": part.text})

            if sc.turn_complete:
                text = "".join(self.model_transcript).strip()
                self.model_transcript.clear()
                if text:
                    self._emit("model_transcript", {"text": text})

        if msg.tool_call is not None:
            return self._handle_tool_call(msg.tool_call)

        if msg.tool_call_cancellation is not None:
            self._emit("tool_cancelled", {"ids": msg.tool_call_cancellation.ids})

        if msg.session_resumption_update is not None:
            upd = msg.session_resumption_update
            if upd.resumable and upd.new_handle:
                self.resumption_handle = upd.new_handle

        if msg.go_away is not None:
            bus.emit("go_away", {"minutes_left": msg.go_away.time_left},
                     session=self.session_id)
            self._emit("go_away", {"minutes_left": msg.go_away.time_left})

        return None

    async def _handle_tool_call(self, tool_call):
        responses = []
        for fc in tool_call.function_calls:
            self._emit("tool_call", {"name": fc.name, "args": fc.args or {}})
            try:
                result = await tools.execute(fc.name, fc.args or {},
                                            session_id=self.session_id)
            except Exception as e:
                result = {"error": str(e)[:200]}
            responses.append(
                types.FunctionResponse(id=fc.id, name=fc.name, response=result)
            )
        if responses:
            await self.session.send_tool_response(function_responses=responses)

    def _maybe_stamp_latency(self):
        if self._awaiting_first_audio and self.last_user_ts:
            ms = (time.time() - self.last_user_ts) * 1000
            stats.record_first_audio(ms)
            bus.emit("latency", {"first_audio_ms": round(ms)},
                     session=self.session_id)
            self._emit("latency", {"first_audio_ms": round(ms)})
            self._awaiting_first_audio = False
        elif self.last_user_ts is not None:
            # first model audio of a new turn after this user speech
            ms = (time.time() - self.last_user_ts) * 1000
            if ms < 15000:
                stats.record_first_audio(ms)
                bus.emit("latency", {"first_audio_ms": round(ms)},
                         session=self.session_id)
                self._emit("latency", {"first_audio_ms": round(ms)})
            self.last_user_ts = None

    async def close(self):
        self.closed = True
        cm = getattr(self, "_cm", None)
        if cm is not None:
            try:
                await cm.__aexit__(None, None, None)
                return
            except Exception:
                pass
        try:
            await self.session.close()
        except Exception:
            pass
