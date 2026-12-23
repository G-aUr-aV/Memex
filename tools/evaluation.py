"""Row-level evaluation of discovery, evidence and automatic prompt selection."""
import hashlib
import json
from pathlib import Path
import statistics
import time
from typing import NamedTuple

from brief import brief
from knowledge import Wiki
import memexlib as ml
import recall
import retrieval
from secretscan import redact


class Case(NamedTuple):
    line: int
    query: str
    page: str
    kind: str
    suite: str
    prompt: str
    evidence: str = ""

    def key(self):
        # Stable across line moves. The comparison need not retain prompts or personal page names.
        return hashlib.sha256(json.dumps(self[1:]).encode()).hexdigest()


def cases(v, suite=None, *, holdout=None, skipped=None):
    """Benchmark rows. With a `skipped` list, an invalid row is noted there instead of failing the run."""
    path = holdout if holdout is not None else v / "meta/audit/search-benchmark.tsv"
    if not path.is_file() or path.is_symlink():
        if holdout is not None:
            raise ValueError("holdout must be a regular TSV file")
        return
    # A different suite name or target must not turn a known question into
    # a new example. Semantic overlap still needs independent human review.
    def question(text):
        return tuple(retrieval.WORD.findall(text.casefold()))

    if holdout is not None:
        known = {question(c.query) for c in cases(v)}  # strict: a malformed row may still hold a seen question
    seen = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            fields = [s.strip() for s in line.split("\t")]
            if len(fields) < 2 or not all(fields[:2]) or len(fields) > 6:
                raise ValueError(f"invalid benchmark row at line {number}, expected 2–6 tab-separated columns")
            query, page, kind, split, prompt, evidence = fields + [""] * (6 - len(fields))
            if holdout is not None:
                key = question(query)
                if not key or key in known:
                    raise ValueError(f"empty or repeated holdout question at line {number} (including benchmark overlap)")
            if evidence and (page == "-" or not retrieval.words(evidence)):
                raise ValueError(f"invalid evidence target on benchmark line {number}")
            case = Case(number, query, page, kind or ("none" if page == "-" else "known"),
                        split or "legacy", prompt or page, evidence)
            if case.key() in seen:
                raise ValueError(f"duplicate benchmark case on line {number}")
        except ValueError as e:
            if skipped is None:
                raise
            skipped.append(str(e))
            continue
        if holdout is not None:
            known.add(key)
        seen.add(case.key())
        if not suite or suite == case.suite:
            yield case


def engine(v, rows, name, grades, corpus, *, blind=False, firsts=None):
    vecs = None
    if name == "hybrid":
        import vectors
        try:
            vecs, _ = vectors.refresh(v, ml.feature("search", v), corpus, inline=True, persist=False)
        except vectors.Unavailable as e:
            return {"unavailable": str(e)}
    hit1 = hit3 = false_pos = warned = 0
    misses, kinds, took = [], {}, []
    for i, (case, grade) in enumerate(zip(rows, grades)):
        start = time.perf_counter()
        terms, hits, _, fallback = retrieval.search(v, case.query, "default", name, corpus=corpus, vecs=vecs)
        hits, _ = retrieval.fold_covered(hits)
        weak = not hits or bool(retrieval.missing(terms, corpus, case.query))
        took.append(time.perf_counter() - start)
        if fallback:
            return {"unavailable": fallback}
        if firsts is not None and hits:
            firsts[i]["search1"] = hits[0][1]["path"]
        if case.page == "-":
            false_pos += not weak
            grade["warned_or_empty"] = weak
            continue
        titles = [d["title"] for _, d in hits]
        rank = titles.index(case.page) + 1 if case.page in titles else None
        first, three = rank == 1, bool(rank and rank <= 3)
        grade.update(search1=first, search3=three, confident_hit=three and not weak)
        k = kinds.setdefault(case.kind, [0, 0, 0])
        k[0] += first
        k[1] += three
        k[2] += 1
        hit1 += first
        hit3 += three
        warned += weak
        if not three:
            label = f"line {case.line}" if blind else redact(f"{case.query!r} → {case.page}")[0]
            misses.append(f"{label} (rank {rank or '-'})")
    took.sort()
    return {"queries": sum(c.page != "-" for c in rows), "hit1": hit1, "hit3": hit3, "misses": misses,
            "kinds": kinds, "no_answer": sum(c.page == "-" for c in rows), "false_positives": false_pos,
            "weak_on_known": warned, "median_ms": round(statistics.median(took) * 1000),
            "p95_ms": round(took[int(0.95 * (len(took) - 1))] * 1000)}


