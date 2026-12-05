# Deploy Sahayak to Cloud Run

Two safe paths. Both use YOUR hackathon Google account. Neither touches any gcloud
configuration that already exists on your machine, because we create a separate named
configuration first.

## Path A: deploy from this machine (separate gcloud config)

gcloud supports multiple named configurations side by side. The client configs on this
machine stay untouched; we just add one new config for the hackathon.

```bash
# 1. create an isolated configuration for the hackathon
gcloud config configurations create hack2skill
gcloud auth login                      # sign in with YOUR hackathon Google account
gcloud config set project YOUR_PROJECT_ID
gcloud auth application-default login  # browser opens again, same account

# 2. enable what Cloud Run needs (one time, about a minute)
gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
  aiplatform.googleapis.com artifactregistry.googleapis.com

# 3. deploy from the repo root (Dockerfile is picked up automatically)
cd sahayak
gcloud run deploy sahayak \
  --source . \
  --region asia-south1 \
  --allow-unauthenticated \
  --set-env-vars GOOGLE_GENAI_USE_VERTEXAI=true,GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID,GOOGLE_CLOUD_LOCATION=us-central1,LIVE_MODEL=gemini-live-2.5-flash-preview,VOICE_NAME=Aoede
```

To go back to your other configurations later: `gcloud config configurations list` then
`gcloud config configurations activate <name>`.

## Path B: deploy from your laptop

Same commands, run in the cloned repo folder on your laptop. Useful if you prefer to
keep this machine clean.

## Grant Vertex AI access to the service account

The Cloud Run service account needs Vertex AI permissions for the Live API and embeddings:

```bash
gcloud projects add-iam-policy-binding YOUR_PROJECT_ID \
  --member="serviceAccount:$(gcloud projects describe YOUR_PROJECT_ID \
    --format='value(projectNumber)')-compute@developer.gserviceaccount.com" \
  --role="roles/aiplatform.user"
```

## First deploy checklist

1. Open the printed URL. Voice UI loads, dot turns green after you press Start mic.
2. If connect fails, check the error chip in the feed: it names the missing setting.
3. Run the probe from Cloud Shell to confirm the live model name in your region:
   `python3 scripts/probe_models.py` with the same env vars.
4. Update LIVE_MODEL from the probe result and redeploy (step 3 of Path A).

## Costs

The Live API (audio in and audio out), embeddings and Cloud Run are all covered by the
hackathon credits. A demo day of testing costs a few dollars at most.
