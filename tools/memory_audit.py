"""Interactive work only. Connect observed capture receipts to today's wiki without storing transcripts."""
from collections import defaultdict
import datetime
from pathlib import Path
import re

from knowledge import Wiki
import memexlib as ml
from retrieval import is_source
from secretscan import redact
from sessions import DECISION_CUE, MEMORY_CUE, capture_title, load, receipts

PAGE = re.compile(r"^- \[\[([^\]\n]+)\]\]", re.M)
READ_HEADER = re.compile(r"<!-- ([^\n#]+?\.md)(?:#[^\n]*)? -->")
EVIDENCE = re.compile(r"\b(?:git commit|gh (?:pr merge|release create)|apply_patch)\b|\*\*\* (?:Add|Update|Delete) File:")


def trace(v, names):
    """Conservative join by unique basename. Ambiguous and renamed sources get no credit."""
    counts = dict(distinct=len(names), inbox=0, raw=0, linked=0, unresolved=0)
    if not names:
        return counts
    wiki = Wiki(v)
    paths = defaultdict(list)
    for p in ml.iter_files(v / "raw", (".md",)):
        if p.name in names and not p.is_symlink():
            paths[p.name].append(ml.rel(p, v))
    for name in names:
        inbox = v / "inbox" / name
        present = inbox.is_file() and not inbox.is_symlink()
        if len(paths[name]) + present != 1:
            counts["unresolved"] += 1
        elif present:
            counts["inbox"] += 1
        else:
            counts["raw"] += 1
            counts["linked"] += any(not is_source(wiki.pages[p]) for p in wiki.citing[paths[name][0]])
    return counts


WRITE_DENIED = re.compile(r"(?:OSError: \[Errno 30\]|PermissionError: \[Errno (?:1|13)\]|"
                          r"capture unconfirmed: inbox read-only)")


def capture_outcomes(calls, metric):
    """Pair only explicit same-title retries in the same thread. No titles go into the report."""
    confirmed = set()
    unresolved = False
    for t in sorted(calls, key=lambda t: t["ts"] or 0, reverse=True):
        attempts = t["memex_ops"].count("capture")
        if not attempts:
            continue
        metric["attempts"] += attempts
        title = capture_title(t["cmd"]) if attempts == 1 else ""
        missing = attempts - len(receipts(t))
        if not missing:
            if title:
                confirmed.add(title)
            continue
        refused = min(missing, t["text"].count("capture refused: Memex may already have this"))
        metric["duplicate_refusals"] += refused
        if refused == missing:
            continue
        metric["unconfirmed"] += missing - refused
        if WRITE_DENIED.search(t["text"]):
            metric["write_denied"] += 1
        if title and title in confirmed:
            metric["retried"] += 1
        else:
            unresolved = True
    return unresolved


def owner_prompt(session, text, when):
    """Store a timestamp and cue flags only. Wording is never proof of a decision."""
    if not text:
        return
    session["has_prompt"] = True
    if MEMORY_CUE.search(text):
        session["memory_cue"] = True
    if when is not None:
        session.setdefault("turns", []).append((when, bool(DECISION_CUE.search(text))))


def decision_gaps(group, calls, metric):
    """A receipt in an earlier or later turn cannot establish coverage of this one."""
    turns = sorted({turn for s in group for turn in s.get("turns", [])})
    saved = [t["ts"] for t in calls if t["ts"] is not None and receipts(t)]
    gaps = []
    for i, (when, decision) in enumerate(turns):
        if not decision:
            continue
        metric["decision_turns"] += 1
        end = turns[i + 1][0] if i + 1 < len(turns) else float("inf")
        if not any(when <= ts < end for ts in saved):
            gaps.append(when)
    metric["decision_without_receipt"] += len(gaps)
    return gaps


def recall_outcomes(group, calls):
    """Only a completed read showing a page header after that page was offered counts."""
    first, stages = {}, set()
    for session in group:
        events = session.get("recalls") or [(None, session.get("recall", ""))]
        for when, message in events:
            for title in PAGE.findall(message):
                stages.add("prompt" if "## Memex: pages that match" in message else "start")
                first[title] = min(when or 0, first.get(title, float("inf")))
    opened = set()
    for t in calls:
        if "read" not in t.get("memex_ops", [t.get("memex")]) or t.get("pending") or t.get("failed"):
            continue
        for path in READ_HEADER.findall(t["text"]):
            title = Path(path).stem
            if title in first and first[title] <= (t["ts"] or 0):
                opened.add(title)
    return stages, set(first), opened


