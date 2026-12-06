"""Hybrid retrieval over the SOP corpus: Gemini embeddings + keyword fallback.

Works cross-language: a Hinglish or Tamil spoken query can match English SOPs
through multilingual embeddings. If embeddings are unavailable the keyword
scorer still returns useful results for a small corpus.

Embeddings are cached on disk, so a restart or a new knowledge entry only
embeds what changed. The cache is warmed at server start so the first spoken
question does not pay for it.
"""
import asyncio
import hashlib
import json
import math
import re
import time
from dataclasses import dataclass
from pathlib import Path

from . import config
from .state import bus

_docs = []  # list of Chunk
_embeddings = []  # parallel to _docs
_norms = []  # parallel to _docs
_embed_ready = False
_embed_failed = ""
_embed_lock = asyncio.Lock()
_cache = {}  # sha1(text) -> vector
_cache_loaded = False
_query_cache = {}  # query -> vector


@dataclass
class Chunk:
    doc_id: str
    title: str
    source: str
    language: str
    section: str
    text: str


def _parse_doc(path: Path):
    raw = path.read_text(encoding="utf-8")
    meta = {}
    body_lines = []
    for line in raw.splitlines():
        m = re.match(r"^(Title|Source|Language):\s*(.+)$", line.strip())
        if m and not body_lines:
            meta[m.group(1).lower()] = m.group(2).strip()
        else:
            body_lines.append(line)
    body = "\n".join(body_lines).strip()
    doc_id = path.stem
    title = meta.get("title", doc_id)
    source = meta.get("source", "Enterprise knowledge base")
    language = meta.get("language", "en")

    # split on ## sections; text before the first section becomes the intro
    parts = re.split(r"(?m)^##\s+", body)
    chunks = []
    if len(parts) == 1:
        chunks.append(Chunk(doc_id, title, source, language, "overview", body))
    else:
        if parts[0].strip():
            chunks.append(Chunk(doc_id, title, source, language, "overview", parts[0].strip()))
        for p in parts[1:]:
            lines = p.splitlines()
            header = lines[0].strip() if lines else "section"
            chunks.append(Chunk(doc_id, title, source, language, header,
                                "\n".join(lines[1:]).strip() or lines[0]))
    return [c for c in chunks if c.text.strip()]


def _chunk_text(c: Chunk) -> str:
    return c.text + " " + c.title + " " + c.section


def _cache_path() -> Path:
    safe = re.sub(r"[^a-z0-9-]", "", config.EMBED_MODEL.lower())
    return Path(config.DATA_DIR) / f"embeddings-{safe}-{config.EMBED_DIMENSIONS}.json"


def _key(text: str) -> str:
    return hashlib.sha1(
        f"{config.EMBED_MODEL}|{config.EMBED_DIMENSIONS}|{text}".encode("utf-8")).hexdigest()


def _load_cache():
    global _cache, _cache_loaded
    if _cache_loaded:
        return
    _cache_loaded = True
    try:
        _cache = json.loads(_cache_path().read_text(encoding="utf-8"))
    except Exception:
        _cache = {}


def _save_cache():
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _cache_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(_cache), encoding="utf-8")
        tmp.replace(_cache_path())
    except Exception as e:
        bus.emit("rag_mode", {"mode": "cache_write_failed", "reason": str(e)[:200]})


def reload():
    """Re-read the corpus. Embeddings are refreshed in the background."""
    global _docs, _embed_ready
    paths = sorted(Path(config.CORPUS_DIR).glob("*.md"))
    docs = []
    for p in paths:
        docs.extend(_parse_doc(p))
    _docs = docs
    _embed_ready = False
    _query_cache.clear()
    bus.emit("corpus_loaded", {"files": len(paths), "chunks": len(docs)})
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if not loop.is_closed():
        loop.create_task(warmup())


async def warmup():
    """Embed anything not in the cache, off the request path."""
    await _ensure_embeddings()


def _tokenize(text):
    return set(w.lower() for w in re.findall(r"[\w\u0900-\u097F\u0B80-\u0BFF]+", text)) - _STOP


_STOP = {"the", "a", "an", "of", "to", "in", "is", "on", "for", "and", "or", "kya",
         "hai", "ka", "ki", "ke", "me", "se", "karna", "karo", "yeh", "ho", "gay",
         "pe", "par", "line", "error", "code"}


def _keyword_scores(query):
    qtokens = _tokenize(query)
    scores = []
    for i, c in enumerate(_docs):
        dtokens = _tokenize(c.text + " " + c.title + " " + c.section)
        overlap = len(qtokens & dtokens)
        if overlap:
            norm = overlap / (1 + math.log(1 + len(dtokens)))
            scores.append((i, norm))
    scores.sort(key=lambda t: -t[1])
    return scores


async def _embed(texts):
    client = config.make_embed_client()
    out = []
    for i in range(0, len(texts), 16):
        batch = texts[i:i + 16]
        resp = await client.aio.models.embed_content(
            model=config.EMBED_MODEL,
            contents=batch,
            config={"output_dimensionality": config.EMBED_DIMENSIONS},
        )
        out.extend([e.values for e in resp.embeddings])
    return out


async def _embed_query(query: str):
    v = _query_cache.get(query)
    if v is None:
        v = (await _embed([query]))[0]
        if len(_query_cache) > 500:
            _query_cache.clear()
        _query_cache[query] = v
    return v


