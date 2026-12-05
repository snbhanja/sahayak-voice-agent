# Sahayak

Hands-free plant floor voice agent built on the **Gemini Live API** (native audio-to-audio)
for the Build with Google Gemini hackathon, Track 1: Voice-Powered Enterprise Knowledge
and Decision Agent. Team voiceForge.

A technician next to a stopped machine speaks in Hinglish, Hindi, Tamil or English. Sahayak
retrieves the right SOP across languages, answers in the technician's language with the
source cited aloud, and closes the loop: checks spare stock, logs the fault, creates work
orders in the mock CMMS, escalates to a senior engineer when needed, and captures spoken
fixes back into the knowledge base.

## What makes it an agent, not a chatbot

- Native audio-to-audio session, no STT then TTS chaining: sub-second turn taking and
  real barge-in (mid-sentence interruptions) out of the box
- 7 tools via function calling: search_knowledge, check_inventory, log_fault,
  create_work_order, resolve_work_order, escalate_to_engineer, save_kb_entry
- Spoken read-back confirmation before every write action
- Human-in-the-loop escalation, visible on the ops dashboard
- MTTR tracking: fault logged to work order resolved, per case and average

## Repo layout

```
app/            FastAPI backend
  main.py       WebSocket relay + REST API
  live.py       Gemini Live session wrapper, latency + barge-in tracking
  tools.py      tool schemas and executors
  rag.py        hybrid retrieval: multilingual embeddings + keyword fallback
  cmms.py       mock CMMS: faults, work orders, inventory, escalations, KB, MTTR
  corpus/       11 SOP / ticket / wiki documents in English, Hindi and Tamil
static/         voice UI (index) + ops dashboard, vanilla JS
scripts/        probe_models.py: finds the live model that works with your auth
```

## Run locally

```bash
python3 -m venv .venv            # isolated env: latest SDKs, no conflicts with other projects
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # add your GEMINI_API_KEY from aistudio.google.com/apikey
python scripts/probe_models.py    # confirms auth + model, tells you what to set
uvicorn app.main:app --port 8080
```

Open http://localhost:8080 (voice UI) and http://localhost:8080/dashboard (ops view).
Use headphones or a quiet room; the "Plant noise" button adds brown noise for testing.

## Deploy to Cloud Run (recommended for the submitted link)

See deploy_cloudrun.md. On Cloud Run set Vertex AI mode so the app runs on your Google
Cloud credits with no API key in the environment:

```
GOOGLE_GENAI_USE_VERTEXAI=true
GOOGLE_CLOUD_PROJECT=<your-project-id>
GOOGLE_CLOUD_LOCATION=us-central1
LIVE_MODEL=<from probe_models.py>
```

## Demo requirements mapping (Track 1)

| Track requirement | Where in the demo |
|---|---|
| Live voice, natural turn taking, one interruption | barge-in moment: "nahi nahi, Line 3..." while the agent is answering |
| Non-English or code-switched speech, with noise | full Hinglish conversation, Tamil line via TTS playback, plant noise toggle |
| Grounded response | citation chips in UI, source + section spoken aloud |
| One real backend action | fault logged + work order created in mock CMMS, visible on dashboard |
| Visible response latency | HUD on voice UI, latency cards on dashboard |
| Measurable value | MTTR per case + average, median response latency, barge-in count |
| Bonus: spoken KB capture | "this fix should be noted" -> save_kb_entry, appears in corpus |

## Notes

- The mock CMMS is SQLite in `data/`. Swap `app/cmms.py` functions for real CMMS/ERP REST
  calls to go to production; the tool contract stays the same.
- All transcript, tool, latency and barge-in events stream to the ops dashboard, so the
  whole loop is visible live.
