"""Shared runtime state: event bus + demo metrics."""
import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class Stats:
    first_audio_ms: deque = field(default_factory=lambda: deque(maxlen=100))
    tool_ms: deque = field(default_factory=lambda: deque(maxlen=100))
    barge_ins: int = 0
    sessions_started: int = 0
    tokens_total: int = 0        # Live API tokens, all sessions
    writes_held: int = 0         # write actions blocked until the technician says yes
    echoes: int = 0              # Sahayak's own voice heard by the mic
    reconnects: int = 0          # Live sessions restored after a drop

    def record_first_audio(self, ms: float):
        self.first_audio_ms.append(ms)

    def record_tool(self, ms: float):
        self.tool_ms.append(ms)

    def record_barge_in(self):
        self.barge_ins += 1

    def add_tokens(self, n: int):
        self.tokens_total += max(0, int(n or 0))

    def reset(self):
        """Demo data was cleared: start the counters again."""
        self.first_audio_ms.clear()
        self.tool_ms.clear()
        self.barge_ins = 0
        self.sessions_started = 0
        self.tokens_total = 0
        self.writes_held = 0
        self.echoes = 0
        self.reconnects = 0

    def as_dict(self):
        def med(d):
            if not d:
                return None
            s = sorted(d)
            return round(s[len(s) // 2])

        return {
            "first_audio_ms_last": round(self.first_audio_ms[-1]) if self.first_audio_ms else None,
            "first_audio_ms_median": med(self.first_audio_ms),
            "tool_ms_last": round(self.tool_ms[-1]) if self.tool_ms else None,
            "tool_ms_median": med(self.tool_ms),
            "barge_ins": self.barge_ins,
            "sessions_started": self.sessions_started,
            "tokens_total": self.tokens_total,
            "writes_held": self.writes_held,
            "echoes": self.echoes,
            "reconnects": self.reconnects,
        }


class EventBus:
    """Append-only event feed shown live on the ops dashboard."""

    def __init__(self, limit: int = 400):
        self.events: deque = deque(maxlen=limit)

    def emit(self, type_: str, payload=None, session: str = ""):
        self.events.append(
            {"ts": time.time(), "type": type_, "session": session, "payload": payload or {}}
        )

    def recent(self, n: int = 60):
        return list(self.events)[-n:]

    def clear(self):
        self.events.clear()


bus = EventBus()
stats = Stats()