async def _ensure_embeddings():
    global _embeddings, _norms, _embed_ready, _embed_failed
    if _embed_ready or not _docs:
        return
    async with _embed_lock:
        if _embed_ready or not _docs:
            return
        t0 = time.time()
        try:
            _load_cache()
            vectors, missing = [], []
            for c in _docs:
                k = _key(_chunk_text(c))
                if k in _cache:
                    vectors.append(_cache[k])
                else:
                    vectors.append(None)
                    missing.append((len(vectors) - 1, _chunk_text(c)))
            if missing:
                fresh = await _embed([t for _, t in missing])
                for (idx, text), v in zip(missing, fresh):
                    vectors[idx] = v
                    _cache[_key(text)] = v
                _save_cache()
            _embeddings = vectors
            _norms = [math.sqrt(sum(x * x for x in v)) or 1.0 for v in vectors]
            _embed_ready = True
            _embed_failed = ""
            bus.emit("rag_mode", {"mode": "embeddings", "model": config.EMBED_MODEL,
                                  "chunks": len(_docs), "embedded_now": len(missing),
                                  "ms": round((time.time() - t0) * 1000)})
        except Exception as e:
            _embeddings = []
            _embed_ready = False
            _embed_failed = str(e)[:200]
            bus.emit("rag_mode", {"mode": "keyword", "reason": _embed_failed})


def _cos(a, b, nb):
    return sum(x * y for x, y in zip(a, b)) / nb


_CODE_RE = re.compile(r"^([a-z]+)-(\d+)(?:-(hindi|tamil|english))?", re.I)
_NAMED = {"safety-loto": "Safety manual", "wiki-line3-layout": "Plant wiki: Line 3 layout",
          "wiki-spares": "Plant wiki: spare parts"}


def doc_code(doc_id: str) -> str:
    """Short name to say aloud: sop-217-belt-tension -> SOP-217, ticket-1012 -> TK-1012."""
    m = _CODE_RE.match(doc_id)
    if m:
        prefix = "TK" if m.group(1).lower() == "ticket" else m.group(1).upper()
        return f"{prefix}-{m.group(2)}"
    return _NAMED.get(doc_id, doc_id)


def _pack(i, score):
    c = _docs[i]
    return {"doc_id": c.doc_id, "code": doc_code(c.doc_id), "title": c.title, "source": c.source,
            "language": c.language, "section": c.section,
            "text": c.text[:700], "score": round(score, 3)}


def _id_hits(query):
    """Chunks that contain an id the technician named (error code, SOP, part)."""
    ids = [x.lower() for x in _ID_RE.findall(query)]
    if not ids:
        return []
    hits = []
    for i, c in enumerate(_docs):
        hay = (c.doc_id + " " + c.title + " " + c.text).lower()
        n = 0
        for x in ids:
            # E-21 must not match E-217
            n += len(re.findall(r"(?<![a-z0-9])" + re.escape(x) + r"(?![0-9])", hay))
        if n:
            # an SOP that covers the code is more useful than a ticket that
            # merely mentions it
            n += 2 if c.doc_id.lower().startswith("sop") else 0
            hits.append((i, n))
    hits.sort(key=lambda t: -t[1])
    return hits


async def search(query, top_k=None):
    """Returns [{doc_id,title,source,language,section,text,score}]."""
    top_k = top_k or config.TOP_K
    query = (query or "").strip()
    if not query or not _docs:
        return []
    # Fast path: the technician named an id that exists in the corpus. No
    # embedding call needed, so the tool answers in about a millisecond.
    hits = _id_hits(query)
    if hits:
        counts = dict(hits)
        picked = [i for i, _ in hits[:top_k]]
        if len(picked) < top_k:
            picked += [i for i, _ in _keyword_scores(query) if i not in picked]
        return [_pack(i, 0.5 + min(0.4, 0.1 * counts.get(i, 0))) for i in picked[:top_k]]
    await _ensure_embeddings()
    if _embed_ready:
        t0 = time.time()
        try:
            qv = await _embed_query(query)
        except Exception as e:
            bus.emit("rag_mode", {"mode": "keyword", "reason": str(e)[:200]})
            return [_pack(i, s) for i, s in _keyword_scores(query)[:top_k]]
        nq = math.sqrt(sum(x * x for x in qv)) or 1.0
        scored = sorted(((i, _cos(qv, _embeddings[i], _norms[i] * nq))
                         for i in range(len(_docs))), key=lambda t: -t[1])
        bus.emit("rag_search", {"query": query[:80], "top": scored[0][1],
                                "ms": round((time.time() - t0) * 1000)})
        return [_pack(i, s) for i, s in scored[:top_k]]
    return [_pack(i, s) for i, s in _keyword_scores(query)[:top_k]]


# ids with a hyphen and at least one digit: E-217, SOP-217, WO-4821, BELT-T280, MOTOR-5HP
_ID_RE = re.compile(r"\b[A-Za-z]{1,8}-[A-Za-z]{0,5}\d[A-Za-z0-9]{0,5}\b")


def vocabulary_terms():
    """Plant terms plus every SOP id, error code and part id in the corpus."""
    ids = set()
    for c in _docs:
        ids.update(_ID_RE.findall(c.text + " " + c.title))
    return list(dict.fromkeys([*config.CUSTOM_VOCABULARY, *sorted(ids)]))[:80]


def corpus_list():
    seen = {}
    for c in _docs:
        seen.setdefault(c.doc_id, {"doc_id": c.doc_id, "title": c.title,
                                   "source": c.source, "language": c.language,
                                   "sections": []})
        seen[c.doc_id]["sections"].append(c.section)
    return list(seen.values())
