"""Measure how Gemini Live audio chunks arrive (size and spacing).

Run:  .venv313/bin/python scripts/chunk_timing.py
"""
import asyncio
import sys
import time

sys.path.insert(0, ".")


async def main():
    from app import cmms, config, rag
    from app.live import LiveAgent
    from app.state import bus

    cmms.init_db()
    rag.reload()
    await rag.warmup()
    agent = LiveAgent("timing")
    await agent.connect()
    rx = asyncio.create_task(agent.run())
    print(f"model {agent.model_used} @ {config.VERTEX_LOCATION}")
    for q in ["Line 3 pe E-217 error aa gaya hai, kya karna hai?",
              "Hydraulic system mein pressure low dikh raha hai, pehle kya check karun?"]:
        await agent.send_text(q)
        arrivals = []   # (t, bytes)
        t0 = time.time()
        while True:
            item = await asyncio.wait_for(agent.out_q.get(), timeout=40)
            if isinstance(item, tuple):
                arrivals.append((time.time() - t0, len(item[1])))
            elif item["type"] == "turn_complete":
                break
        # the tool call runs in its own task; consume its events
        await asyncio.sleep(0.2)
        while not agent.out_q.empty():
            agent.out_q.get_nowait()
        gaps = [b[0] - a[0] for a, b in zip(arrivals, arrivals[1:])]
        sizes = [n for _, n in arrivals]
        audio_s = sum(sizes) / 48000
        first = arrivals[0][0] if arrivals else -1
        print(f"\nQ: {q}")
        print(f"  chunks={len(arrivals)}  audio={audio_s:.1f}s  first chunk at {first:.2f}s  "
              f"stream span={arrivals[-1][0] - first:.1f}s")
        if gaps:
            gs = sorted(gaps)
            print(f"  gap ms: min {gs[0]*1000:.0f}  median {gs[len(gs)//2]*1000:.0f}  "
                  f"p90 {gs[int(len(gs)*0.9)]*1000:.0f}  max {gs[-1]*1000:.0f}")
            ss = sorted(sizes)
            print(f"  chunk ms: min {ss[0]/48:.0f}  median {ss[len(ss)//2]/48:.0f}  max {ss[-1]/48:.0f}")
        for ev in bus.recent(12):
            if ev["type"] in ("latency", "tool_call", "tool_result", "rag_search"):
                print("  ", ev["type"], ev["payload"])
    rx.cancel()
    await agent.close()


asyncio.run(main())