def contains_evidence(claim, expected, *, source_only=False):
    """Look for a contiguous phrase in shown prose, never in a citation filename.
    This is a passage retrieval check. Human review still decides whether it supports the claim.
    """
    sources = [source["text"] for source in claim["sources"] if "line" in source]
    if not sources:
        return False
    passages = sources if source_only else [claim["text"], *sources]
    needle = retrieval.words(expected)
    # Bare links and aliased citations can both leak an answer from a filename.
    return any(retrieval.phrase_in(retrieval.words(retrieval.DESTINATION.sub(" ", ml.LINK.sub(" ", s))), needle)
               for s in passages)


def bench(v: Path, benchmark_only=False, suite=None, hybrid=False, holdout=None, skipped=None):
    if holdout is not None and (suite is not None or not benchmark_only):
        raise ValueError("use --holdout only in benchmark mode without --suite")
    rows = list(cases(v, suite, holdout=holdout, skipped=skipped))
    if not rows:
        return None
    grades = [{} for _ in rows]
    firsts = [{} for _ in rows]  # the page each check put first, so --compare can tell what moved
    corpus = list(retrieval.docs(v, "default"))
    result = engine(v, rows, "keyword", grades, corpus, blind=holdout is not None, firsts=firsts)
    if skipped:
        result["skipped"] = list(skipped)
    if holdout is not None:
        result["holdout"] = True
    keys = [row.key() for row in rows]
    result["case_set"] = hashlib.sha256("".join(sorted(keys)).encode()).hexdigest()
    wiki = Wiki(v)
    index = recall.prompt_pages(v)
    for case, grade, first in zip(rows, grades, firsts):
        answer = brief(wiki, case.query, 3)
        pages = answer["pages"]
        if pages:
            first["brief1"] = pages[0]["path"]
        if case.page == "-":
            grade["abstained"] = bool(answer["missing"]) or not any(p["claims"] for p in pages)
        else:
            page = next((p for p in pages if Path(p["path"]).stem == case.page), None)
            grade.update(brief1=bool(page and page is pages[0]), brief3=bool(page),
                         traced=bool(page and any("line" in ref for c in page["claims"] for ref in c["sources"])))
            if case.evidence:
                claims = page["claims"] if page else []
                found = [contains_evidence(c, case.evidence) for c in claims]
                grade.update(evidence1=bool(found and found[0]), evidence=any(found),
                             source_phrase=any(contains_evidence(c, case.evidence, source_only=True) for c in claims))
        picks = recall.prompt_matches(v, case.query, index=index)[:recall.PROMPT_MAX_PAGES]
        titles = [d["title"] for d in picks]
        if picks:
            first["prompt1"] = picks[0]["path"]
        if case.prompt == "-":
            grade["quiet"] = not titles
        else:
            grade.update(prompt1=case.prompt in titles[:1], prompt2=case.prompt in titles)

    def total(key):
        return sum(g.get(key, False) for g in grades)

    result["brief"] = dict(hit1=total("brief1"), hit3=total("brief3"), traced=total("traced"),
                           unexpected_claims=result["no_answer"] - total("abstained"))
    details = sum(bool(c.evidence) for c in rows)
    if details:
        result["evidence"] = dict(queries=details, first=total("evidence1"), found=total("evidence"),
                                  in_source=total("source_phrase"))
    quiet = sum(c.prompt == "-" for c in rows)
    result["prompt"] = dict(queries=len(rows) - quiet, hit1=total("prompt1"), hit2=total("prompt2"),
                            quiet=quiet, unwanted=quiet - total("quiet"))
    if hybrid or (not benchmark_only and (ml.feature("search", v)["engine"] == "hybrid"
                                           or (v / ".memex/vectors.json").exists())):
        extra, more = [{} for _ in rows], [{} for _ in rows]
        result["hybrid"] = engine(v, rows, "hybrid", extra, corpus, blind=holdout is not None, firsts=more)
        if hybrid and "unavailable" in result["hybrid"]:
            raise ValueError("hybrid benchmark unavailable: " + result["hybrid"]["unavailable"])
        for grade, other, first, page in zip(grades, extra, firsts, more):
            grade.update({"hybrid_" + key: value for key, value in other.items()})
            first.update({"hybrid_" + key: value for key, value in page.items()})
    if benchmark_only:
        # Separate wiki and inbox drift from edits to the questions. Hash the
        # already loaded inputs in path order, independent of ranking or engine.
        digest, prints = hashlib.sha256(), {}
        for doc in sorted(corpus, key=lambda d: d["path"]):
            data = json.dumps([doc["path"], doc["fm"], doc["body"]], sort_keys=True).encode()
            digest.update(data)
            prints[doc["path"]] = hashlib.sha256(data).hexdigest()[:16]
        result["corpus"] = digest.hexdigest()
        # Fingerprints of path and content only: no page names or questions leave the run.
        result["pages"] = sorted(prints.values())
        result["cases"] = [{"line": c.line, "key": k, "checks": g,
                            "first": {check: prints.get(path) for check, path in f.items()},
                            "target": sorted(prints[d["path"]] for d in corpus if d["title"] == c.page)}
                           for c, k, g, f in zip(rows, keys, grades, firsts)]
    return result


