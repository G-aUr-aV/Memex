"""CLI for page discovery, inspection and evidence. Knowledge and ranking live separately."""
import argparse
import json
import os
from pathlib import Path
import re
import sys

import memexlib as ml
from markdown_notes import headings, section
from memexlib import as_list, fail, frontmatter, iter_files, rel
from retrieval import (LONG_PAGE, RETIRED, SCOPES, docs, fold_covered, requested_versions, search, snippet,
                       summary_for, term_cover, weak)


def cmd_search(a):
    v = ml.require_vault()
    query = " ".join(a.terms)
    terms, hits, partial, fallback = search(v, query, a.scope, a.engine)
    if not terms:
        fail("give at least one search term")
    if fallback:
        print(f"memex: {fallback}", file=sys.stderr)
    folded = 0
    if not a.all_sources:
        hits, folded = fold_covered(hits)
    uncertain = weak(terms, hits, query, warning=True)
    versions = requested_versions(query, hits)
    if a.json:
        print(json.dumps(redacted([{"weak": uncertain or bool(d.get("context_only")), "context_only": bool(d.get("context_only")),
                           "path": d["path"], "title": d["title"],
                           "summary": summary_for(str(d["fm"].get("summary") or ""), versions),
                           "lines": d["body"].count("\n") + 1, "score": s, "snippet": snippet(d, terms, versions),
                           "inbox": d["path"].startswith("inbox/"), "terms_found": term_cover(d, terms)[0],
                           "terms_asked": term_cover(d, terms)[1]}
                          for s, d in hits[:a.limit]]), indent=2))
        return
    if not hits:
        print(redacted(f"No matches for {query!r} in {', '.join(SCOPES[a.scope])}/. Try synonyms, fewer terms, or --in all."))
        return
    note = ""
    if uncertain:
        found, asked = term_cover(hits[0][1], terms)
        prefix = "no page has every term; " if partial else ""
        reason = (f"the closest has only {found} of {asked}" if found < asked
                  else "the matching words may refer to separate facts")
        note = (f" ({prefix}{reason}, so this may not be in Memex: "
                "check the summaries before relying on these)")
    elif partial:
        note = " (no page has every term; showing partial matches)"
    more = f" (--limit {len(hits)} for all)" if len(hits) > a.limit else ""
    fold = (f"; {folded} source page(s) folded into the pages that cite them (--all-sources lists them)"
            if folded else "")
    print(f"{len(hits)} match(es){note}{fold}; showing {min(len(hits), a.limit)}{more}:")
    for _, d in hits[:a.limit]:
        summary = summary_for(str(d["fm"].get("summary") or d["fm"].get("why") or ""), versions)
        tag = " [inbox: captured, not compiled or reviewed yet]" if d["path"].startswith("inbox/") else ""
        if d.get("context_only"):
            tag += " [named page, partial context only]"
        status = str(d["fm"].get("status") or "")
        if status in RETIRED:
            by = " ".join(as_list(d["fm"].get("superseded_by")))
            tag += f" [{status}" + (f": see {by}" if by else "") + "]"
        size = f"{d['body'].count(chr(10)) + 1} lines" + (", %d/%d terms" % term_cover(d, terms) if partial else "")
        print(redacted(f"- {d['path']} ({size}){tag}" + (f": {summary}" if summary else "")))
        s = snippet(d, terms, versions)
        if s and s != summary:
            print(f"    {s}")
    print(f"Next: memex read \"<Page>\". For pages over {LONG_PAGE} lines, memex outline \"<Page>\" first, then "
          "memex read \"<Page>#<Heading>\" for the sections you need.")


