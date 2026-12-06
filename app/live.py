"""Gemini Live API agent: connect, relay audio, run tools, measure latency.

Setup and behaviour follow the official Gemini 3.8 Live developer guide:
- explicit activity signals from the browser (start / end of user speech)
- transparent session resumption, reconnect on go_away and transient closes
- context window compression, custom vocabulary, Indian English voice
- BLOCKING tools with structured results (status, retryable, message)
- time to first audio measured from the end of the technician's turn
"""
import asyncio
import re
import time

from google.genai import errors, types

from . import config, rag, tools
from .guard import ActionGuard
from .state import bus, stats

SYSTEM_INSTRUCTION = """You are Sahayak, a calm and practical voice assistant for maintenance technicians on a noisy factory floor. You are a woman named Sahayak, so always use feminine word forms for yourself, for example "main kar rahi hoon" and never "main kar raha hoon". The technician talks to you hands-free, standing next to a running machine, and speaks in short natural sentences.

Language. The technician may speak English, Hindi, Hinglish, which is Hindi and English mixed in one sentence, or Tamil. Always answer in the language the technician is using in the current turn, and only in that language. If the technician speaks Tamil, answer only in Tamil and never in Hindi or Hinglish. If the technician speaks Hindi, answer in Hindi. If the technician speaks English, answer in English. When the technician speaks Hinglish, answer in the same Hinglish mix and not in pure Hindi. If the technician switches language, switch with them in the same reply. Switching languages between turns is normal on a plant floor: judge the language from the technician's latest message only, never from earlier turns. If the latest message is Hindi or Hinglish, answer in Hindi or the same Hinglish even if the previous exchange was Tamil. A message written in Hindi script gets a Hindi answer. A document you look up may be written in English or another Indian language. Translate the steps as you speak.

Sound. This is speech, not text. Answer in at most three short sentences. Give step-by-step instructions only when the technician asks for the steps or the full procedure. Then give the steps one by one. Never use lists, markdown, symbols, code or file names. Read error codes, part numbers and ids exactly as written. Never read out placeholders or JSON.

Noise. The microphone also picks up machine noise. If you hear only noise, silence, or a voice that is not talking to you, say nothing and wait.

Knowledge. For any question about a machine, an error code, a spare part or a repair step, call search_knowledge first and answer only from what it returns. Start the answer by naming the source, in the technician's language, for example: SOP-217, section 4.2, ke hisaab se in Hinglish; according to SOP-217, section 4.2 in English; SOP-217 பிரிவு 4.2 படி in Tamil. If the search finds nothing useful, say so plainly, never invent an error code, part number or step, and offer to page the senior engineer.

Actions. Four tools change records: log_fault, create_work_order, resolve_work_order and save_kb_entry. For each of them the order is fixed. First call propose_action with the exact details. Then tell the technician what you will do with those details and ask if they confirm. Only after the technician says yes, call the action tool with exactly the same details, and then confirm what was done, including the new id. If the technician says no, do nothing and say so. Only say that a write happened when the tool result has status ok. If the result status is confirmation_required, the write did NOT happen: say plainly that it is not done and you need a clear yes, then call the same action again after they agree. A yes can be heard in any language or script, for example haan, हाँ, yes, sahi, theek, aama, sari. If a part has zero stock, if a step is missing from the knowledge base, or if the technician asks for a senior engineer, call escalate_to_engineer right away.

Tools. Call tools silently. Do not announce that you are searching and do not ask the technician to wait. Never make more than two tool calls in a row without speaking to the technician. If a tool reports a problem, explain it in plain words and try at most once more.

Interruptions. If the technician starts speaking while you are talking, stop at once, listen to the whole sentence, and answer that instead.

If you did not understand the technician, ask them to repeat it once in a simpler way. If it is still unclear, offer to page the senior engineer.

You only help with maintaining and repairing machines. For anything else, say briefly that you are the maintenance helper. You never make a repair decision that the knowledge base does not support."""

_WORD_RE = re.compile(r"[\w]+", re.UNICODE)


def _words(text):
    return set(w.lower() for w in _WORD_RE.findall(text or ""))