def interactive(transcripts, v):
    """Ignore empty starts, forks marked as subagents and scheduler runs. Count each main thread once."""
    groups = defaultdict(list)
    for s in transcripts:
        if s["kind"] == "work" and not s["subagent"] and not s.get("automation"):
            groups[(s["agent"], s["sid"] or s["file"])].append(s)
    ledger = {(r.get("agent"), r["session_id"]): r for r in load(v)}
    metric = dict(sessions=0, with_tools=0, with_warnings=0, lookup=0, start=0, prompt=0, recalled=0, opened=0,
                  attempted=0, confirmed=0, receipts=0, recorded=0, harvested=0,
                  lookup_without_cue=0, capture_without_cue=0, attempts=0, unconfirmed=0,
                  duplicate_refusals=0, write_denied=0, retried=0, decision_turns=0, decision_without_receipt=0)
    names, leads = set(), []
    for key, group in groups.items():
        if not any(s.get("has_prompt") for s in group):
            continue
        metric["sessions"] += 1
        metric["with_warnings"] += any(s.get("warnings") for s in group)
        record = ledger.get(key)
        metric["recorded"] += bool(record)
        metric["harvested"] += bool(record and record.get("harvested"))
        calls = [t for s in group for t in s["tools_unique"]]
        metric["with_tools"] += bool(calls)
        operations = {op for t in calls for op in t["memex_ops"]}
        lookup = bool(operations & {"search", "read", "brief"})
        no_cue = not any(s.get("memory_cue") for s in group)
        metric["lookup"] += lookup
        metric["lookup_without_cue"] += lookup and no_cue
        types, shown, opened = recall_outcomes(group, calls)
        metric["start"] += "start" in types
        metric["prompt"] += "prompt" in types
        metric["recalled"] += bool(shown)
        metric["opened"] += bool(opened)
        written = [name for t in calls for name in receipts(t)]
        metric["attempted"] += "capture" in operations
        metric["confirmed"] += bool(written)
        metric["receipts"] += len(written)
        metric["capture_without_cue"] += bool(written) and no_cue
        names.update(written)
        unresolved = capture_outcomes(calls, metric)
        gaps = decision_gaps(group, calls, metric)
        if (written and not unresolved and not gaps) or (record and record.get("harvested")):
            continue
        # A lead for human review, never permission to ingest. No prompt, tool text or answer in reports.
        changed = any(s.get("changed") for s in group) or any(
            EVIDENCE.search(t["cmd"]) or t["name"] in ("apply_patch", "Edit", "MultiEdit", "Write") or
            (isinstance(t["input"], str) and "*** Begin Patch" in t["input"]) for t in calls)
        tested = lookup and any(s.get("tested") for s in group)
        reason = ("capture unconfirmed" if unresolved else
                  f"{len(gaps)} possible decision(s) without a same-turn receipt" if gaps else
                  "change activity" if changed else "lookup and successful tests" if tested else "")
        if reason:
            s = group[0]
            date = datetime.date.fromtimestamp(gaps[-1] if gaps else s["first"])
            ref = redact(s["sid"])[0][:max(12, len(record["ref"]))] if record else "unrecorded"
            leads.append(dict(date=date.isoformat(), project=redact(Path(s["cwd"]).name)[0], reason=reason, session=ref))
    return dict(metric, sources=trace(v, names), review=leads)


def lines(m):
    yield "## Interactive work (observed owner prompts, excluding automated and child sessions)"
    yield (f"- {m['sessions']} sessions, {m['with_tools']} with tools, {m['lookup']} with lookups. "
           f"Recall in {m['recalled']} ({m['start']} at startup, {m['prompt']} on prompts, may overlap). "
           f"{m['opened']} subsequently opened a shown page.")
    if m["with_warnings"]:
        yield f"- {m['with_warnings']} interactive sessions had parse warnings. Activity may be undercounted."
    yield (f"- With no explicit memory cue detected in the thread, {m['lookup_without_cue']} sessions looked up "
           f"knowledge and {m['capture_without_cue']} saved something. Wording is a proxy for owner assistance.")
    yield (f"- {m['attempts']} capture attempts, {m['duplicate_refusals']} duplicate refusals and "
           f"{m['unconfirmed']} without a receipt or duplicate refusal. {m['write_denied']} showed access errors. "
           f"{m['retried']} had a later same-title receipt.")
    s = m["sources"]
    yield (f"- {m['attempted']} sessions attempted capture, {m['confirmed']} produced {m['receipts']} receipts. "
           f"Of {s['distinct']} distinct filenames, {s['inbox']} still in inbox, {s['raw']} in raw "
           f"({s['linked']} linked by compiled pages), {s['unresolved']} unresolved.")
    yield (f"- {m['recorded']} recorded at session end, {m['harvested']} marked processed. "
           "An exit record alone saves no findings. A link does not establish support.")
    yield (f"- {m['decision_turns']} turns used decision or preference wording. "
           f"{m['decision_without_receipt']} had no same-turn receipt. Check later coverage before saving.")
    for item in m["review"][:10]:
        yield (f"- Review lead · {item['date']} · {item['project']} · {item['session']} · "
               f"{item['reason']}")