def find_page(name: str):
    v = ml.require_vault()
    n = name.strip()
    m = re.fullmatch(r"!?\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]", n)
    if m:
        n = m.group(1)
    cand = (v / n) if not os.path.isabs(n) else Path(n)
    if cand.is_file() and not cand.is_symlink() and ml.inside(cand, v):
        return cand
    index = ml.LinkIndex(v, (p for p in iter_files(v) if not p.is_symlink()))
    matches = index.matches(n)
    if not matches:
        matches = [v / d["path"] for d in docs(v, "wiki")
                   if n.casefold() in {x.casefold() for x in as_list(d["fm"].get("aliases"))}]
    if len(matches) > 1:
        fail(f"ambiguous page {n!r}. Use a vault-relative path: " + ", ".join(sorted(rel(p) for p in matches)))
    return matches[0] if matches else None


def split_ref(ref: str):
    """"Page#Heading" -> ("Page", "Heading"); also accepts block refs (#^id)."""
    m = re.fullmatch(r"!?\[\[([^\]|]+)(?:\|[^\]]*)?\]\]", ref.strip())
    ref = m.group(1) if m else ref.strip()
    if "#" in ref:
        page, heading = ref.split("#", 1)
        return page.strip(), heading.strip()
    return ref, None


def page_or_fail(ref: str) -> Path:
    p = find_page(ref)
    if not p:
        fail(f"no page named {ref!r}. Try: memex search {ref}")
    return p


def cmd_read(a):
    page, heading = split_ref(" ".join(a.page))
    p = page_or_fail(page)
    text = p.read_text(encoding="utf-8", errors="ignore")
    if a.line:
        if heading:
            fail("use a page without #heading with --line")
        lines = text.splitlines()
        if a.line > len(lines):
            fail(f"{rel(p)} has only {len(lines)} lines")
        print(redacted(f"<!-- {rel(p)} -->"))
        for i in range(max(1, a.line - 2), min(len(lines), a.line + 2) + 1):
            print(f"{'>' if i == a.line else ' '} {i}  {redacted(lines[i - 1])}")
        return
    if heading:
        try:
            part = section(text, heading)
        except ValueError as exc:
            fail(str(exc))
        if part is None:
            heads = [h.title for h in headings(frontmatter(text)[1].splitlines())]
            fail(redacted(f"{rel(p)} has no heading {heading!r}. Headings: " + "; ".join(h.lstrip('# ') for h in heads[:30])))
        print(redacted(f"<!-- {rel(p)}#{heading} -->"))
        print(redacted(part), end="")
        return
    print(redacted(f"<!-- {rel(p)} -->"))
    print(redacted(text))


def cmd_outline(a):
    p = page_or_fail(" ".join(a.page))
    text = p.read_text(encoding="utf-8", errors="ignore")
    fm, body = frontmatter(text)
    print(redacted(f"{rel(p)} · {fm.get('type', '')} · updated {fm.get('updated', '?')} · {text.count(chr(10))} lines"))
    if fm.get("summary"):
        print(redacted(f"summary: {fm['summary']}"))
    lines = body.splitlines()
    heads = list(headings(lines))
    for k, h in enumerate(heads):
        nxt = heads[k + 1].index if k + 1 < len(heads) else len(lines)
        print(redacted(f"{'  ' * (h.level - 1)}- {h.title} ({nxt - h.index - 1} lines)"))
    print(redacted(f"Read one section: memex read \"{p.stem}#<Heading>\""))


def positive(value):
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("use a positive limit")
    return n


def redacted(value):
    """Sanitize fields before JSON encoding so quotes and escapes remain valid."""
    from secretscan import redact
    if isinstance(value, dict):
        return {k: redacted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redacted(v) for v in value]
    return redact(value)[0] if isinstance(value, str) else value


def emit(a, result, lines):
    if a.json:
        print(json.dumps(redacted(result), ensure_ascii=False, indent=2))
    else:
        print(redacted("\n".join(lines)))


def cmd_brief(a, wiki):
    import brief
    result = brief.brief(wiki, " ".join(a.terms), a.limit)
    emit(a, result, brief.render(result))


def cmd_basis(a, wiki):
    result = wiki.snapshot(wiki.lookup(split_ref(name)[0]) for name in a.pages)
    emit(a, result, [f"basis: {json.dumps(result['basis'], ensure_ascii=False)}",
                     f"basis_digest: {result['basis_digest']}"])


