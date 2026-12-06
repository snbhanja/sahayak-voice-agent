"""FastAPI server: voice WebSocket relay + static UI + dashboard API.

Browser -> server:   binary WebSocket frames are raw 16 kHz PCM16 mono mic
                     audio; text frames are JSON control messages.
Server -> browser:   binary frames are raw 24 kHz PCM16 Sahayak audio;
                     text frames are JSON events (transcripts, tool calls, ...).
"""
import asyncio
import base64
import json
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import cmms, config, rag
from .live import LiveAgent
from .state import bus, stats

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

# close a voice socket if the browser goes silent this long (client pings
# every 10 s; mobile networks die silently without TCP FIN, so without this
# the server holds zombie Gemini sessions open forever)
WS_IDLE_TIMEOUT_S = 30

# live sessions by id, so a reset can reach every open voice screen
AGENTS: dict[str, LiveAgent] = {}


@asynccontextmanager
async def lifespan(app):
    cmms.init_db()
    rag.reload()
    # embed the corpus now, so the first spoken question does not wait for it
    task = asyncio.create_task(rag.warmup())
    yield
    task.cancel()


app = FastAPI(title="Sahayak", lifespan=lifespan)


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/dashboard")
async def dashboard():
    return FileResponse(STATIC_DIR / "dashboard.html")


@app.get("/api/state")
async def api_state(events: int = 40):
    """Everything the ops dashboard polls. events: how many feed items to return."""
    return {
        "cmms": cmms.get_state(),
        "stats": stats.as_dict(),
        "events": bus.recent(max(40, min(500, events))),
        "corpus": rag.corpus_list(),
        "model": config.LIVE_MODEL,
        "location": config.VERTEX_LOCATION,
        "auth_mode": "vertexai" if config.USE_VERTEXAI else "api-key",
    }


@app.post("/api/work_orders/{wo_id}/resolve")
async def api_resolve(wo_id: str):
    result = cmms.resolve_work_order(wo_id, note="resolved from dashboard")
    bus.emit("work_order", result)
    return JSONResponse(result)


@app.post("/api/escalations/{esc_id}/ack")
async def api_ack(esc_id: str):
    return JSONResponse(cmms.resolve_escalation(esc_id))


@app.post("/api/reset")
async def api_reset():
    """Back to a clean demo: empty mock CMMS, zero counters, empty event feed.
    Every open voice screen clears its chat and its numbers too."""
    removed = cmms.reset()
    stats.reset()
    bus.clear()
    bus.emit("reset", removed)
    for agent in list(AGENTS.values()):
        agent.out_q.put_nowait({"type": "reset", "payload": removed})
    return JSONResponse({"ok": True, "removed": removed, "stats": stats.as_dict()})


@app.get("/api/health")
async def health():
    return {"ok": True}


@app.websocket("/ws")
async def voice_ws(ws: WebSocket):
    """Relay between the browser and one Gemini Live session."""
    await ws.accept()
    session_id = uuid.uuid4().hex[:8]
    agent = LiveAgent(session_id)
    frames = {"n": 0, "bytes": 0, "t0": time.time()}

    async def safe_send(obj) -> bool:
        try:
            if isinstance(obj, tuple):          # ("pcm", bytes) -> binary frame
                await ws.send_bytes(obj[1])
            else:
                await ws.send_json(obj)
            return True
        except Exception:
            return False

    async def send_status(state, message):
        await safe_send({"type": "status", "payload": {"state": state, "message": message}})

    await send_status("connecting", "connecting to Gemini, wait for ready")
    try:
        await agent.connect()
    except Exception as e:
        await safe_send({"type": "error",
                         "payload": {"message": f"live connect failed: {e}",
                                     "hint": "check the Vertex settings or GEMINI_API_KEY"}})
        try:
            await ws.close()
        except Exception:
            pass
        return

    AGENTS[session_id] = agent

    async def pump_out():
        """Push agent events (audio, transcripts, tool calls) to the browser."""
        while not agent.closed:
            item = await agent.out_q.get()
            if not await safe_send(item):
                return  # socket gone, stop pumping

    async def on_audio(raw: bytes):
        frames["n"] += 1
        frames["bytes"] += len(raw)
        if frames["n"] % 100 == 0:  # about every 2 s, proof that audio flows
            secs = frames["bytes"] / 2 / 16000
            bus.emit("audio_frames",
                     {"frames": frames["n"], "seconds": round(secs, 1),
                      "kbps": round(frames["bytes"] * 8 / 1000 /
                                    max(0.001, time.time() - frames["t0"]), 1)},
                     session=session_id)
        await agent.send_audio(raw)

    async def handle_control(msg: dict):
        mtype = msg.get("type")
        if mtype == "activity":
            await agent.send_activity(msg.get("state", ""))
        elif mtype == "text":
            if msg.get("text"):
                await agent.send_text(str(msg["text"])[:500])
        elif mtype == "audio" and msg.get("data"):
            await on_audio(base64.b64decode(msg["data"]))   # legacy base64 path
        elif mtype == "ping":
            await safe_send({"type": "pong"})

    last_seen = {"t": time.time()}

    async def watchdog():
        """Close the socket if the browser goes silent (mobile black holes)."""
        while True:
            await asyncio.sleep(5)
            if time.time() - last_seen["t"] > WS_IDLE_TIMEOUT_S:
                bus.emit("watchdog_close",
                         {"idle_s": round(time.time() - last_seen["t"], 1)},
                         session=session_id)
                try:
                    await ws.close()
                except Exception:
                    pass
                return

    async def read_in():
        """Browser frames in. Binary = mic PCM. Text = JSON control message."""
        while True:
            m = await ws.receive()
            if m["type"] == "websocket.disconnect":
                break
            last_seen["t"] = time.time()
            data = m.get("bytes")
            if data:
                await on_audio(data)
            elif m.get("text"):
                try:
                    await handle_control(json.loads(m["text"]))
                except Exception as e:
                    await safe_send({"type": "error",
                                     "payload": {"message": f"bad control message: {e}"}})

    if not await safe_send({"type": "session_ready",
                            "payload": {"model": agent.model_used,
                                        "voice": config.VOICE_NAME,
                                        "location": config.VERTEX_LOCATION,
                                        "session": session_id}}):
        await agent.close()  # browser gone during connect, no leak
        AGENTS.pop(session_id, None)
        return

    pump_task = asyncio.create_task(pump_out())
    receive_task = asyncio.create_task(agent.run())
    watchdog_task = asyncio.create_task(watchdog())
    try:
        await read_in()
    except Exception:
        pass  # normal disconnect, or flaky network drop
    finally:
        pump_task.cancel()
        receive_task.cancel()
        watchdog_task.cancel()
        bus.emit("audio_summary",
                 {"frames": frames["n"], "bytes": frames["bytes"],
                  "seconds": round(frames["bytes"] / 2 / 16000, 1)},
                 session=session_id)
        await agent.close()
        bus.emit("session_ended", {"tokens": agent.usage["total"],
                                   "reconnects": agent.reconnects},
                 session=session_id)
        AGENTS.pop(session_id, None)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, reload=False)