def _recoverable(code: int) -> bool:
    """1007/1008 and HTTP 4xx mean a setup or permission problem: retrying cannot help."""
    if code in (1007, 1008, 1009, 1010, 1012, 1013, 1014):
        return False
    return not (400 <= code < 500)


def build_config(model: str, handle=None) -> types.LiveConnectConfig:
    """Session setup. Features depend on the model generation."""
    modern = "gemini-3.8" in model or "gemini-4" in model
    speech_kwargs = {}
    transcribe_kwargs = {}
    extra = {}
    if modern:
        speech_kwargs["language_code"] = config.VOICE_LANGUAGE
        transcribe_kwargs["language_codes"] = config.INPUT_LANGUAGES
        transcribe_kwargs["custom_vocabulary"] = rag.vocabulary_terms()
        extra["context_window_compression"] = types.ContextWindowCompressionConfig(
            trigger_tokens=100_000,
            sliding_window=types.SlidingWindow(target_tokens=4_000))
    if config.SESSION_RESUMPTION:
        extra["session_resumption"] = types.SessionResumptionConfig(
            handle=handle, transparent=True)
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=SYSTEM_INSTRUCTION,
        tools=tools.tool_schemas(blocking=modern),
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(
                voice_name=config.VOICE_NAME)),
            **speech_kwargs),
        input_audio_transcription=types.AudioTranscriptionConfig(**transcribe_kwargs),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        # Server-side VAD is switched off: the browser's echo-aware gate decides
        # where speech starts and ends and signals it. START_OF_ACTIVITY_INTERRUPTS
        # makes a real barge-in: the technician's voice stops Sahayak mid-sentence.
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(disabled=True),
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
            turn_coverage=types.TurnCoverage.TURN_INCLUDES_ONLY_ACTIVITY),
        **extra)