def cmd_review(a, wiki):
    rows = wiki.review()
    result = {"total": len(rows), "items": rows[:a.limit]}
    lines = [f"{len(rows)} item(s) for review, showing {len(result['items'])}"]
    for row in result["items"]:
        loc = f":{row['line']}" if row["line"] else ""
        lines.append(f"- [{row['kind']}] {row['path']}{loc} — {row['detail']}")
    emit(a, result, lines)


def cmd_impact(a, wiki):
    path = wiki.lookup(split_ref(" ".join(a.page))[0])
    rows = list(wiki.impact(path))
    result = {"path": path, "total": len(rows), "items": rows[:a.limit]}
    lines = [f"{len(rows)} page(s) depend on {path}, showing {len(result['items'])}"]
    for row in result["items"]:
        lines.append(f"- [{row['status']}] " + " → ".join(row["chain"][1:]))
    emit(a, result, lines)


def cmd_related(a, wiki):
    path = wiki.lookup(split_ref(" ".join(a.page))[0])
    result = wiki.related(path)
    lines = [f"Related to {path}:"]
    for label, paths in result.items():
        if paths:
            lines.append(f"## {label}")
        for p in paths[:15]:
            summary = wiki.pages[p]["fm"].get("summary") if p in wiki.pages else ""
            lines.append(f"- {p}" + (f": {summary}" if summary else ""))
    if len(lines) == 1:
        lines.append("(no links in or out yet)")
    emit(a, result, lines)


def with_wiki(a):
    from knowledge import Wiki
    try:
        a.run(a, Wiki(ml.require_vault()))
    except (OSError, ValueError) as exc:
        fail(redacted(str(exc)))


def register(sub):
    s = sub.add_parser("search", help="find pages and pending captures by title, alias or text")
    s.add_argument("terms", nargs="+")
    s.add_argument("--in", dest="scope", choices=sorted(SCOPES), default="default",
                   help="default: wiki/ plus inbox/ (captures not compiled yet)")
    s.add_argument("--limit", type=positive, default=5)
    s.add_argument("--all-sources", action="store_true",
                   help="also list source pages that a compiled page above already cites")
    s.add_argument("--json", action="store_true")
    s.add_argument("--engine", choices=["keyword", "hybrid"], help="default: search.engine in .memex/vault.json")
    s.set_defaults(fn=cmd_search)
    s = sub.add_parser("read", help='a page by name, [[link]], alias or path; "Page#Heading" prints one section')
    s.add_argument("page", nargs="+")
    s.add_argument("--line", type=positive, help="show file line N with two neighboring lines on each side")
    s.set_defaults(fn=cmd_read)
    s = sub.add_parser("outline", help="a page's summary and headings, with section sizes")
    s.add_argument("page", nargs="+")
    s.set_defaults(fn=cmd_outline)
    s = sub.add_parser("related", help="backlinks, outlinks, cited sources and pages citing the same sources")
    s.add_argument("page", nargs="+")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=with_wiki, run=cmd_related)
    s = sub.add_parser("basis", help="print a snapshot for a saved answer's frontmatter")
    s.add_argument("pages", nargs="+", help="one argument per wiki page, quote names containing spaces")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=with_wiki, run=cmd_basis)
    for command, run, help_text in (
        ("brief", cmd_brief, "find current wiki claims and corresponding source lines, offline"),
        ("impact", cmd_impact, "follow citations and basis links to dependent pages"),
        ("review", cmd_review, "list conflicts, citation problems and changes behind saved answers"),
    ):
        s = sub.add_parser(command, help=help_text, description=help_text)
        if command != "review":
            s.add_argument("terms" if command == "brief" else "page", nargs="+")
        s.add_argument("--limit", type=positive, default=3 if command == "brief" else 20)
        s.add_argument("--json", action="store_true")
        s.set_defaults(fn=with_wiki, run=run)