def review_lines(result):
    """Make misses inspectable from the terminal without printing private questions."""
    failures = {}
    for row in result.get("cases", []):
        for check, passed in row["checks"].items():
            if not passed:
                failures.setdefault(check, []).append(str(row["line"]))
    for check, lines in failures.items():
        more = f" and {len(lines) - 10} more" if len(lines) > 10 else ""
        yield f"- Review {check} on TSV lines {', '.join(lines[:10])}{more}."


# Losing first place is a rank change only if the same target is still
# available within the measured window. All other losses remain failures.
FALLBACK = {"search1": "search3", "hybrid_search1": "hybrid_search3", "brief1": "brief3",
            "evidence1": "evidence", "prompt1": "prompt2"}


def explained(case, check, before):
    """A page added or edited since the baseline can explain a rank change: the one now first, or the
    expected page itself. An unchanged page overtaking an unchanged target points at the ranking code."""
    pages = [(case.get("first") or {}).get(check), *(case.get("target") or [])]
    return any(isinstance(p, str) and p not in before for p in pages)


def comparison(previous, current, *, strict=False):
    """Keep gains and losses independent. Only a page changed since the baseline can soften a rank loss."""
    if not isinstance(previous, dict) or not isinstance(previous.get("cases"), list) or not previous["cases"]:
        raise ValueError("expected a baseline from memex audit --benchmark-only --json")
    lookup = {case["key"]: case for case in current["cases"]}
    before = previous.get("pages")
    if before is not None and not (isinstance(before, list) and all(isinstance(p, str) for p in before)):
        raise ValueError("invalid baseline pages")
    before = set(before) if before is not None else None
    seen = set()
    lost, rank_only, moved, gained = [], [], [], []
    for old in previous["cases"]:
        if not isinstance(old, dict) or not isinstance(old.get("line"), int) or not isinstance(old.get("key"), str):
            raise ValueError("invalid baseline case")
        if old["key"] in seen:
            raise ValueError(f"duplicate baseline case on line {old['line']}")
        seen.add(old["key"])
        new = lookup.get(old["key"])
        if not new:
            lost.append(f"baseline line {old['line']} missing or changed")
            continue
        checks = old.get("checks")
        if (not isinstance(checks, dict) or checks.keys() != new["checks"].keys()
                or not all(isinstance(value, bool) for value in checks.values())):
            raise ValueError(f"incompatible checks on baseline line {old['line']}. Use the same --hybrid setting")
        now = new["checks"]
        failed = [key for key, ok in checks.items() if ok and not now[key]]
        improved = [key for key, ok in checks.items() if not ok and now[key]]
        if failed:
            lost.append(f"line {new['line']} lost {', '.join(failed)}")
            if all(k in FALLBACK and checks.get(FALLBACK[k]) and now.get(FALLBACK[k]) for k in failed):
                rank_only.append(lost[-1])
                if before is not None and all(explained(new, k, before) for k in failed):
                    moved.append(lost[-1])
        if improved:
            gained.append(f"line {new['line']} gained {', '.join(improved)}")

    changes = dict(regressions=lost, rank_only=rank_only, explained=moved, improvements=gained,
                   case_set_changed=seen != lookup.keys())
    if all(isinstance(r.get("corpus"), str) and r["corpus"] for r in (previous, current)):
        changes["corpus_changed"] = previous["corpus"] != current["corpus"]
    # Missing fingerprints, changed questions or an explicit strict run
    # preserve the original gate, even for first-place movement alone.
    allow_drift = not strict and not changes["case_set_changed"] and changes.get("corpus_changed", False)
    changes["failed"] = bool(lost) and (not allow_drift or len(moved) < len(lost))
    return changes


def compare(previous, current):
    """Return every lost check for callers using the original strict comparison."""
    return comparison(previous, current)["regressions"]
