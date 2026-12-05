#!/usr/bin/env python3
"""Checks auth and finds which Live API model actually connects.

Run:  python3 scripts/probe_models.py
Tells you the exact model to put in .env as LIVE_MODEL.
"""
import asyncio
import sys
import time

sys.path.insert(0, ".")

from google.genai import types  # noqa: E402


async def main():
    from app import config

    mode = "vertexai" if config.USE_VERTEXAI else "api-key"
    print(f"auth mode: {mode}")
    if config.USE_VERTEXAI:
        print(f"  project={config.VERTEX_PROJECT} location={config.VERTEX_LOCATION}")
    else:
        print(f"  key loaded: {'yes' if config.GEMINI_API_KEY else 'NO'}")
        if not config.GEMINI_API_KEY:
            print("ERROR: set GEMINI_API_KEY in .env first")
            return 1

    try:
        client = config.make_client()
    except Exception as e:
        print("client init FAILED:", e)
        return 1

    # 1) embeddings check (RAG mode)
    try:
        t0 = time.time()
        resp = await client.aio.models.embed_content(
            model=config.EMBED_MODEL,
            contents=["belt tension test", "बेल्ट टेंशन", "பெல்ட் டென்ஷன்"],
            config={"output_dimensionality": 768},
        )
        print(f"embeddings OK ({round((time.time()-t0)*1000)} ms, dims={len(resp.embeddings[0].values)})")
    except Exception as e:
        print("embeddings unavailable, RAG falls back to keyword mode:", str(e)[:150])

    # 2) live model candidates
    candidates = list(dict.fromkeys([config.LIVE_MODEL, *config.LIVE_MODEL_CANDIDATES]))
    cfg = types.LiveConnectConfig(response_modalities=["AUDIO"])
    winner = None
    for model in candidates:
        cm = None
        try:
            t0 = time.time()
            cm = client.aio.live.connect(model=model, config=cfg)
            session = await asyncio.wait_for(cm.__aenter__(), timeout=15)

            async def first_setup():
                async for m in session.receive():
                    if m.setup_complete:
                        return

            try:
                await asyncio.wait_for(first_setup(), timeout=10)
                dt = round((time.time() - t0) * 1000)
                print(f"PASS {model} (connect+setup {dt} ms)")
            except asyncio.TimeoutError:
                print(f"PASS {model} (connected; setup event not seen in 10 s, still usable)")
            await cm.__aexit__(None, None, None)
            winner = winner or model
        except Exception as e:
            print(f"FAIL {model}: {str(e)[:120]}")
            if cm is not None:
                try:
                    await cm.__aexit__(None, None, None)
                except Exception:
                    pass

    if winner:
        print(f"\nRecommended .env line:  LIVE_MODEL={winner}")
        return 0
    print("\nNo model connected. Check auth, quotas and the organizers' Discord for the latest model name.")
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))