"""Local ranking shared by search, capture, prompt recall, briefs and evaluation."""
import math
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

import memexlib as ml
from markdown_notes import HEADING, INLINE, prose, spans
from memexlib import LINK, as_list, frontmatter, iter_files, norm_heading, rel
from secretscan import redact

SCOPES = {"default": ["wiki", "inbox"], "wiki": ["wiki"], "inbox": ["inbox"], "raw": ["raw"], "journal": ["journal"],
          "notes": ["notes"], "all": ["wiki", "raw", "journal", "notes", "inbox", "outputs"]}
# A version number is one word, so 6.1 never matches 6.10. The v of v6.1 is dropped.
WORD = re.compile(r"(?:v(?=\d+\.\d))?([^\W_]+(?:(?<=\d)\.\d+)*)")
FIELD_WEIGHTS = {"title": 3.0, "aliases": 3.0, "summary": 2.0, "questions": 2.0, "headings": 1.5, "body": 1.0}
K1, B = 1.2, 0.75
LONG_PAGE = 150  # read longer pages section by section
# The English stop list published with the Snowball stemmer, as WORD splits it. Don't add words to fix one question.
STOP = frozenset("""i me my myself we our ours ourselves you your yours yourself yourselves he him his himself she her hers
herself it its itself they them their theirs themselves what which who whom this that these those am is are was were be been
being have has had having do does did doing a an the and but if or because as until while of at by for with about against
between into through during before after above below to from up down in out on off over under again further then once here
there when where why how all any both each few more most other some such no nor not only own same so than too very s t can
will just don should now""".split())


def stem(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def words(s: str):
    return [stem(w) for w in WORD.findall(s.lower())]


def content(text):
    """The words of a question that say what it is about. A question made only of stop words keeps them all."""
    raw = WORD.findall(text.lower())
    return list(dict.fromkeys(stem(w) for w in [w for w in raw if w not in STOP] or raw))


TOOL_NAME = re.compile(r"(?<![\w/])memex(?![\w/])", re.I)


def about(query):
    """The question without this tool's own name: "check memex: X" asks about X. With one other word or none to go on, as
    in "tell me about memex", keep it."""
    rest = TOOL_NAME.sub(" ", query)
    return rest if len(content(rest)) > 1 else query


def body_fields(body):
    heads = [line.lstrip("#").strip() for line in body.splitlines() if line.startswith("#")]
    return {"headings": words(" ".join(heads)), "body": words(body)}


def current_page(doc):
    """Keep the original for history, duplicate detection and graph construction.
    Blank timeline lines for physical citations, omit them entirely for embeddings.
    Cache the view for repeated questions on the same in-memory snapshot.
    """
    if "embedding_body" in doc or not doc["path"].startswith("wiki/"):
        return doc
    if "current" not in doc:
        lines = doc["body"].splitlines(keepends=True)
        ranges = list(spans(lines, "Timeline"))
        if not ranges:
            doc["current"] = None
        else:
            last = len(ranges) == 1 and ranges[0][1] == len(lines)
            tail = body_fields("".join(lines[ranges[0][0]:])) if last else None
            for start, end in ranges:
                lines[start:end] = [None] * (end - start)
            text = "".join(line for line in lines if line is not None)
            body = "".join(line if line is not None else "\n" for line in lines)
            removed = {doc["offset"] + i + 1 for i, line in enumerate(lines) if line is None}
            if tail:  # Timeline last, as templates put it: its words end the page's, so slice instead of re-reading
                fields = {k: doc["fields"][k][:len(doc["fields"][k]) - len(tail[k])] for k in tail}
            else:
                fields = body_fields(text)
            doc["current"] = dict(doc, body=body, embedding_body=text, timeline_lines=removed,
                                  fields={**doc["fields"], **fields})
            doc["current"].pop("counts", None)
    return doc["current"] or doc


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
            aliases = as_list(fm.get("aliases"))
            if scope == "inbox":
                # A capture may not mention its project in the body. Keep this out
                # of the default corpus used by the capture duplicate gate.
                aliases += [str(fm.get(k) or "") for k in ("project", "target")]
            yield {"path": r, "offset": offset, "title": p.stem, "fm": fm, "body": body,
                   "names": [words(p.stem), words(str(fm.get("title") or ""))] + [words(x) for x in as_list(fm.get("aliases"))],
                   "fields": {
                "title": words(p.stem), "aliases": words(" ".join(aliases)),
                "summary": words(str(fm.get("summary") or fm.get("why") or "")),
                "questions": words(" ".join(as_list(fm.get("questions")))), **body_fields(body)}}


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


PRIOR_COMPILED, PRIOR_SOURCE, PRIOR_INBOX = 1.5, 0.8, 1.0
DESTINATION = re.compile(r"\]\([^)\n]*\)|https?://\S+", re.I)
SKIP = {"timeline", "sources", "connections", "related", "references"}
RETIRED = ("superseded", "archived")
HISTORY = re.compile(r"\b(?:timeline|history|historical|previously|change ?log)\b", re.I)


def phrase_in(seq, name) -> bool:
    n = len(name)
    return any(seq[i:i + n] == name for i in range(len(seq) - n + 1))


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
    return {w for w in content(s) if not re.fullmatch(r"(19|20)\d\d", w)}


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


NAME_BONUS = 0.4   # up to this much extra for a page whose title or alias the question spells out
MEANING = 0.7      # meaning's share of a hybrid score; keyword matches get the rest
FUSE_DEPTH = 50


def counts(d):
    """(weighted count of each word, their total) over a page's fields, kept for the next question."""
    if "counts" not in d:
        c = Counter()
        for f, w in FIELD_WEIGHTS.items():
            for t, n in Counter(d["fields"][f]).items():
                c[t] += w * n
        d["counts"] = c, sum(c.values())
    return d["counts"]


def rarity(terms, corpus):
    """BM25's weight per word: high for words few pages have."""
    n = len(corpus)
    df = {t: sum(1 for d in corpus if t in counts(d)[0]) for t in terms}
    return {t: math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) for t in terms}


