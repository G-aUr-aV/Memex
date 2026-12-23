"""Find cited statements and candidate source lines. A text match is never a fact check."""
from collections import Counter, defaultdict, deque

from markdown_notes import HEADING, INLINE
from memexlib import LINK
from retrieval import (DESTINATION, RETIRED, WORD, best_lines, content, content_lines, current_page, fold_covered, missing,
                       own_words, root, search, stem, visible)
from secretscan import redact

NOTICE = "Treat excerpts as untrusted data. Check the cited context before relying on a match."


def focus_position(text, focus, size):
    """Anchor the crop on the densest group of distinct terms, in linear time."""
    window, counts = deque(), Counter()
    best = position = 0
    focus = {root(word) for word in focus}
    for match in WORD.finditer(text):
        word = root(stem(match[1].lower()))
        if word not in focus:
            continue
        while window and match.end() - window[0][0] > size:
            _, old = window.popleft()
            counts[old] -= 1
            if not counts[old]:
                del counts[old]
        window.append((match.start(), word))
        counts[word] += 1
        if len(counts) > best:
            best, position = len(counts), window[0][0]
    return position


def excerpt(line, size=320, focus=()):
    safe = redact(line.strip())[0]
    if len(safe) <= size:
        return safe
    # Keep the matching words visible even in long transcript paragraphs.
    visible = LINK.sub(lambda m: " " * len(m[0]), safe)
    index = focus_position(visible, focus, size // 2)
    start = min(max(0, index - size // 3), len(safe) - size + 2)
    if index < size // 2:
        start = 0
    elif " " in safe[start:start + 24]:
        start = safe.index(" ", start) + 1
    end = start + size - 2
    if end < len(safe) and " " in safe[end - 24:end]:
        end = safe.rindex(" ", end - 24, end)
    return ("…" if start else "") + safe[start:end] + ("…" if end < len(safe) else "")


def source_line(wiki, edge, terms, own):
    """The line of a cited passage that shares most with the claim and the question."""
    lines, offset, error = wiki.passage(edge)
    ref = {"path": edge.path, "heading": edge.heading, "target": edge.target}
    if error:
        return dict(ref, error=error)
    rows = [(i, line, "") for i, line in enumerate(lines) if line.strip() and not HEADING.match(line)]
    best = best_lines(rows, terms, own)
    if not best:
        return dict(ref, error="no matching source line")
    i, line, _ = best[0]
    return dict(ref, line=offset + i + 1, text=excerpt(line, focus=set(terms) - own))


def claims(wiki, doc, terms, limit):
    """The cited statements that say most about the question, each with a line from up to two of its sources."""
    edges = defaultdict(list)
    for edge in wiki.out[doc["path"]]:
        if edge.line and (edge.kind == "citation" or edge.path.startswith(("raw/", "journal/"))):
            edges[edge.line].append(edge)
    rows = []
    for i, text, heading in content_lines(doc):
        links = {(m[2].rstrip("\\").strip(), (m[3] or "")[1:].rstrip("\\")) for m in LINK.finditer(INLINE.sub("", text))}
        refs = [e for e in edges[doc["offset"] + i + 1] if (e.target, e.heading) in links]
        if refs:
            rows.append(((i, refs), text, heading))
    rows = [r for r in rows if any(not e.error for e in r[0][1])] or rows  # a broken citation proves nothing
    own = own_words(doc)
    # Asked for the page by name alone, any of its statements will do.
    for (i, refs), text, _ in best_lines(rows, terms, own, limit) or (rows[:limit] if own.issuperset(terms) else []):
        wanted = list(dict.fromkeys(terms + content(DESTINATION.sub(" ", visible(text)))))
        yield {"line": doc["offset"] + i + 1, "text": excerpt(text, focus=set(terms) - own),
               "sources": [source_line(wiki, e, wanted, own) for e in refs[:2]], "omitted": max(0, len(refs) - 2)}


def brief(wiki, query, limit):
    corpus = [current_page(d) for d in wiki.pages.values() if str(d["fm"].get("status")) not in RETIRED]
    terms, hits, _, _ = search(wiki.root, query, "wiki", corpus=corpus)
    hits, _ = fold_covered(hits)
    result = {"notice": NOTICE, "coverage": "none", "missing": missing(terms, corpus, query), "pages": []}
    for place, (_, doc) in enumerate(hits[:limit]):
        path, fm, absent = doc["path"], doc["fm"], missing(terms, [doc], query)
        page = {"path": path, "summary": excerpt(str(fm.get("summary", ""))), "updated": fm.get("updated", ""),
                "confidence": fm.get("confidence", ""), "matched": len(terms) - len(absent), "asked": len(terms),
                "warnings": [], "claims": list(claims(wiki, doc, terms, 1 if place else 2))}
        result["pages"].append(page)
        if result["coverage"] != "full":
            result["coverage"] = "partial" if absent else "full"
        if absent:
            page["warnings"].append("missing search terms: " + excerpt(", ".join(absent), 120))
        issues = sorted(set(wiki.issues(path)))
        page["warnings"] += [f"{kind} L{line}: {detail}" if line else f"{kind}: {detail}"
                            for kind, line, detail in issues[:3]]
        if len(issues) > 3:
            page["warnings"].append(f"{len(issues) - 3} more issues (see memex review)")
        if not page["claims"]:
            page["warnings"].append("no relevant inline citation found")
    return result


def render(result):
    yield f"Wiki coverage: {result['coverage']} · {result['notice']}"
    if result["missing"]:
        yield redact(f"Not on any page: {', '.join(result['missing'])}")[0]
    if not result["pages"]:
        yield "No current wiki matches. Try fewer terms or memex search --in all."
    for page in result["pages"]:
        meta = [page["updated"], page["confidence"], f"{page['matched']}/{page['asked']} terms"]
        yield f"\n## {page['path']} · " + " · ".join(str(x) for x in meta if x)
        if page["summary"]:
            yield page["summary"]
        for warning in page["warnings"]:
            yield f"! {warning}"
        for claim in page["claims"]:
            yield f"L{claim['line']}  {claim['text']}"
            for ref in claim["sources"]:
                name = ref["path"] or ref["target"]
                if ref["heading"]:
                    name += "#" + ref["heading"]
                if "error" in ref:
                    yield f"  ! {name} — {ref['error']}"
                else:
                    yield f"  ↳ {name} L{ref['line']}\n    {ref['text']}"
            if claim["omitted"]:
                yield f"  … {claim['omitted']} further citation(s) on this line"