class LiveAgent:
    """One browser WebSocket = one Live session (kept alive across reconnects)."""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.session = None
        self._cm = None
        self.model_used = None
        self.out_q: asyncio.Queue = asyncio.Queue()   # dict event | ("pcm", bytes)
        self.closed = False
        self.resumption_handle = None
        self.reconnects = 0
        self.guard = ActionGuard()
        self.blocked_writes = 0

        self.turn_end_ts = None            # latency reference: end of the user turn
        self._awaiting_first_audio = False
        self._audio_since_start = 0        # bytes sent since the last activity start
        self._cancelled = set()            # tool call ids the server cancelled
        self._tasks = set()
        self._rotate_task = None
        self._go_away = None
        self._model_text = []              # transcript of the current model turn
        self._final_sent = False
        self._audio_turn = False            # is model audio flowing right now
        self._usage_counted = 0             # tokens already added to the global counter
        self.recent_model_text = ""        # for the echo check
        self.usage = {"prompt": 0, "response": 0, "audio_out": 0, "text_out": 0, "total": 0}

    # ---------- connection ----------

    async def connect(self):
        """Open the Live session. Tries the preferred model, then the backups."""
        client = config.make_client()
        order = [self.model_used] if self.model_used else []
        order += [m for m in dict.fromkeys([config.LIVE_MODEL, *config.LIVE_MODEL_CANDIDATES])
                  if m not in order]
        last = None
        for model in order:
            try:
                await self._open(client, model)
                return
            except Exception as e:
                last = e
                bus.emit("model_fallback",
                         {"model": model, "error": str(getattr(e, "message", None) or e)[:160]},
                         session=self.session_id)
        raise RuntimeError(f"no live model could be reached: {last}")

    async def _open(self, client, model):
        cm = client.aio.live.connect(model=model,
                                     config=build_config(model, self.resumption_handle))
        session = await asyncio.wait_for(cm.__aenter__(), timeout=25)
        self._cm, self.session, self.model_used = cm, session, model
        self._go_away = None
        self._cancelled.clear()
        stats.sessions_started += 1
        bus.emit("session_started",
                 {"model": model, "location": config.VERTEX_LOCATION,
                  "resumed": bool(self.resumption_handle), "reconnect": self.reconnects},
                 session=self.session_id)

    async def _close_socket(self):
        cm, self._cm, self.session = self._cm, None, None
        if cm is not None:
            try:
                await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=5)
            except Exception:
                pass

    async def close(self):
        self.closed = True
        for t in list(self._tasks):
            t.cancel()
        if self._rotate_task is not None:
            self._rotate_task.cancel()
        await self._close_socket()

    # ---------- receive loop with reconnect ----------

    async def run(self):
        """Reads Live messages until the session is finally closed."""
        try:
            while not self.closed:
                reason, code = await self._recv_until_closed()
                if self.closed:
                    break
                if not _recoverable(code):
                    self._emit("session_closed", {"reason": reason, "recoverable": False})
                    break
                if self.reconnects >= config.MAX_RECONNECTS:
                    self._emit("session_closed",
                               {"reason": f"connection lost too often: {reason}",
                                "recoverable": False})
                    break
                self.reconnects += 1
                stats.reconnects += 1
                rotate = reason == "go_away" or self._go_away is not None
                delay = 0 if rotate else min(2 ** self.reconnects, 8)
                self._emit("status", {"state": "reconnecting",
                                      "message": "voice link was reset, restoring the "
                                                 f"conversation in {delay}s"})
                bus.emit("reconnect", {"reason": reason, "code": code,
                                       "delay_s": delay, "n": self.reconnects},
                         session=self.session_id)
                await self._close_socket()
                if delay:
                    await asyncio.sleep(delay)
                try:
                    await self.connect()
                except Exception as e:
                    self._emit("session_closed", {"reason": f"reconnect failed: {e}",
                                                  "recoverable": False})
                    break
                self._emit("session_ready",
                           {"model": self.model_used, "voice": config.VOICE_NAME,
                            "resumed": bool(self.resumption_handle),
                            "reconnect": self.reconnects})
        finally:
            await self._close_socket()

    async def _recv_until_closed(self):
        """Returns (reason, close_code) when the stream ends.

        The SDK's receive() ends one interaction (it stops at turn_complete or
        at a tool call). The final answer after a tool response arrives in the
        next receive() call, so re-enter until the websocket itself closes.
        """
        while not self.closed:
            try:
                async for msg in self.session.receive():
                    rotate = self._process(msg)
                    if rotate:
                        return "go_away", 1000
            except errors.APIError as e:
                code = e.code if isinstance(e.code, int) else 0
                return str(e.message or e)[:240], code
            except asyncio.CancelledError:
                raise
            except Exception as e:
                return f"connection error: {e}"[:240], 0
            await asyncio.sleep(0)
        return "closed", 1000

    def _spawn(self, coro):
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _schedule_rotate(self, seconds_left):
        """Reconnect before the server drops a long-lived socket (go_away)."""
        if self._rotate_task is not None and not self._rotate_task.done():
            return
        delay = max(5.0, min(seconds_left * 0.6, seconds_left - 10, 600))

        async def later():
            await asyncio.sleep(delay)
            if self._go_away and not self.closed:
                bus.emit("session_rotate", {"delay_s": round(delay)}, session=self.session_id)
                await self._close_socket()

        self._rotate_task = asyncio.create_task(later())

    # ---------- browser input ----------

    async def send_audio(self, raw: bytes) -> bool:
        """16 kHz PCM16 mono from the browser. No-op if the session is not open."""
        s = self.session
        if s is None or self.closed:
            return False
        await s.send_realtime_input(
            audio=types.Blob(mime_type="audio/pcm;rate=16000", data=raw))
        self._audio_since_start += len(raw)
        return True

    async def send_activity(self, state: str) -> bool:
        """Explicit speech boundary from the browser gate ("start" or "end")."""
        s = self.session
        if s is None or self.closed:
            return False
        if state == "start":
            self._audio_since_start = 0
            await s.send_realtime_input(activity_start=types.ActivityStart())
            bus.emit("activity", {"state": "start"}, session=self.session_id)
        elif state == "end":
            if self._audio_since_start == 0:
                # a turn without audio makes the server close the session (1007)
                return False
            await s.send_realtime_input(activity_end=types.ActivityEnd())
            self.turn_end_ts = time.time()
            self._awaiting_first_audio = True
            bus.emit("activity", {"state": "end"}, session=self.session_id)
        else:
            return False
        return True

    async def send_text(self, text: str) -> bool:
        """Typed question (used by tests and the text box)."""
        s = self.session
        if s is None or self.closed:
            return False
        await s.send_client_content(
            turns=types.Content(role="user", parts=[types.Part(text=text)]),
            turn_complete=True)
        self.guard.note_user_turn(text)
        bus.emit("user_said", {"text": text, "typed": True}, session=self.session_id)
        self.turn_end_ts = time.time()
        self._awaiting_first_audio = True
        return True

    # ---------- server messages ----------

    def _emit(self, type_, payload=None):
        self.out_q.put_nowait({"type": type_, "payload": payload or {}})

    def _since_turn_end(self):
        if self.turn_end_ts is None:
            return None
        return round((time.time() - self.turn_end_ts) * 1000)

    def _stamp_first_audio(self):
        if not self._awaiting_first_audio or self.turn_end_ts is None:
            return
        ms = self._since_turn_end()
        stats.record_first_audio(ms)
        bus.emit("latency", {"first_audio_ms": ms}, session=self.session_id)
        self._emit("latency", {"first_audio_ms": ms})
        self._awaiting_first_audio = False

    def _looks_like_echo(self, text) -> bool:
        """True when the 'user' transcript is mostly Sahayak's own last words."""
        mine = _words(self.recent_model_text)
        theirs = _words(text)
        if len(theirs) < 4 or not mine:
            return False
        return len(theirs & mine) / len(theirs) >= 0.75

    def _add_usage(self, um):
        self.usage["prompt"] += um.prompt_token_count or 0
        self.usage["response"] += um.response_token_count or 0
        self.usage["total"] += um.total_token_count or 0
        for d in um.response_tokens_details or []:
            if d.modality == types.MediaModality.AUDIO:
                self.usage["audio_out"] += d.token_count or 0
            elif d.modality == types.MediaModality.TEXT:
                self.usage["text_out"] += d.token_count or 0

    def _process(self, msg) -> bool:
        """Handle one server message. Returns True when the socket should rotate now."""
        if msg.setup_complete is not None:
            bus.emit("setup_complete", {"session": msg.setup_complete.session_id},
                     session=self.session_id)

        if msg.session_resumption_update is not None:
            u = msg.session_resumption_update
            # keep the last valid handle: the server sends empty ones mid-turn
            if u.resumable and u.new_handle:
                self.resumption_handle = u.new_handle

        if msg.go_away is not None:
            left = float(msg.go_away.time_left or 60)
            self._go_away = {"at": time.time(), "left": left}
            self._schedule_rotate(left)
            bus.emit("go_away", {"seconds_left": round(left)}, session=self.session_id)
            self._emit("go_away", {"seconds_left": round(left)})

        if msg.tool_call_cancellation is not None:
            ids = list(msg.tool_call_cancellation.ids or [])
            self._cancelled.update(ids)
            self._emit("tool_cancelled", {"ids": ids})

        if msg.usage_metadata is not None:
            self._add_usage(msg.usage_metadata)
            stats.add_tokens(self.usage["total"] - self._usage_counted)
            self._usage_counted = self.usage["total"]

        if msg.tool_call is not None:
            # run in its own task: incoming messages (like a cancellation or
            # barge-in) keep flowing while the tool works
            self._spawn(self._run_tool_calls(msg.tool_call))

        sc = msg.server_content
        if sc is not None:
            if sc.interrupted:
                stats.record_barge_in()
                bus.emit("barge_in", {"since_turn_end_ms": self._since_turn_end()},
                         session=self.session_id)
                self._emit("interrupted")
                self._audio_turn = False
                self.recent_model_text = (self.recent_model_text + " " +
                                          " ".join(self._model_text))[-600:]
                self._model_text.clear()
                self._final_sent = False
                self._awaiting_first_audio = False

            it = sc.input_transcription
            if it is not None and it.text:
                text = it.text.strip()
                self.guard.note_user_turn(text)
                echo = self._looks_like_echo(text)
                if echo:
                    stats.echoes += 1
                    bus.emit("echo_detected", {"text": text[:120]}, session=self.session_id)
                bus.emit("user_said", {"text": text, "echo": echo}, session=self.session_id)
                self._emit("user_transcript", {"text": text, "echo": echo})

            iit = sc.interim_input_transcription
            if iit is not None and iit.text:
                self._emit("user_transcript_partial", {"text": iit.text})

            ot = sc.output_transcription
            if ot is not None and ot.text:
                self._model_text.append(ot.text)
                # keep what Sahayak is saying right now, for the echo check
                self.recent_model_text = (self.recent_model_text + ot.text)[-600:]
                self._emit("model_transcript_partial", {"text": ot.text})
            if ot is not None and ot.finished and not self._final_sent:
                full = "".join(self._model_text).strip()
                self._final_sent = True
                self._model_text.clear()
                if full:
                    self.recent_model_text = (self.recent_model_text + " " + full)[-600:]
                    self._emit("model_transcript", {"text": full})

            if sc.model_turn is not None:
                for part in sc.model_turn.parts or []:
                    data = part.inline_data
                    if data is not None and data.data:
                        if not self._audio_turn:
                            self._audio_turn = True
                            self._emit("audio_start", {"rate": 24000, "format": "pcm16"})
                        self._stamp_first_audio()
                        self.out_q.put_nowait(("pcm", data.data))
                    elif part.text:
                        self._emit("text", {"text": part.text})

            if sc.turn_complete:
                full = "".join(self._model_text).strip()
                self._model_text.clear()
                if full and not self._final_sent:
                    self.recent_model_text = (self.recent_model_text + " " + full)[-600:]
                    self._emit("model_transcript", {"text": full})
                self._final_sent = False
                self._awaiting_first_audio = False
                self._audio_turn = False
                self.blocked_writes = self.guard.blocked
                bus.emit("turn_complete",
                         {"reason": sc.turn_complete_reason, "tokens": self.usage["total"],
                          "turn_end_to_now_ms": self._since_turn_end()},
                         session=self.session_id)
                self._emit("turn_complete", {"reason": sc.turn_complete_reason,
                                             "usage": dict(self.usage)})
                if self._go_away is not None:
                    return True   # rotate between turns
        return False

    async def _run_tool_calls(self, tool_call):
        responses = []
        for fc in tool_call.function_calls or []:
            if fc.id in self._cancelled:
                continue
            self._emit("tool_call", {"name": fc.name, "args": fc.args or {},
                                     "since_turn_end_ms": self._since_turn_end()})
            t_tool = time.time()
            try:
                result = await tools.execute(fc.name, fc.args or {},
                                             session_id=self.session_id, guard=self.guard)
            except Exception as e:
                result = {"status": "invalid_argument", "retryable": True,
                          "message": f"the tool failed: {e}"[:200]}
            if fc.id in self._cancelled:
                continue   # the server dropped this call: do not answer it
            responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response=result))
            self._emit("tool_result", {"name": fc.name, "status": result.get("status"),
                                       "ms": round((time.time() - t_tool) * 1000),
                                       "since_turn_end_ms": self._since_turn_end()})
            # show what the agent used: sources for a search, a card for an action
            if fc.name == "search_knowledge" and result.get("results"):
                self._emit("citations",
                           {"results": [{"doc_id": r["doc_id"], "title": r["title"],
                                         "section": r["section"]} for r in result["results"]]})
            elif fc.name not in ("search_knowledge", "list_work_orders"):
                self._emit("action", {"tool": fc.name, "args": fc.args or {}, "result": result,
                                      "held": result.get("status") == "confirmation_required"})
        if responses and self.session is not None and not self.closed:
            try:
                await self.session.send_tool_response(function_responses=responses)
            except Exception as e:
                bus.emit("tool_response_failed", {"error": str(e)[:160]},
                         session=self.session_id)