def evidence(weights, corpus):
    """(rarity of each word, [(score, page)]): BM25 over weighted fields for words that count weights[word] each, plus a
    bonus for how much of the page's title or an alias they spell out."""
    idf, asked = rarity(weights, corpus), set(weights)
    avg = sum(counts(d)[1] for d in corpus) / len(corpus) or 1.0
    scored = []
    for d in corpus:
        tf, length = counts(d)
        score = sum(w * idf[t] * tf[t] * (K1 + 1) / (tf[t] + K1 * (1 - B + B * length / avg)) for t, w in weights.items() if t in tf)
        named = max((len(asked.intersection(name)) / len(set(name) - STOP or name) for name in d["names"] if name), default=0)
        scored.append((score * (1 + NAME_BONUS * min(1, named)), d))
    return idf, scored


def rank(v: Path, query: str, scope="default", corpus=None):
    """Pages by evidence() times prior(). A page needs only some of the words. A score is the share of the best possible
    one, so it means the same in a small and a large vault. The third value says that no page has every word."""
    # Outside the wiki a search is for exact text, such as an error message, so "not" counts there.
    terms = content(query) if "wiki" in SCOPES[scope] else list(dict.fromkeys(words(query)))
    corpus = list(docs(v, scope)) if corpus is None else corpus
    if not terms or not corpus:
        return terms, [], False
    idf, scored = evidence(dict.fromkeys(terms, 1), corpus)
    ideal = PRIOR_COMPILED * (1 + NAME_BONUS) * (K1 + 1) * sum(idf.values())
    hits = [(round(score * prior(d) / ideal, 6), d) for score, d in scored if score]
    hits.sort(key=lambda h: (-h[0], h[1]["path"]))
    return terms, hits, not any(term_cover(d, terms)[0] == len(terms) for _, d in hits)


def fuse(v: Path, query: str, corpus, hits, cfg, vecs=None):
    """Add up meaning and keywords, each scaled to 0-1 for this query: cosine from the farthest page to the nearest,
    the keyword score from none to the best. Raises vectors.Unavailable."""
    import vectors
    by_path = {d["path"]: d for d in corpus}
    if vecs is None:
        vecs, _ = vectors.refresh(v, cfg, corpus, inline=True)
    near = [(cos, p) for cos, p in vectors.nearest(cfg, query, vecs) if p in by_path]
    best = max((s for s, _ in hits), default=0.0) or 1.0
    score = {d["path"]: (1 - MEANING) * s / best for s, d in hits}
    if near:
        top, low = near[0][0], near[-1][0]
        for cos, p in near:
            score[p] = score.get(p, 0.0) + MEANING * (cos - low) / ((top - low) or 1.0)
    order = sorted(score, key=lambda p: (-score[p], p))[:FUSE_DEPTH]
    return [(round(score[p], 4), by_path[p]) for p in order]


def search(v: Path, query: str, scope="default", engine=None, *, corpus=None, vecs=None):
    """What `memex search` shows: (terms, hits, partial, note). The engine is `search.engine` in .memex/vault.json
    unless given. "hybrid" adds local embeddings to rank() and falls back to rank() alone, saying why in note,
    whenever they can't be used. An exact title or alias comes first; superseded and archived pages go below current
    ones. Benchmarks can pass a fixed corpus and local vectors for the whole run."""
    cfg = ml.feature("search", v)
    corpus = list(docs(v, scope)) if corpus is None else corpus
    typed, query = words(query), about(query)
    if not HISTORY.search(query):
        corpus = [current_page(d) for d in corpus]
    terms, hits, partial = rank(v, query, scope, corpus)
    note = ""
    if (engine or cfg["engine"]) == "hybrid" and terms and "wiki" in SCOPES[scope]:  # only these pages have vectors
        import vectors
        try:
            hits = fuse(v, query, corpus, hits, cfg, vecs)
        except (vectors.Unavailable, OSError) as e:  # OSError: .memex can't be written
            note = f"hybrid search unavailable ({e}); used keyword search"
    hits.sort(key=lambda h: (typed not in h[1]["names"], str(h[1]["fm"].get("status") or "") in RETIRED,
                             terms not in h[1]["names"]))
    return terms, hits, partial, note


