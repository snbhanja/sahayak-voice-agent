# Google Cloud setup from zero (every step, with comments)

This is the complete setup for Sahayak on Google Cloud, in the order we ran
it. Every command goes in **Cloud Shell** (shell.cloud.google.com), never on
your laptop. The deploy part is in deploy_cloudrun.md, this file is everything
before and around it.

## 0. What you need before starting

- A Google account signed in to console.cloud.google.com.
- Cloud credits redeemed: the hackathon email has a redemption link
  (`console.cloud.google.com/billing/redeem/...`). Redeeming attaches
  the credit to a billing account, for example "My Billing Account 1".
  Billing stays at zero until the credit is used up.

## 1. Create the project and attach billing

The console way (what we did):

1. console.cloud.google.com > project dropdown > **New project**.
   Name it, for example `sahayak-hack-123`. A project id is generated too.
2. Billing > **Link a billing account** > pick the billing account that holds
   the credits. Without billing, most APIs refuse to turn on.

The same thing from Cloud Shell, if you prefer commands:

```bash
gcloud projects create sahayak-hack-123     # make the project
gcloud billing projects link sahayak-hack-123 \
  --billing-account=YOUR-BILLING-ACCOUNT-ID # attach the credits account
gcloud config set project sahayak-hack-123  # make it the default for every later command
```

Find the billing account id with `gcloud billing accounts list`.

## 2. Turn on the APIs (one time)

```bash
gcloud services enable run.googleapis.com cloudbuild.googleapis.com aiplatform.googleapis.com
```

What each one is for:

| API | Why Sahayak needs it |
|---|---|
| `run.googleapis.com` | Cloud Run itself, hosting the app. |
| `cloudbuild.googleapis.com` | `gcloud run deploy --source .` builds the Docker image with it. |
| `aiplatform.googleapis.com` | The Gemini Live API and embeddings on Vertex AI. This is the main one. |

Logging, Monitoring and Error Reporting need no setup: they are always on for
Cloud Run services.

If a command says "API not enabled", the error names the exact API. Turn that
one on too with `gcloud services enable NAME`.

## 3. Sign in path A: Vertex AI (recommended, this is what we use)

On Cloud Run the app does not need any key: it uses the service account that
Cloud Run attaches to the service automatically.

```bash
# one time: let the default compute service account call Vertex AI
PROJECT_NUMBER=$(gcloud projects describe sahayak-hack-123 --format='value(projectNumber)')
gcloud projects add-iam-policy-binding sahayak-hack-123 \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/aiplatform.user"
```

`roles/aiplatform.user` is enough for the Live API and embeddings, nothing
wider. If the app later says "live connect failed", it is almost always this
role missing.

For **local testing on a laptop** (not needed on Cloud Run), make a key file:

```bash
# a separate account for the app, not your own login
gcloud iam service-accounts create sahayak-dev --display-name="Sahayak dev"
gcloud projects add-iam-policy-binding sahayak-hack-123 \
  --member="serviceAccount:sahayak-dev@sahayak-hack-123.iam.gserviceaccount.com" \
  --role="roles/aiplatform.user"
# a JSON key for it. Keep the file OUTSIDE the project folder, never in git.
gcloud iam service-accounts keys create ~/sahayak-key.json \
  --iam-account=sahayak-dev@sahayak-hack-123.iam.gserviceaccount.com
```

Then on the laptop `.env` points at it:

```
GOOGLE_GENAI_USE_VERTEXAI=true
GOOGLE_CLOUD_PROJECT=sahayak-hack-123
GOOGLE_CLOUD_LOCATION=asia-south1
GOOGLE_APPLICATION_CREDENTIALS=/home/YOU/sahayak-key.json
```

## 4. Sign in path B: AI Studio API key (we did not stay on this path)

An API key from aistudio.google.com/apikey also works with the SDK
(`GEMINI_API_KEY=...`, `GOOGLE_GENAI_USE_VERTEXAI=false`). We tried it first.
Two reasons we moved to Vertex AI:

- Our key returned `402 prepayment credits are depleted`: the AI Studio key
  did not bill to the hackathon Google Cloud credits.
- Some models we wanted were only on Vertex AI.

Keep the path B code in the app for judges who want to try without a Google
Cloud project, but Vertex AI is the working default.

## 5. Deploy to Cloud Run

See deploy_cloudrun.md for the full commands and what every flag means.
The short version, from the repo folder:

```bash
git clone https://github.com/snbhanja/sahayak-voice-agent.git
cd sahayak-voice-agent
gcloud run deploy sahayak --source . --region asia-south1 \
  --allow-unauthenticated --timeout 3600 \
  --set-env-vars GOOGLE_GENAI_USE_VERTEXAI=true,GOOGLE_CLOUD_PROJECT=sahayak-hack-123,GOOGLE_CLOUD_LOCATION=asia-south1,LIVE_MODEL=gemini-3.8-live
```

## 6. Check that it works

```bash
curl https://YOUR-RUN-URL/api/health          # {"ok":true}
curl https://YOUR-RUN-URL/api/state           # "location": "asia-south1", "auth_mode": "vertexai"
gcloud run services logs read sahayak --region asia-south1 --limit 50
```

Then open the URL on a phone with earbuds and ask:
"Line 3 par E-217 error aa gaya, kya karna hai?"

## 7. Things we learned the hard way (save yourself the time)

- **Region:** `GOOGLE_CLOUD_LOCATION=asia-south1` (Mumbai). The value
  `global` is rejected for the Live API. Mumbai answered about twice as fast
  as us-central1 from India.
- **Models:** `gemini-3.8-live` is the Live model on Vertex AI.
  `gemini-4-live` exists only on the Gemini Developer API (Vertex returns
  "1008 not found"). Embeddings: use `gemini-embedding-001`, the newer
  `gemini-embedding-2` is not on Vertex.
- **General text models** (`gemini-3.8-flash` and friends) returned 404 in our
  project even with everything enabled. The Live API worked. If you see this,
  stay on Live, the app only needs Live plus embeddings.
- **WebSockets:** never enable HTTP/2 end to end on the Cloud Run service.
  Set `--timeout 3600`, the 5 minute default would cut voice sessions.
- **Keys:** a service account key file must stay outside the repo. This repo
  never contains `.env`, `keys/` or any key file (check `.gitignore` and
  `.gcloudignore`).
