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
# Asia-south1 (Mumbai) serves gemini-3.8-live and answered about twice as
# fast as us-central1 from India in our tests. Never use "global".
VERTEX_LOCATION = os.getenv("GOOGLE_CLOUD_LOCATION", "asia-south1")

# --- Live model ---
# gemini-3.8-live: GA on Vertex AI, recommended default for voice agents.
# gemini-4-live is documented for the Gemini API only (not found on Vertex).
LIVE_MODEL = os.getenv("LIVE_MODEL", "gemini-3.8-live").strip()
LIVE_MODEL_CANDIDATES = [
    m.strip()
    for m in os.getenv(
        "LIVE_MODEL_CANDIDATES",
        "gemini-live-2.5-flash-native-audio,gemini-live-2.5-flash",
    ).split(",")
    if m.strip()
]
VOICE_NAME = os.getenv("VOICE_NAME", "Aoede")          # female voice
VOICE_LANGUAGE = os.getenv("VOICE_LANGUAGE", "en-IN")  # Indian English base
# Languages the technician may speak, used as hints for the speech recognizer.
# The order matters: with en-IN first, Tamil speech was written down as
# Hinglish and answered in Hinglish. With Tamil first, Tamil stays Tamil and
# Hinglish, Hindi and English still work (measured 2026-12-05).
INPUT_LANGUAGES = [
    m.strip()
    for m in os.getenv("INPUT_LANGUAGES", "ta-IN,hi-IN,en-IN").split(",")
    if m.strip()
]
SESSION_RESUMPTION = _bool("SESSION_RESUMPTION", "true")
MAX_RECONNECTS = int(os.getenv("MAX_RECONNECTS", "3"))

# Domain words the speech recognizer should get right (SOP ids, part ids,
# error codes, plant terms). Kept space-delimited, no glued compounds.
CUSTOM_VOCABULARY = [
    m.strip()
    for m in os.getenv(
        "CUSTOM_VOCABULARY",
        "Sahayak, CMMS, LOTO, Hinglish, work order, senior engineer, "
        "Line 3, conveyor belt, belt tension, tensioner, torque wrench, "
        "hydraulic, relief valve, pressure sensor, induction motor, "
        "coupling, air filter, preventive maintenance, lock out, tag out",
    ).split(",")
    if m.strip()
]

# --- Embeddings for retrieval (falls back to keyword search if unavailable) ---
# gemini-embedding-001 is the newest embedding model available on Vertex AI.
EMBED_MODEL = os.getenv("EMBED_MODEL", "gemini-embedding-001")
EMBED_DIMENSIONS = int(os.getenv("EMBED_DIMENSIONS", "768"))

# --- Runtime ---
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8080"))
TOP_K = int(os.getenv("TOP_K", "3"))


def _load_vertex_credentials():
    """Explicit service-account credentials from GOOGLE_APPLICATION_CREDENTIALS.

    Passing credentials explicitly avoids the SDK's own credential resolution,
    which can pick up unrelated accounts on a developer machine. Returns None
    on Cloud Run where the attached service account (ADC) is already correct.
    """
    path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if path and os.path.exists(path):
        import google.auth

        creds, _ = google.auth.load_credentials_from_file(
            path, scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        return creds
    return None


def _client_kwargs(location: str) -> dict:
    """Client keyword arguments for the configured auth mode."""
    if USE_VERTEXAI:
        if not VERTEX_PROJECT:
            raise RuntimeError(
                "Vertex AI mode needs GOOGLE_CLOUD_PROJECT. "
                "Set it in the environment or use GEMINI_API_KEY instead."
            )
        return {
            "enterprise": True,  # Vertex AI (new name for vertexai=True)
            "project": VERTEX_PROJECT,
            "location": location,
            "credentials": _load_vertex_credentials(),
        }
    if GEMINI_API_KEY:
        # Gemini Developer API: newest models and the Live API need v1beta.
        return {"api_key": GEMINI_API_KEY, "http_options": {"api_version": "v1beta"}}
    raise RuntimeError(
        "No auth: set GEMINI_API_KEY for local testing or "
        "GOOGLE_GENAI_USE_VERTEXAI=true with GOOGLE_CLOUD_PROJECT for Google Cloud."
    )


def _make_client(location: str):
    from google import genai

    return genai.Client(**_client_kwargs(location))


def make_client():
    """Client for the Live API in the region closest to the user."""
    return _make_client(VERTEX_LOCATION)


def make_embed_client():
    return _make_client(VERTEX_LOCATION)
