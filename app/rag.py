"""Hybrid retrieval over the SOP corpus: Gemini embeddings + keyword fallback.

Works cross-language: a Hinglish or Tamil spoken query can match English SOPs
through multilingual embeddings. If embeddings are unavailable the keyword
scorer still returns useful results for a small corpus.
"""
import math
import re
import time
from dataclasses import dataclass
from pathlib import Path

from . import config
from .state import bus

_docs = []  # list of Chunk
_embeddings = []  # parallel to _docs
_embed_ready = False
_LOCK_TOKEN = object()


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


def reload():
    global _docs, _embed_ready
    paths = sorted(Path(config.CORPUS_DIR).glob("*.md"))
    docs = []
    for p in paths:
        docs.extend(_parse_doc(p))
    _docs = docs
    _embed_ready = False  # re-embed lazily on next query
    bus.emit("corpus_loaded", {"files": len(paths), "chunks": len(docs)})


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
            config={"output_dimensionality": 768},
        )
        out.extend([e.values for e in resp.embeddings])
    return out


async def _ensure_embeddings():
    global _embeddings, _embed_ready
    if _embed_ready or not _docs:
        return
    t0 = time.time()
    try:
        _embeddings = await _embed([c.text + " " + c.title + " " + c.section
                                    for c in _docs])
        _embed_ready = True
        bus.emit("rag_mode", {"mode": "embeddings", "model": config.EMBED_MODEL,
                              "chunks": len(_docs),
                              "embed_ms": round((time.time() - t0) * 1000)})
    except Exception as e:
        _embeddings = []
        _embed_ready = False
        bus.emit("rag_mode", {"mode": "keyword", "reason": str(e)[:200]})


async def search(query, top_k=None):
    """Returns [{doc_id,title,source,section,text,score}]."""
    top_k = top_k or config.TOP_K
    await _ensure_embeddings()
    results = []
    if _embed_ready:
        qv = (await _embed([query]))[0]
        import math as _m
        def cos(a, b):
            dot = sum(x * y for x, y in zip(a, b))
            na = _m.sqrt(sum(x * x for x in a)) or 1.0
            nb = _m.sqrt(sum(x * x for x in b)) or 1.0
            return dot / (na * nb)
        scored = [(i, cos(qv, ev)) for i, ev in enumerate(_embeddings)]
        scored.sort(key=lambda t: -t[1])
        picked = scored[:top_k]
        for i, s in picked:
            c = _docs[i]
            results.append({"doc_id": c.doc_id, "title": c.title, "source": c.source,
                            "language": c.language, "section": c.section,
                            "text": c.text[:600], "score": round(s, 3)})
    else:
        for i, s in _keyword_scores(query)[:top_k]:
            c = _docs[i]
            results.append({"doc_id": c.doc_id, "title": c.title, "source": c.source,
                            "language": c.language, "section": c.section,
                            "text": c.text[:600], "score": round(s, 3)})
    return results


def corpus_list():
    seen = {}
    for c in _docs:
        seen.setdefault(c.doc_id, {"doc_id": c.doc_id, "title": c.title,
                                   "source": c.source, "language": c.language,
                                   "sections": []})
        seen[c.doc_id]["sections"].append(c.section)
    return list(seen.values())
