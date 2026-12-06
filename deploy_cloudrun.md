# Deploy Sahayak to Cloud Run

Everything runs in **Google Cloud Shell**, so nothing on your laptop is touched.
Cloud Shell already has the gcloud tool and is signed in with your hackathon
Google account. New project, billing and APIs are documented in
[gcp-setup.md](gcp-setup.md).

## 0. Get the code into Cloud Shell

```bash
git clone https://github.com/snbhanja/sahayak-voice-agent.git
cd sahayak-voice-agent
```

No GitHub access from Cloud Shell? Click the three-dot menu, choose
**Upload**, pick the project folder, then `cd sahayak-voice-agent`.

## 1. Select the project and enable the APIs (one time)

```bash
gcloud config set project sahayak-hack-123
gcloud services enable run.googleapis.com cloudbuild.googleapis.com aiplatform.googleapis.com
```

## 2. Let the Cloud Run service account use Vertex AI (one time)

On Cloud Run the app signs in with the project's default compute service
account. It needs the Vertex AI user role for the Live API and embeddings.

```bash
PROJECT_NUMBER=$(gcloud projects describe sahayak-hack-123 --format='value(projectNumber)')
gcloud projects add-iam-policy-binding sahayak-hack-123 \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/aiplatform.user"
```

## 3. Deploy

Run this from the repo folder (where the Dockerfile is):

```bash
gcloud run deploy sahayak \
  --source . \
  --region asia-south1 \
  --allow-unauthenticated \
  --timeout 3600 \
  --max-instances 3 \
  --set-env-vars GOOGLE_GENAI_USE_VERTEXAI=true,GOOGLE_CLOUD_PROJECT=sahayak-hack-123,GOOGLE_CLOUD_LOCATION=asia-south1,LIVE_MODEL=gemini-3.8-live
```

The first lines must say **"Building using Dockerfile"**. If they say
"Building using Buildpacks", you are not in the repo folder: run `ls` (you
must see `Dockerfile`, `requirements.txt`, `app`, `static`), `cd` into the
cloned folder and deploy again. If the build still fails, read the error:

```bash
gcloud builds log BUILD-ID --region asia-south1 | tail -n 40
```

(The build id is in the error message. The "Artifact Registry repository
will be created" question on the first deploy: answer Y, it is normal.)

What each setting is for:

| Setting | Why |
|---|---|
| `--region asia-south1` | Mumbai. Close to users in India, and it serves gemini-3.8-live. We measured about half the delay of us-central1. |
| `--timeout 3600` | A voice session is one open WebSocket request. The default timeout is 5 minutes, which would cut a call. 3600 seconds is the maximum. |
| `--allow-unauthenticated` | Judges can open the link without signing in. |
| `--max-instances 3` | Keeps costs inside the hackathon credits. One instance serves many sessions. |
| env `GOOGLE_CLOUD_LOCATION=asia-south1` | The Live API must use a regional endpoint, never "global". |

Do not switch on HTTP/2 end to end for this service. It breaks WebSockets.

## 4. Check it

1. Open the printed URL. Press **Start mic** and ask: "Line 3 par E-217 error aa
   gaya, kya karna hai?"
2. `https://YOUR-URL/api/state` must show `"location": "asia-south1"`.
3. Logs: `gcloud run services logs read sahayak --region asia-south1 --limit 50`

## 5. Update after a change

```bash
git pull            # or upload again
gcloud run deploy sahayak --source . --region asia-south1   # settings are remembered
```

## Notes

- The project, billing, APIs and service account setup are in
  [gcp-setup.md](gcp-setup.md).

- No API key and no service account key are used on Cloud Run. The `.env` file
  and the key file are never uploaded (see `.gcloudignore`).
- The mock CMMS and the search cache live in the container's memory, so they
  reset when Cloud Run restarts the instance. That is fine for the demo.
- If the page shows "live connect failed", run step 2 again. It is almost
  always the missing Vertex AI role.
