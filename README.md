# Sahayak

Hands-free plant floor voice agent built on the **Gemini Live API** for the
Build with Google Gemini hackathon, Track 1: Voice-Powered Enterprise Knowledge
and Decision Agent. Team voiceForge.

A technician next to a stopped machine speaks in Hinglish, Hindi, Tamil or
English. Sahayak finds the right SOP across languages, answers aloud in the
technician's language with the source cited, and closes the loop: checks spare
stock, logs the fault, creates and closes work orders in a mock CMMS, escalates
to a senior engineer, and saves spoken fixes back into the knowledge base.

## How it works

```
phone mic (AudioWorklet, 16 kHz) --binary WebSocket--> FastAPI relay
                                                    --> Gemini Live API (gemini-3.8-live, Vertex AI, Mumbai)
phone speaker (24 kHz, jitter buffer) <--binary---- FastAPI relay <--
                                                         |
                                              tools: knowledge search, stock, CMMS, escalation
```

The browser decides where speech starts and stops (an echo-aware gate) and
signals it to the model. The server keeps one Live session per browser tab,
reconnects it if the link drops, runs the tools, and measures the time from the
end of the technician's sentence to Sahayak's first sound.

## What makes it an agent, not a chatbot

- Native audio-to-audio session: no speech-to-text plus text-to-speech chain.
  Answers start in about 1 second after the technician stops speaking.
- Real barge-in: talking over Sahayak stops her mid-sentence and she answers
  the new question. Measured in the automated browser test: about 1.5 s.
- 9 tools through function calling: search_knowledge, check_inventory,
  list_work_orders, propose_action, log_fault, create_work_order,
  resolve_work_order, escalate_to_engineer, save_kb_entry.
- **No write without a clear yes.** For every action that changes records the
  agent must first register the exact details, read them back, and only then
  run the action, and only with the same details. The server blocks it
  otherwise (app/guard.py).
- Answers only from the knowledge base. If nothing is found, Sahayak says so
  and offers to page a senior engineer. It never invents an error code.
- Works on a phone speaker: the gate learns the level of Sahayak's own voice
  coming back into the mic, so her echo does not interrupt her.
- The ops dashboard shows every transcript, citation, action, latency and
  interruption live, plus MTTR per work order.
- The voice page is a real chat screen: your lines on the right, Sahayak's on
  the left under her picture, the time on every line, a "thinking" sign while
  she works, source and action cards under her answer, and Yes / No buttons on
  a proposed action.

## Following Google's Live API guidance

| Google guidance | Where |
|---|---|
| gemini-3.8-live on Vertex AI, regional endpoint | app/config.py (asia-south1) |
| Newest SDK, google-genai 3.7.0 | requirements.txt |
| Explicit activity signals with START_OF_ACTIVITY_INTERRUPTS | static/vad.js, app/live.py |
| Transparent session resumption, reconnect on go_away | app/live.py |
| Context window compression, custom vocabulary, en-IN voice | app/live.py, app/config.py |
| BLOCKING tools, results with status, retryable, message | app/tools.py |
| Tools run in their own task, cancellations honoured | app/live.py |
| Spoken prose system instruction, retry cap, code-switch triggers | app/live.py |
| AudioWorklet mic, 16 kHz in, 24 kHz out, jitter buffer, stop all sources on interrupt | static/ |
| Latency measured from the end of the user's turn | app/live.py |
| Cloud Run WebSocket timeout 3600 s | deploy_cloudrun.md |

## Repo layout

```
app/
  main.py       WebSocket relay (binary audio both ways) + REST API
  live.py       Gemini Live session: setup, reconnect, tools, latency, usage
  guard.py      approval guard for write actions
  tools.py      tool schemas and executors
  rag.py        retrieval: id lookup, multilingual embeddings, keyword fallback
  cmms.py       mock CMMS: faults, work orders, inventory, escalations, KB, MTTR
  corpus/       11 SOP, ticket and wiki documents in English, Hindi and Tamil
static/
  app.js        voice UI: chat screen, state machine, playback, turn control
  vad.js        echo-aware speech gate (pure logic, unit tested)
  pcm-worklet.js  mic capture worklet
  dashboard.*   ops dashboard
scripts/        dev.sh (local server), e2e_test.py, probe_vertex.py, chunk_timing.py
tests/          unit tests and a headless Chrome test with a fake microphone
```

## Run locally

Needs Python 3.11 or newer (tested on 3.13).

```bash
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # fill in your project
scripts/dev.sh start          # http://127.0.0.1:8080 and /dashboard
```

For Vertex AI on a laptop you need application default credentials
(`gcloud auth application-default login` on your own machine) or a service
account key path in `GOOGLE_APPLICATION_CREDENTIALS`. Keep the key outside the
repo. To use an AI Studio key instead, set `GEMINI_API_KEY` and
`GOOGLE_GENAI_USE_VERTEXAI=false`.

Tip: use earbuds on a phone. Google's own advice for Live API testing.

## Tests

```bash
.venv/bin/python tests/test_server.py     # guard, echo check, search (no network)
node tests/vad_test.js                    # speech gate, 300 randomized echo runs
.venv/bin/python scripts/e2e_test.py      # spoken scenarios against the real model
python3 tests/browser_test.py             # headless Chrome, fake mic, echo, barge-in, chat layout, confirm button, reset
```

## Deploy

New to this Google Cloud project? [gcp-setup.md](gcp-setup.md) has every step
from zero: project, billing, APIs, service account and keys, with comments.

See deploy_cloudrun.md for the Cloud Run deploy. The short version, run in Cloud Shell:

```bash
gcloud run deploy sahayak --source . --region asia-south1 \
  --allow-unauthenticated --timeout 3600 \
  --set-env-vars GOOGLE_GENAI_USE_VERTEXAI=true,GOOGLE_CLOUD_PROJECT=sahayak-hack-123,GOOGLE_CLOUD_LOCATION=asia-south1
```

## Demo script for Track 1

| Track requirement | Where in the demo |
|---|---|
| Live voice, natural turn taking, one interruption | talk over Sahayak: she stops and answers the new question |
| Non-English or code-switched speech, with noise | full Hinglish conversation, Tamil line, plant noise button |
| Grounded response | citation chips in the UI, source and section spoken aloud |
| One real backend action | fault logged and work order created in the CMMS after a spoken yes |
| Visible response latency | HUD on the voice UI, latency cards on the dashboard |
| Measurable value | MTTR per case and average, median latency, interruption count |

## Notes

- **Reset demo data**: the button at the bottom of the voice page, or top right
  of the dashboard, or `POST /api/reset`. It clears all work orders, faults,
  escalations, saved notes, events and counters, and puts stock back to the
  starting values. Every open screen restarts its chat.
- The mock CMMS is SQLite in `data/`. Swap the functions in app/cmms.py for
  real CMMS or ERP calls to go to production. The tool contract stays the same.
- Token usage per session is tracked from the Live API usage metadata and
  shown on the dashboard.
