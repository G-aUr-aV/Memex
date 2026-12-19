"""Local ranking shared by search, capture, prompt recall, briefs and evaluation."""
import math
import re
from pathlib import Path

import memexlib as ml
from memexlib import LINK, as_list, frontmatter, iter_files, rel

SCOPES = {"default": ["wiki", "inbox"], "wiki": ["wiki"], "inbox": ["inbox"], "raw": ["raw"], "journal": ["journal"],
          "notes": ["notes"], "all": ["wiki", "raw", "journal", "notes", "inbox", "outputs"]}
WORD = re.compile(r"[^\W_]+")
FIELD_WEIGHTS = {"title": 3.0, "aliases": 3.0, "summary": 2.0, "headings": 1.5, "body": 1.0}
K1, B = 1.2, 0.75
LONG_PAGE = 150  # read longer pages section by section


def stem(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def words(s: str):
    return [stem(w) for w in WORD.findall(s.lower())]


def docs(v: Path, scope: str):
    skip = ml.generated(v) | {"wiki/log.md", "wiki/hot.md"}
    for top in SCOPES[scope]:
        base = v / top
        if not base.exists() or base.is_symlink():
            continue
        for p in iter_files(base, (".md",)):
            r = rel(p, v)
            if r in skip or p.is_symlink():
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
            fm, body = frontmatter(text)
            offset = text.count("\n") - body.count("\n")
            heads = [l.lstrip("#").strip() for l in body.splitlines() if l.startswith("#")]
            yield {"path": r, "offset": offset, "title": p.stem, "fm": fm, "body": body,
                   "names": [words(p.stem), words(str(fm.get("title") or ""))] + [words(x) for x in as_list(fm.get("aliases"))],
                   "fields": {
                "title": words(p.stem), "aliases": words(" ".join(as_list(fm.get("aliases")))),
                "summary": words(str(fm.get("summary") or "")), "headings": words(" ".join(heads)),
                "body": words(body)}}


def is_source(d) -> bool:
    return str(d["fm"].get("type") or "") == "source" or "/sources/" in d["path"]


def prior(d) -> float:
    """BM25's length normalisation favours short pages, so the dated per-capture source pages used to outrank the
    long compiled page that summarises them. Compiled wiki pages get a boost; sources and inbox items a discount."""
    if d["path"].startswith("inbox/"):
        return PRIOR_INBOX
    if d["path"].startswith("wiki/"):
        return PRIOR_SOURCE if is_source(d) else PRIOR_COMPILED
    return 1.0


PRIOR_COMPILED, PRIOR_SOURCE, PRIOR_INBOX = 1.5, 0.8, 0.8
STOP = set("a an the and or of in on to for by is are was with from vs via it its as at be no not only into how why "
           "what when".split())


def link_targets(d) -> set:
    """Names a page links to or cites: body wikilinks plus the frontmatter `sources:`/`raw:` links."""
    text = d["body"] + " " + " ".join(as_list(d["fm"].get("sources")) + as_list(d["fm"].get("raw")))
    return {m.group(2).strip() for m in LINK.finditer(text)}


def fold_covered(hits):
    """Drop a source page when a compiled page ranked above it already cites it (its raw file or the page itself):
    the compiled page holds the current version, and repeated captures of one fact stop crowding the results."""
    shown, folded, covering = [], 0, set()
    for s, d in hits:
        raw = {m.group(2).strip() for m in LINK.finditer(" ".join(as_list(d["fm"].get("raw"))))}
        if is_source(d) and d["path"].startswith("wiki/") and ({d["title"]} | raw) & covering:
            folded += 1
            continue
        shown.append((s, d))
        if d["path"].startswith("wiki/") and not is_source(d):
            covering |= link_targets(d)
    return shown, folded


def content_words(s: str) -> set:
    return {w for w in words(s) if w not in STOP and not re.fullmatch(r"(19|20)\d\d", w)}


def near_duplicates(v: Path, title: str, limit=3):
    """Pages or inbox items whose title or an alias already says most of what `title` says (≥60% of its words)."""
    new = content_words(title)
    if len(new) < 3:
        return []
    _, hits, _ = rank(v, title, "default")
    out = []
    for _, d in hits[:20]:
        if max((len(new & (set(n) - STOP)) / len(new) for n in d["names"] if n), default=0) >= 0.6:
            out.append(d)
            if len(out) == limit:
                break
    return out


def compiled_into(v: Path, d) -> str:
    """The compiled page that cites a source page (its raw file or the page itself), if any: the page to update."""
    if not is_source(d):
        return ""
    names = {d["title"]} | {m.group(2).strip() for m in LINK.finditer(" ".join(as_list(d["fm"].get("raw"))))}
    for c in docs(v, "wiki"):
        if not is_source(c) and link_targets(c) & names:
            return c["title"]
    return ""


def rank(v: Path, query: str, scope="default", corpus=None, *, focus=None):
    """BM25 over weighted fields (title and aliases ×3, summary ×2, headings ×1.5, body ×1), scaled by prior().
    A page whose title or an alias is exactly the query comes first. Pages that contain every term come next; if
    none do, pages with some of the terms are returned instead. Briefs pass preprocessed focus words
    to retain partial matches for coverage-aware ranking."""
    qwords = words(query) if focus is None else focus
    terms = list(dict.fromkeys(qwords))
    corpus = list(docs(v, scope)) if corpus is None else corpus
    if not terms or not corpus:
        return terms, [], False
    n = len(corpus)
    lengths = [sum(len(d["fields"][f]) * w for f, w in FIELD_WEIGHTS.items()) for d in corpus]
    avg = (sum(lengths) / n) or 1.0
    df = {t: sum(1 for d in corpus if any(t in d["fields"][f] for f in FIELD_WEIGHTS)) for t in terms}
    scored = []
    for d, length in zip(corpus, lengths):
        score, matched = 0.0, 0
        for t in terms:
            tf = sum(d["fields"][f].count(t) * w for f, w in FIELD_WEIGHTS.items())
            if not tf:
                continue
            matched += 1
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            score += idf * tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / avg))
        if matched:
            scored.append((matched, score * prior(d), d))
    full = [s for s in scored if s[0] == len(terms)]
    pool = full if full and focus is None else scored
    pool.sort(key=lambda s: (qwords not in s[2]["names"], s[0] < len(terms), -s[1], s[2]["path"]))
    return terms, [(round(s, 3), d) for _, s, d in pool], not bool(full)


