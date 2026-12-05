"""FastAPI server: voice WebSocket relay + static UI + dashboard API."""
import asyncio
import base64
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import cmms, config, rag
from .live import LiveAgent
from .state import bus, stats

app = FastAPI(title="Sahayak")
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

# close a voice socket if the browser goes silent this long (client pings
# every 10 s; mobile networks die silently without TCP FIN, so without this
# the server holds zombie Gemini sessions open forever)
WS_IDLE_TIMEOUT_S = 30


@app.on_event("startup")
async def startup():
    cmms.init_db()
    rag.reload()
    bus.emit("server_started", {"corpus": len(rag.corpus_list())})


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/dashboard")
async def dashboard():
    return FileResponse(STATIC_DIR / "dashboard.html")


@app.get("/api/state")
async def api_state():
    """Everything the ops dashboard polls."""
    return {
        "cmms": cmms.get_state(),
        "stats": stats.as_dict(),
        "events": bus.recent(40),
        "corpus": rag.corpus_list(),
        "model": config.LIVE_MODEL,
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


@app.get("/api/health")
async def health():
    return {"ok": True}


@app.websocket("/ws")
async def voice_ws(ws: WebSocket):
    """Relay between the browser and one Gemini Live session."""
    await ws.accept()
    session_id = uuid.uuid4().hex[:8]
    agent = LiveAgent(session_id)
    frames = {"n": 0, "bytes": 0}

    async def safe_send(obj) -> bool:
        try:
            await ws.send_json(obj)
            return True
        except Exception:
            return False

    await safe_send({"type": "status",
                     "payload": {"state": "connecting",
                                 "message": "connecting to Gemini, wait for ready"}})
    try:
        await agent.connect()
    except Exception as e:
        await safe_send({"type": "error",
                         "payload": {"message": f"live connect failed: {e}",
                                     "hint": "check GEMINI_API_KEY or Vertex settings"}})
        try:
            await ws.close()
        except Exception:
            pass
        return

    if not await safe_send({"type": "session_ready",
                            "payload": {"model": agent.model_used,
                                        "voice": config.VOICE_NAME,
                                        "session": session_id}}):
        await agent.close()  # browser gone during connect, no leak
        return

    async def pump_out():
        """Push agent events (audio, transcripts, tool calls) to the browser."""
        while not agent.closed:
            item = await agent.out_q.get()
            if not await safe_send(item):
                return  # socket gone, stop pumping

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
        """Browser frames in. JSON: {"type":"audio","data":"<b64 pcm16 16k>"}."""
        while True:
            msg = await ws.receive_json()
            last_seen["t"] = time.time()
            mtype = msg.get("type")
            if mtype == "audio" and msg.get("data"):
                raw = base64.b64decode(msg["data"])
                frames["n"] += 1
                frames["bytes"] += len(raw)
                if frames["n"] % 100 == 0:  # ~6 s of audio, proof audio flows
                    bus.emit("audio_frames",
                             {"frames": frames["n"],
                              "seconds": round(frames["n"] * 64 / 1000, 1)},
                             session=session_id)
                await agent.send_audio(raw)
            elif mtype == "activity":
                await agent.send_activity(msg.get("state", ""))
            elif mtype == "ping":
                await safe_send({"type": "pong"})

    pump_task = asyncio.create_task(pump_out())
    receive_task = asyncio.create_task(agent.receive_loop())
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
                  "seconds": round(frames["n"] * 64 / 1000, 1)},
                 session=session_id)
        await agent.close()
        bus.emit("session_ended", {}, session=session_id)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, reload=False)
