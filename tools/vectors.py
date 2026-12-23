"""Local embeddings for hybrid search (stdlib only).

`memex search` can fuse its keyword ranking with a ranking by meaning. The vectors come from an embeddings
server on this machine (Ollama's POST /api/embed), never from a remote one: the URL must be a loopback
address, proxies are ignored and redirects are refused, so no page text or query leaves the machine.

  .memex/vectors.json   machine-local, git-excluded: {"model", "vectors": {text hash: float32}}

A wiki page or capture gets one vector for its name, summary and opening, one per section and one per stored
question; its closest one counts. Only new or changed texts are embedded again, or all when the model changes.
Every failure raises Unavailable, and the caller falls back to keywords.
"""
import array
import base64
import hashlib
import http.client
import json
import math
import re
import time
import urllib.parse
import urllib.request
from operator import mul
from pathlib import Path

import memexlib as ml
from retrieval import SKIP, current_page

STORE = Path(".memex") / "vectors.json"
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
BODY_CHARS = 1500      # how much of a page's body is embedded after its title, aliases and summary
SECTION_CHARS = 1200   # a longer section is embedded in parts of this size
BATCH = 4              # texts per request, few enough for a slow machine to finish within search.timeout
BUILD_TIMEOUT = 120    # seconds per batch for `memex index`; a search uses the short search.timeout instead
# What each model expects in front of a query and a document. Unknown models get no prefix.
PREFIXES = {"embeddinggemma": ("task: search result | query: ", "title: {title} | text: "),
            "nomic-embed-text": ("search_query: ", "search_document: ")}


class Unavailable(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def endpoint(cfg: dict) -> str:
    url = str(cfg.get("url") or "")
    try:
        u = urllib.parse.urlsplit(url)
        host = u.hostname or ""
    except ValueError:
        host, u = "", None
    if not u or u.scheme not in ("http", "https") or host not in LOOPBACK:
        raise Unavailable("search.url must be on this machine (localhost), so no page text leaves it")
    return url.rstrip("/") + "/api/embed"


def prefixes(model: str):
    return next((p for name, p in PREFIXES.items() if str(model).startswith(name)), ("", ""))


def embed(cfg: dict, texts, timeout) -> list:
    """Unit-length vectors for texts, in order."""
    texts = list(texts)
    req = urllib.request.Request(endpoint(cfg), data=json.dumps({"model": cfg["model"], "input": texts}).encode(),
                                 headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(req, timeout=float(timeout)) as r:
            data = json.load(r)
    except (OSError, ValueError, http.client.HTTPException) as e:
        reason = getattr(e, "reason", None) or e
        raise Unavailable(f"no answer from the local embeddings server at {cfg['url']} ({reason})")
    vecs = data.get("embeddings") if isinstance(data, dict) else None
    invalid = Unavailable(f"the local embeddings server returned invalid vectors for model {cfg['model']!r}")
    if not isinstance(vecs, list) or len(vecs) != len(texts):
        raise invalid
    out = []
    for x in vecs:
        if (not isinstance(x, list) or not x or (out and len(x) != len(out[0]))
                or any(type(a) not in (int, float) for a in x)):
            raise invalid
        try:
            norm = math.hypot(*x)
        except OverflowError:
            raise invalid from None
        if not math.isfinite(norm) or norm == 0:
            raise invalid
        out.append(array.array("f", [a / norm for a in x]))
    return out


def page_texts(d, model: str) -> list:
    """What is embedded for a page (a doc from retrieval.docs()): its name, aliases, summary and opening, then every
    section and stored question by itself, so a detail deep in a long page is found too."""
    fm = d["fm"]
    body = current_page(d).get("embedding_body", d["body"])
    name = [d["title"], ", ".join(ml.as_list(fm.get("aliases"))), str(fm.get("summary") or fm.get("why") or "")]
    texts = ["\n".join(x for x in (*name, body[:BODY_CHARS]) if x.strip())]
    for section in re.split(r"(?m)^(?=## )", body):
        heading, text = section.split("\n", 1) if section.startswith("## ") and "\n" in section else ("", section)
        if ml.norm_heading(heading.lstrip("# ")) not in SKIP:
            parts = [text[i:i + SECTION_CHARS] for i in range(0, len(text), SECTION_CHARS)]
            texts += [f"{heading.lstrip('# ')}\n{part}" for part in parts if len(part.strip()) > 40]
    return [prefixes(model)[1].format(title=d["title"]) + t for t in texts + ml.as_list(fm.get("questions"))]


def load(v: Path, model: str) -> dict:
    try:
        data = json.loads((v / STORE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data.get("vectors") or {} if data.get("model") == model else {}


def refresh(v: Path, cfg: dict, docs, inline=False, *, persist=True):
    """({path: [vectors]}, texts embedded now) for the wiki pages and captures in docs, embedding what is new or
    changed. A search (inline) spends at most search.timeout seconds on that and keeps what it got. While texts are
    missing it raises Unavailable, so a few searches catch up with a big change. Benchmarks pass persist=False to
    leave the index as it is, and wait for every text."""
    model = str(cfg["model"])
    if inline and not (v / STORE).exists():
        raise Unavailable("no vector index yet: run `memex index --vectors`")
    stored = load(v, model)
    # A session digest is a long transcript waiting to be compiled, so it is found by keywords alone.
    pages = {d["path"]: {hashlib.sha1(t.encode("utf-8")).hexdigest(): t for t in page_texts(d, model)} for d in docs
             if d["path"].startswith(("wiki/", "inbox/")) and d["fm"].get("source_type") != "session"}
    stale = list({h: t for texts in pages.values() for h, t in texts.items() if h not in stored}.items())
    hurry, start, done, error = inline and persist, time.monotonic(), 0, None
    while done < len(stale) and not (hurry and time.monotonic() - start > float(cfg["timeout"])):
        chunk = stale[done:done + BATCH]
        try:
            vecs = embed(cfg, [t for _, t in chunk], cfg["timeout"] if hurry else BUILD_TIMEOUT)
        except Unavailable as e:
            error = e  # keep what the batches before it brought
            break
        stored.update((h, base64.b64encode(vec.tobytes()).decode("ascii")) for (h, _), vec in zip(chunk, vecs))
        done += len(chunk)
    if persist and (done or not (inline or error)):
        (v / STORE).parent.mkdir(parents=True, exist_ok=True)
        with ml.locked((v / STORE).parent):
            stored = {**load(v, model), **stored}  # a build or another search may have finished meanwhile
            if not inline:  # a build sees the whole vault, so it can drop the vectors of deleted and edited texts
                stored = {h: stored[h] for texts in pages.values() for h in texts if h in stored}
            ml.write_atomic(v / STORE, json.dumps({"model": model, "vectors": stored}) + "\n")
    if done < len(stale):
        raise error or Unavailable(f"{len(stale) - done} new texts not embedded yet: search again or run `memex index --vectors`")
    return {p: [array.array("f", base64.b64decode(stored[h])) for h in texts] for p, texts in pages.items()}, done


def nearest(cfg: dict, query: str, vecs: dict) -> list:
    """[(cosine, path)] for every page by its closest text, most similar to the query first."""
    q = embed(cfg, [prefixes(cfg["model"])[0] + query], cfg["timeout"])[0]
    sims = [(max(sum(map(mul, q, x)) for x in texts), p) for p, texts in vecs.items() if texts and len(texts[0]) == len(q)]
    if not sims:
        raise Unavailable("the vector index doesn't match the model: run `memex index --vectors`")
    return sorted(sims, key=lambda x: (-x[0], x[1]))