RRF_K, FUSE_DEPTH, INLINE_STALE = 60, 50, 20
RETIRED = ("superseded", "archived")


def fuse(v: Path, query: str, corpus, hits, cfg):
    """Reciprocal rank fusion of the keyword hits with the wiki pages nearest in meaning: each list gives a page
    1/(RRF_K + rank), and a page in both gets both. Ties go to the keyword order. Raises vectors.Unavailable."""
    import vectors
    by_path = {d["path"]: d for d in corpus}
    vecs, _ = vectors.refresh(v, cfg, corpus, inline=INLINE_STALE)
    near = sorted(((cos * prior(by_path[p]), p) for cos, p in vectors.nearest(cfg, query, vecs)),
                  key=lambda x: (-x[0], x[1]))[:FUSE_DEPTH]
    keyword = [d["path"] for _, d in hits[:FUSE_DEPTH]]
    score = {}
    for ranked in (keyword, [p for _, p in near]):
        for i, p in enumerate(ranked):
            score[p] = score.get(p, 0.0) + 1.0 / (RRF_K + i + 1)
    place = {p: i for i, p in enumerate(keyword)}
    order = sorted(score, key=lambda p: (-score[p], place.get(p, FUSE_DEPTH), p))
    return [(round(score[p], 4), by_path[p]) for p in order]


def search(v: Path, query: str, scope="default", engine=None):
    """What `memex search` shows: (terms, hits, partial, note). The engine is `search.engine` in .memex/vault.json
    unless given. "hybrid" fuses rank() with local embeddings and falls back to rank() alone, saying why in note,
    whenever they can't be used. Superseded and archived pages go below current ones; an exact title or alias
    still comes first. Recall and the capture duplicate gate keep using rank() directly."""
    cfg = ml.feature("search", v)
    corpus = list(docs(v, scope))
    terms, hits, partial = rank(v, query, scope, corpus)
    note = ""
    if (engine or cfg["engine"]) == "hybrid" and terms and "wiki" in SCOPES[scope]:  # only wiki pages have vectors
        import vectors
        try:
            hits = fuse(v, query, corpus, hits, cfg)
        except vectors.Unavailable as e:
            note = f"hybrid search unavailable ({e}); used keyword search"
    qwords = words(query)
    hits.sort(key=lambda h: (qwords not in h[1]["names"], str(h[1]["fm"].get("status") or "") in RETIRED))
    return terms, hits, partial, note


def term_cover(d, terms):
    """(found, asked): how many of the query's terms a page contains, leaving out stop words."""
    asked = [t for t in terms if t not in STOP] or list(terms)
    return sum(1 for t in asked if any(t in d["fields"][f] for f in FIELD_WEIGHTS)), len(asked)


def weak(terms, hits) -> bool:
    """True when even the best hit has under half of the query's terms: Memex probably doesn't cover it."""
    if not hits:
        return True
    found, asked = term_cover(hits[0][1], terms)
    return 2 * found < asked


def snippet(body: str, terms) -> str:
    best, score = "", 0
    for line in body.splitlines():
        ws = set(words(line))
        hit = sum(t in ws for t in terms)
        if hit > score and line.strip() and not line.startswith("---"):
            best, score = line.strip(), hit
    return best[:160]