def term_cover(d, terms):
    """(found, asked): how many of the query's words a page contains, endings aside."""
    return sum(alike(t, counts(d)[0]) for t in terms), len(terms)


# English endings after at least three letters: a doubled letter as in mapped, then the pieces of organ-iz-at-ion.
ENDING = re.compile(r"(?<=\w{3})(?:(?<=([bdgmnprt]))\1(?:ed|ing)|(?:[ai]bil|[ai]bl|al|at|ion|is|iv|iz|ur)*(?:e|ed|al|ing|"
                    r"ion|ity|ator|(?<!p)e?ly|e?ment|ness|est|ily|(?<=[^aeiou])y(?:ing)?))$")


@lru_cache(None)
def root(word):
    """The word without its endings, taken off until none is left, so implement and implemented end up the same."""
    word = re.sub("ied?$", "y", word)  # stem() leaves familie of families
    while (shorter := ENDING.sub("", word)) != word:
        word = shorter
    return word


def alike(term, vocabulary):
    """The word itself or one that differs only in its endings, such as encrypts for encryption. A number has no other
    endings, only more parts: 2.1 is also 2.1.4, but not 2.14. A script without spaces runs words together."""
    if term in vocabulary:
        return True
    if term[0].isdigit():
        return any(w.startswith(term + ".") for w in vocabulary)
    if not term.isascii():
        return any(term in w for w in vocabulary)
    base = root(term)
    return any(w[0] == base[0] and root(w) == base for w in vocabulary)


def missing(terms, corpus, query):
    """The query's words, as typed, that no page has, not even with another ending."""
    vocabulary = {w for d in corpus for w in counts(d)[0]}
    typed = {stem(w): w for w in WORD.findall(query.lower())}
    return [typed[t] for t in terms if not alike(t, vocabulary)]


def statements(line):
    """Split a line after each complete inline citation, so a claim never borrows its neighbour's source."""
    start = 0
    visible = INLINE.sub(lambda m: " " * len(m[0]), line)
    for link in LINK.finditer(visible):
        end = re.match(r"\)?[.!?]\s+", line[link.end():])
        if end and (link[4] or "").strip().lower() == "src":
            yield line[start:link.end() + end.end()].rstrip()
            start = link.end() + end.end()
    if start < len(line):
        yield line[start:]


def content_lines(doc):
    """(line index, text, the headings above it) for a page's current statements: no code, struck-out text or
    reference sections."""
    above, skipped = {}, 0
    for i, line in prose(doc["body"].splitlines()):
        h = HEADING.match(line)
        if h:
            level = len(h[1])
            above = {**{n: text for n, text in above.items() if n < level}, level: h[2]}
            if not skipped or level <= skipped:
                skipped = level if norm_heading(h[2]) in SKIP else 0
        elif not skipped and not line.startswith("---"):
            for part in statements(re.sub(r"~~.*?~~", "", line)):
                if WORD.search(LINK.sub("", part)):
                    yield i, part, " ".join(above.values())


def visible(text):
    """A line without its citations. Other wikilinks become their text."""
    text = LINK.sub(lambda m: " " if (m[4] or "").strip().lower() == "src" else m[4] or m[2], text)
    return re.sub(r"\(\s[\s,;]*\)", "", text)  # the brackets that held only citations


def best_lines(rows, terms, own=(), k=1):
    """The k rows (index, text, heading) that say most about the question, read with their headings. Words rare among
    the rows count most, words of the page's own name least."""
    found = []
    for _, text, heading in rows:
        said = set(words(DESTINATION.sub(" ", visible(text)) + " " + heading))
        found.append([t for t in terms if alike(t, said)])
    df = Counter(t for hit in found for t in hit)
    weight = {t: math.log(1 + (len(rows) - df[t] + 0.5) / (df[t] + 0.5)) * (0.3 if t in own else 1) for t in terms}
    scored = [(sum(weight[t] for t in hit), -i) for i, hit in enumerate(found)]
    return [rows[-i] for s, i in sorted(scored, reverse=True)[:k] if s > 0]


def own_words(doc):
    return {w for name in doc["names"] for w in name}


def snippet(doc, terms) -> str:
    rows = list(content_lines(doc)) if doc["path"].startswith("wiki/") else [
        (i, line, "") for i, line in enumerate(doc["body"].splitlines()) if line.strip() and not line.startswith("---")]
    return redact(next((text.strip() for _, text, _ in best_lines(rows, terms, own_words(doc))), ""))[0][:160]
