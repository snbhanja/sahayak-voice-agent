"""FastAPI server: voice WebSocket relay + static UI + dashboard API."""
import asyncio
import base64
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
    try:
        await agent.connect()
    except Exception as e:
        await ws.send_json({"type": "error",
                            "payload": {"message": f"live connect failed: {e}",
                                        "hint": "check GEMINI_API_KEY or Vertex settings"}})
        await ws.close()
        return

    await ws.send_json({"type": "session_ready",
                        "payload": {"model": agent.model_used,
                                    "voice": config.VOICE_NAME,
                                    "session": session_id}})

    async def pump_out():
        """Push agent events (audio, transcripts, tool calls) to the browser."""
        while not agent.closed:
            item = await agent.out_q.get()
            try:
                await ws.send_json(item)
            except Exception:
                return  # socket gone, stop pumping

    async def read_in():
        """Browser frames in. JSON: {"type":"audio","data":"<b64 pcm16 16k>"}."""
        while True:
            msg = await ws.receive_json()
            if msg.get("type") == "audio" and msg.get("data"):
                raw = base64.b64decode(msg["data"])
                await agent.send_audio(raw)
            elif msg.get("type") == "ping":
                await ws.send_json({"type": "pong"})

    pump_task = asyncio.create_task(pump_out())
    receive_task = asyncio.create_task(agent.receive_loop())
    try:
        await read_in()
    except WebSocketDisconnect:
        pass
    finally:
        pump_task.cancel()
        receive_task.cancel()
        await agent.close()
        bus.emit("session_ended", {}, session=session_id)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, reload=False)
