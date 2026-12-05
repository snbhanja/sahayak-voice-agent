"""Configuration loaded from environment / .env file."""
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

BASE_DIR = Path(__file__).resolve().parent
CORPUS_DIR = Path(os.getenv("CORPUS_DIR", BASE_DIR / "corpus"))
DATA_DIR = Path(os.getenv("DATA_DIR", BASE_DIR.parent / "data"))
DB_PATH = Path(os.getenv("SAHAYAK_DB", DATA_DIR / "sahayak.db"))


def _bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


# --- Gemini auth ---
# Vertex AI mode (recommended on Cloud Run, uses hackathon credits).
USE_VERTEXAI = _bool("GOOGLE_GENAI_USE_VERTEXAI")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
VERTEX_PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()
VERTEX_LOCATION = os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1")

# --- Live model ---
LIVE_MODEL = os.getenv("LIVE_MODEL", "gemini-3.8-live").strip()
LIVE_MODEL_CANDIDATES = [
    m.strip()
    for m in os.getenv(
        "LIVE_MODEL_CANDIDATES",
        "gemini-3.8-live,"
        "gemini-live-2.5-flash-native-audio,"
        "gemini-live-2.5-flash,"
        "gemini-2.0-flash-live-001",
    ).split(",")
    if m.strip()
]
VOICE_NAME = os.getenv("VOICE_NAME", "Aoede")

# --- Embeddings for retrieval (falls back to keyword search if unavailable) ---
EMBED_MODEL = os.getenv("EMBED_MODEL", "gemini-embedding-001")

# --- Runtime ---
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8080"))
TOP_K = int(os.getenv("TOP_K", "3"))


def _load_vertex_credentials():
    """Explicit service-account credentials from GOOGLE_APPLICATION_CREDENTIALS.

    Passing credentials explicitly avoids the SDK's own credential resolution,
    which fails with invalid_grant on some service account keys. Returns None on
    Cloud Run where the attached service account (ADC) is already correct.
    """
    path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if path and os.path.exists(path):
        import google.auth

        creds, _ = google.auth.load_credentials_from_file(
            path, scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        return creds
    return None


def make_client():
    """Create a google-genai client based on the auth mode."""
    from google import genai

    if USE_VERTEXAI:
        if not VERTEX_PROJECT:
            raise RuntimeError(
                "Vertex AI mode needs GOOGLE_CLOUD_PROJECT. "
                "Set it in the environment or use GEMINI_API_KEY instead."
            )
        return genai.Client(
            vertexai=True,
            project=VERTEX_PROJECT,
            location=VERTEX_LOCATION,
            credentials=_load_vertex_credentials(),
        )
    if GEMINI_API_KEY:
        return genai.Client(api_key=GEMINI_API_KEY)
    raise RuntimeError(
        "No auth: set GEMINI_API_KEY for local testing or "
        "GOOGLE_GENAI_USE_VERTEXAI=true with GOOGLE_CLOUD_PROJECT for Google Cloud."
    )


def make_embed_client():
    """Embeddings may need a different region on Vertex AI."""
    from google import genai

    if USE_VERTEXAI:
        return genai.Client(
            vertexai=True,
            project=VERTEX_PROJECT,
            location="us-central1",
            credentials=_load_vertex_credentials(),
        )
    return make_client()
