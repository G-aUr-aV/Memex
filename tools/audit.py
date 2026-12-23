#!/usr/bin/env python3
"""memex audit: is Memex earning its keep?

  memex audit [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--days N] [--json] [--lookups] [--report] [--record]

Reads Claude Code and Codex transcripts and the vault. It reports deterministic
measures for agent sessions outside the vault and the framework:
- use: lookups, captures, the duplicate gate;
- retrieval: zero-hit and partial-only queries (and what they asked for), follow-up reads;
- recall: pages opened after session start, and pages shown often but never opened;
- orientation: the files work sessions open most in each repo;
- re-discovery: the same topic captured again;
- cost: Memex's share of tokens;
- latency: time spent writing captures;
- pipeline health and a search benchmark: `meta/audit/search-benchmark.tsv` in the vault, lines of
  `query<TAB>expected page title`.

It's read-only except for:
- `--report`, which writes `meta/audit/<date>.md` in the vault;
- `--record`, which appends the key numbers to `.memex/audit.jsonl` (machine-local), so the next audit shows the trend.

Whether a lookup actually helped needs a reader. `--lookups` lists every lookup with its output, for the /audit
skill to sample and judge. Transcript adapters are best-effort; coverage and incomplete results are reported.
"""
import argparse
import datetime
import json
import os
import re
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memexlib as ml  # noqa: E402
import retrieval
import memory_audit
from evaluation import bench, comparison, review_lines
from sessions import capture_title, from_owner, memex_ops, owner_text, receipts, zstd
import recall  # noqa: E402
import audit_codex  # noqa: E402
from secretscan import redact  # noqa: E402

CHARS_PER_TOKEN_TOOL, CHARS_PER_TOKEN_PROSE = 2.4, 3.2  # calibrated on tool results; prose estimated
KEYS = ("sessions", "lookup_pct", "capture_pct", "captures", "reads", "captures_per_read", "zero_hit_pct",
        "partial_only_pct", "recall_opened_pct", "recaptured", "gate_refusals", "memex_token_pct",
        "capture_seconds_median", "bench_hit1", "bench_hit3", "bench_case_set")


def ts(s):
    try:
        return datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    out = []
    for c in content or []:
        if isinstance(c, dict) and c.get("type") == "text":
            out.append(c.get("text", ""))
        elif isinstance(c, dict) and c.get("type") == "tool_result":
            out.append(text_of(c.get("content")))
    return "\n".join(out)


def transcript_roots():
    codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    roots = [("claude", Path(os.environ.get("MEMEX_TRANSCRIPTS") or Path.home() / ".claude/projects"))]
    override = os.environ.get("MEMEX_CODEX_TRANSCRIPTS")
    roots += [("codex", Path(override))] if override else [("codex", codex / name)
                                                        for name in ("sessions", "archived_sessions")]
    return roots


def parse(fn: Path, agent="claude") -> dict:
    """One transcript: who, where, when, token usage per API call, tool calls with results, Memex hook output."""
    if agent == "codex":
        return audit_codex.parse(fn, ts)
    s = {"agent": "claude", "file": str(fn), "subagent": "/subagents/" in str(fn), "sid": None,
         "cwd": None, "first": None, "last": None, "usage": {}, "tools": [], "recall": "",
         "recalls": [], "stall": False, "block_chars": 0, "recognized": False, "warnings": []}
    uses, results = {}, {}
    for line in audit_codex.lines(fn):
        try:
            d = json.loads(line)
        except ValueError:
            s["warnings"].append("malformed JSON line")
            continue
        if not isinstance(d, dict):
            continue
        t, when = d.get("type"), ts(d["timestamp"]) if d.get("timestamp") else None
        s["recognized"] |= t in ("user", "assistant", "attachment")
        if when:
            s["first"] = when if s["first"] is None else min(s["first"], when)
            s["last"] = when if s["last"] is None else max(s["last"], when)
        s["sid"] = s["sid"] or d.get("sessionId")
        s["cwd"] = s["cwd"] or d.get("cwd")
        if t == "attachment":
            a = d.get("attachment") or {}
            if a.get("type") == "hook_success" and str(a.get("hookName", "")).startswith(("SessionStart", "UserPromptSubmit")):
                c = a.get("content") or ""
                if "## Memex: what the owner's knowledge base says" in c or "## Memex: pages that match this request" in c:
                    s["recall"] += "\n" + c
                    s["recalls"].append((when, c))
                if "Memex inbox looks stalled" in c:
                    s["stall"] = True
            elif a.get("type") == "instructions":
                for f in a.get("files") or []:
                    c = f.get("content") or ""
                    if "## Memex" in c:
                        s["block_chars"] = len(c[c.find("## Memex"):])
        elif t == "assistant":
            m = d.get("message") or {}
            mid = m.get("id") or d.get("uuid")
            u = m.get("usage") or {}
            if u:
                cur = s["usage"].setdefault(mid, {"ts": when, "in": 0, "out": 0})
                cur["in"] = max(cur["in"], (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0)
                                + (u.get("cache_creation_input_tokens") or 0))
                cur["out"] = max(cur["out"], u.get("output_tokens") or 0)
            for c in m.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_use":
                    uses[c["id"]] = {"id": c["id"], "name": c.get("name"), "input": c.get("input") or {}, "ts": when}
        elif t == "user":
            content = (d.get("message") or {}).get("content") or []
            owner = owner_text(text_of([c for c in content if isinstance(c, dict) and c.get("type") == "text"]
                                       if isinstance(content, list) else content))
            if from_owner(d):
                memory_audit.owner_prompt(s, owner, when)
            for c in content:
                if isinstance(c, dict) and c.get("type") == "tool_result":
                    results[c.get("tool_use_id")] = {"rts": when, "failed": c.get("is_error"), "text": text_of(c.get("content"))}
    for tid, u in uses.items():
        u.update(results.get(tid) or {"rts": None, "text": ""})
        u["pending"] = tid not in results
        cmd = u["input"].get("command", "") if u["name"] == "Bash" else ""
        u["memex_ops"] = memex_ops(cmd)
        u["memex"] = u["memex_ops"][0] if u["memex_ops"] else None
        u["cmd"] = cmd
        s["tools"].append(u)
    s["tools"].sort(key=lambda x: x["ts"] or 0)
    return s


def inside(path, root) -> bool:
    p, r = os.path.realpath(path), os.path.realpath(root)
    return p == r or p.startswith(r + os.sep)


def load(v: Path, since: float, until: float, coverage=None):
    coverage = coverage if coverage is not None else {}
    coverage.update({"roots": [], "unreadable": 0, "unsupported": 0, "parse_warnings": 0, "compressed": 0, "compressed_unavailable": 0})
    out = []
    seen_files = set()
    for agent, root in transcript_roots():
        coverage["roots"].append({"agent": agent, "path": str(root), "exists": root.is_dir()})
        for fn in root.rglob("*.jsonl*") if root.is_dir() else []:
            packed = fn.name.endswith(".jsonl.zst")
            if fn.is_symlink() or not (packed or fn.suffix == ".jsonl") or (packed and fn.with_suffix("").is_file()):
                continue
            key = (agent, str(fn.resolve()))
            if key in seen_files:
                continue
            seen_files.add(key)
            try:
                if fn.stat().st_mtime < since:
                    continue
                if packed and zstd is None:
                    coverage["compressed_unavailable"] += 1
                    continue
                s = parse(fn, agent)
            except OSError:
                coverage["unreadable"] += 1
                continue
            except (ValueError, TypeError, KeyError, AttributeError):
                coverage["unsupported"] += 1
                continue  # a changed transcript shape cannot break the rest of the audit
            coverage["parse_warnings"] += len(s["warnings"])
            if not s["recognized"]:
                coverage["unsupported"] += 1
                continue
            if s["first"] is None or not (since <= s["first"] < until) or not isinstance(s["cwd"], str):
                continue
            coverage["compressed"] += packed
            if inside(s["cwd"], v):
                s["kind"] = "vault"
            elif inside(s["cwd"], ml.FRAMEWORK):
                s["kind"] = "framework"
            else:
                s["kind"] = "work"
            out.append(s)
    out.sort(key=lambda s: s["first"])
    seen_tools, seen_msgs = set(), set()  # resumed and forked sessions copy history into new files
    for s in out:
        s["tools_unique"] = [t for t in s["tools"] if (s["agent"], t["id"]) not in seen_tools]
        seen_tools |= {(s["agent"], t["id"]) for t in s["tools"]}
        s["usage_unique"] = {k: u for k, u in s["usage"].items() if (s["agent"], k) not in seen_msgs}
        seen_msgs |= {(s["agent"], k) for k in s["usage"]}
    return out


def operations(tool):
    return tool.get("memex_ops") or ([tool["memex"]] if tool.get("memex") else [])


def session_key(s):
    return s.get("agent", "claude"), s["sid"] or s["file"]


def pct(a, b):
    return round(100.0 * a / b, 1) if b else None


def clean(s: str) -> str:
    """Text taken from a transcript, with secrets replaced, for the terminal, --json and the saved report."""
    return redact(str(s))[0]


def measure(sessions, v: Path) -> dict:
    work = [s for s in sessions if s["kind"] == "work"]
    main = {}
    for s in work:
        if not s["subagent"]:
            main.setdefault(session_key(s), []).append(s)
    calls = [(s, t) for s in work for t in s["tools_unique"] if t["memex"]]
    looked = {sid for sid, ss in main.items() if any(set(operations(t)) & {"search", "read", "brief"} for s in ss for t in s["tools"])}
    captured = {sid for sid, ss in main.items() if any("capture" in operations(t) for s in ss for t in s["tools"])}
    caps = [(s, t) for s, t in calls if "capture" in operations(t)]
    refused = [x for x in caps if "capture refused: Memex may already have this" in x[1]["text"]]
    written = [x for x in caps if receipts(x[1])]
    searches = [(s, t) for s, t in calls if "search" in operations(t)]
    reads = [(s, t) for s, t in calls if "read" in operations(t)]
    queries = sum(operations(t).count("search") for _, t in searches)
    zero = sum(t["text"].count("No matches for") for _, t in searches)
    partial = sum(t["text"].count("no page has every term") for _, t in searches)
    missed = {}
    for _, t in searches:
        for _, q in re.findall(r"No matches for (['\"])(.{1,80}?)\1 in ", t["text"]):
            missed[q] = missed.get(q, 0) + 1
    followed = 0
    for ss in main.values():
        ops = [op for s in ss for t in s["tools_unique"] for op in operations(t)]
        followed += "search" in ops and "read" in ops[ops.index("search") + 1:]
    # recall: did the session read a page after being shown it? Only a `memex read` that printed the page counts:
    # not a search, a failed read, a read before the page was shown, or the name appearing in another command.
    recalled = [ss for ss in main.values() if any(s["recall"] for s in ss)]
    opened, shown, used = 0, {}, {}
    for ss in recalled:
        _, offered, read = memory_audit.recall_outcomes(ss, (t for s in ss for t in s["tools"]))
        opened += bool(read)
        for p in offered:
            shown[p] = shown.get(p, 0) + 1
            used[p] = used.get(p, 0) + (p in read)
    # re-discovery: a capture whose title says what an earlier capture (from another session) already said
    recaptured, clusters = 0, {}
    earlier = []
    for s, t in sorted(written, key=lambda x: x[1]["ts"] or 0):
        if re.search(r"--action\s+(update|supersede|delete)", t["cmd"]):
            continue
        title = capture_title(t["cmd"])
        words = retrieval.content_words(title)
        hit = next((e for e in earlier if e[1] != session_key(s) and words and len(words & e[0]) / len(words) >= 0.6), None)
        if hit:
            recaptured += 1
            clusters[hit[2]] = clusters.get(hit[2], 1) + 1
        earlier.append((words, session_key(s), title))
    # cost (tokens): Memex text in context is re-read by every later API call in the same transcript
    total_in = sum(u["in"] for s in work for u in s["usage_unique"].values())
    total_out = sum(u["out"] for s in work for u in s["usage_unique"].values())
    memex_in = memex_out = 0.0
    for s in work:
        calls_ts = sorted(u["ts"] or 0 for u in s["usage_unique"].values())
        n = len(calls_ts)
        memex_in += (s["block_chars"] + len(s["recall"])) / CHARS_PER_TOKEN_PROSE * n
        for t in s["tools_unique"]:
            if not t["memex"]:
                continue
            later = sum(1 for c in calls_ts if c > (t["rts"] or t["ts"] or 0))
            size = (len(t["cmd"]) + len(t["text"])) / CHARS_PER_TOKEN_TOOL
            memex_in += size * later
            memex_out += len(t["cmd"]) / CHARS_PER_TOKEN_TOOL
    # latency: the model's time composing each capture (gap after the previous tool result)
    gaps = []
    for s, t in written:
        prev = [x["rts"] for x in s["tools"] if x["rts"] and t["ts"] and x["rts"] <= t["ts"] and x["id"] != t["id"]]
        if prev and 0 <= t["ts"] - max(prev) < 600:
            gaps.append(t["ts"] - max(prev))
    n_main = len(main)
    capture_count = sum(len(receipts(t)) for _, t in written)
    read_count = sum(operations(t).count("read") for _, t in reads)
    return {
        "sessions": n_main, "transcripts": len(work),
        "vault_sessions": len({session_key(s) for s in sessions if s["kind"] == "vault" and not s["subagent"]}),
        "lookup_sessions": len(looked), "lookup_pct": pct(len(looked), n_main),
        "capture_sessions": len(captured), "capture_pct": pct(len(captured), n_main),
        "capture_only_sessions": len(captured - looked),
        "captures": capture_count,
        "gate_refusals": sum(t["text"].count("capture refused: Memex may already have this") for _, t in refused),
        "briefs": sum(operations(t).count("brief") for _, t in calls),
        "searches": len(searches), "queries": queries, "reads": read_count,
        "captures_per_read": round(capture_count / read_count, 1) if read_count else None,
        "zero_hit_pct": pct(zero, queries), "partial_only_pct": pct(partial, queries),
        "zero_hit_queries": sorted(((clean(q), n) for q, n in missed.items()), key=lambda x: (-x[1], x[0]))[:8],
        "search_then_read_sessions": followed,
        "recall_sessions": len(recalled), "recall_opened_pct": pct(opened, len(recalled)),
        "recall_unopened": sorted(((clean(p), n) for p, n in shown.items() if n >= 3 and not used[p]),
                                  key=lambda x: (-x[1], x[0]))[:5],
        "stall_alarms": sum(1 for ss in main.values() for s in ss if s["stall"]),
        "recaptured": recaptured,
        "recaptured_topics": sorted(((clean(t), n) for t, n in clusters.items()), key=lambda x: -x[1])[:5],
        "memex_token_pct": pct(memex_in, total_in), "memex_output_pct": pct(memex_out, total_out),
        "capture_seconds_median": round(statistics.median(gaps), 1) if gaps else None,
        "capture_minutes_total": round(sum(gaps) / 60, 1),
        "incomplete_memex_calls": sum(bool(t.get("pending")) for _, t in calls),
        "unconfirmed_captures": sum(x not in written and x not in refused and not x[1].get("pending") for x in caps),
        "sessions_without_usage": sum(not any(s["usage"] for s in ss) for ss in main.values()),
    }


CODE_PATH = re.compile(r"(?<![\w./@:-])((?:[\w.@-]+/)*[\w@-][\w.@-]*\.(?:py|java|kt|scala|go|rs|rb|php|cs|c|h|cpp|swift|"
                       r"ts|tsx|js|jsx|vue|sql|xml|yml|yaml|json|toml|md|sh|gradle|properties|cfg|ini|tf|proto))(?![\w/-])")
HOT_MIN_SESSIONS, HOT_SHARE, HOT_TOP = 5, 0.2, 8


def opened_paths(tool, cwd: str):
    """Repo-relative paths a tool call read or searched: Read and Grep targets, and file names in a shell command."""
    inp = tool.get("input") if isinstance(tool.get("input"), dict) else {}
    name = str(tool.get("name") or "")
    raw = []
    if name in ("Read", "Grep"):
        raw.append(str(inp.get("file_path") or inp.get("path") or ""))
    elif tool.get("cmd") and not tool.get("memex"):
        raw += CODE_PATH.findall(re.sub(r"https?://\S+", " ", tool["cmd"]))
    out = set()
    for r in raw:
        r = os.path.expanduser(r)
        if os.path.isabs(r):
            if not inside(r, cwd) or os.path.realpath(r) == os.path.realpath(cwd):
                continue
            r = os.path.relpath(os.path.realpath(r), os.path.realpath(cwd))
        r = r[2:] if r.startswith("./") else r
        if CODE_PATH.fullmatch(r) and ".." not in r.split("/"):
            out.add(r)
    return out


def hot_files(sessions) -> dict:
    """Per repo folder: the files the most work sessions opened. A file many sessions reopen is where agents
    orient themselves, so it is worth naming on that repo's system page or playbook."""
    seen, repos = {}, {}
    for s in sessions:
        if s["kind"] != "work":
            continue
        repo, key = Path(s["cwd"]).name, session_key(s)
        repos.setdefault(repo, set()).add(key)
        for t in s["tools"]:
            for path in opened_paths(t, s["cwd"]):
                seen.setdefault((repo, path), set()).add(key)
    out = {}
    for repo, keys in repos.items():
        if len(keys) < HOT_MIN_SESSIONS:
            continue
        floor = max(3, HOT_SHARE * len(keys))
        top = sorted(((clean(p), len(k)) for (r, p), k in seen.items() if r == repo and len(k) >= floor),
                     key=lambda x: (-x[1], x[0]))[:HOT_TOP]
        if top:
            out[repo] = {"sessions": len(keys), "files": top}
    return out


def health(v: Path) -> dict:
    pages = [p for p in ml.iter_files(v / "wiki", (".md",)) if ml.rel(p) not in ml.special(v)]
    conflicts = unreviewed = systems = verified = 0
    for p in pages:
        fm, body = ml.frontmatter(p.read_text(encoding="utf-8", errors="ignore"))
        conflicts += "> [!conflict]" in body
        unreviewed += not fm.get("reviewed")
        if str(fm.get("type")) == "system" and str(fm.get("status")) not in ("superseded", "archived"):
            systems += 1
            verified += bool(fm.get("verified_on"))
    inbox = [p for p in (v / "inbox").glob("*") if p.is_file() and not p.name.startswith(".")]
    stall = recall.inbox_stall(v)
    hot = ml.git(v, "log", "-1", "--format=%cs", "--", "wiki/hot.md").stdout.strip()
    try:
        import vault as vaultmod
        backup = vaultmod.backup_age(v)
    except Exception:
        backup = None
    return {"pages": len(pages), "unreviewed": unreviewed, "open_conflicts": conflicts,
            "system_pages": systems, "system_pages_verified": verified, "inbox": len(inbox),
            "inbox_stalled_since": f"{stall[1]:%Y-%m-%d}" if stall else None, "half_filed_raw": len(ml.half_filed(v)),
            "hot_md_rewritten": hot or None, "backup_age_days": backup,
            "last_commit": ml.git(v, "log", "-1", "--format=%cs").stdout.strip() or None}


def previous(v: Path, window: str):
    f = v / ".memex" / "audit.jsonl"
    rows = []
    for line in (f.read_text(encoding="utf-8").splitlines() if f.exists() else []):
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    # Schema 2 rows cover the same agents and define the trend keys as schema 4 does; render() shows
    # a benchmark trend only for the same case set. Unversioned rows covered Claude Code alone.
    rows = [r for r in rows if r.get("window") != window and r.get("schema_version") in (2, 4)]
    return rows[-1] if rows else None


def benchmark_lines(b, trend=lambda key: "", skipped=()):
    out = []

    def bench_line(e):
        kinds = "; ".join(f"{k} {h1}/{h3}/{n}" for k, (h1, h3, n) in sorted(e["kinds"].items()))
        return ((f"; by kind (top 1/top 3/queries): {kinds}" if len(e["kinds"]) > 1 else "")
                + (f"; no-answer queries with no missing word named: {e['false_positives']}/{e['no_answer']}"
                   if e["no_answer"] else "")
                + f"; median {e['median_ms']} ms, p95 {e['p95_ms']} ms"
                + (f"; misses: {'; '.join(e['misses'][:5])}" if e["misses"] else ""))
    if b:
        out.append(f"- Search benchmark: hit@1 {b['hit1']}/{b['queries']}{trend('bench_hit1')}, hit@3 "
                   f"{b['hit3']}/{b['queries']}{trend('bench_hit3')}" + bench_line(b))
        br = b["brief"]
        out.append(f"- Briefs: hit@1 {br['hit1']}/{b['queries']}, hit@3 {br['hit3']}/{b['queries']}, "
                   f"expected page with a candidate source line {br['traced']}/{b['queries']} "
                   "(support requires human review)"
                   + (f", no missing word named on {br['unexpected_claims']}/{b['no_answer']} no-answer queries"
                      if b["no_answer"] else ""))
        if b.get("evidence"):
            ev = b["evidence"]
            out.append(f"- Expected phrase in a cited claim or displayed source on the target page: "
                       f"{ev['first']}/{ev['queries']} in its first claim, {ev['found']}/{ev['queries']} in either, "
                       f"{ev['in_source']}/{ev['queries']} in displayed source excerpts alone.")
        pr = b["prompt"]
        out.append(f"- Prompt recall (fresh session): hit@1 {pr['hit1']}/{pr['queries']}, "
                   f"hit@2 {pr['hit2']}/{pr['queries']}, unwanted suggestions on "
                   f"{pr['unwanted']}/{pr['quiet']} quiet cases.")
        out.append(f"- Search named a missing word on {b['weak_on_known']}/{b['queries']} known questions.")
        hy = b.get("hybrid")
        if hy and hy.get("unavailable"):
            out.append(f"- Hybrid search, same queries: not run ({hy['unavailable']})")
        elif hy:
            out.append(f"- Hybrid search, same queries: hit@1 {hy['hit1']}/{hy['queries']}, hit@3 "
                       f"{hy['hit3']}/{hy['queries']}" + bench_line(hy))
    if skipped:
        more = f"; and {len(skipped) - 10} more" if len(skipped) > 10 else ""
        out.append(f"- Benchmark rows skipped as invalid ({len(skipped)}), fix them in "
                   f"meta/audit/search-benchmark.tsv: {'; '.join(skipped[:10])}{more}")
    return out


def render(r: dict) -> str:
    m, h, b, p = r["metrics"], r["health"], r["bench"], r["previous"]

    def trend(key, unit=""):
        if not p or p.get(key) is None or m.get(key) is None:
            return ""
        if key.startswith("bench_") and p.get("bench_case_set") != m.get("bench_case_set"):
            return ""
        return f" (was {p[key]}{unit} in {p['window']})"

    def val(x, unit=""):
        return "n/a" if x is None else f"{x}{unit}"
    out = [f"# Memex audit {r['generated']} · sessions started {r['window']}", "",
           "## Use", f"- Work sessions: {m['sessions']} ({m['transcripts']} transcripts with subagents); vault upkeep "
           f"sessions: {m['vault_sessions']}",
           f"- Looked something up: {m['lookup_sessions']} ({val(m['lookup_pct'], '%')}){trend('lookup_pct', '%')}; "
           f"attempted capture: {m['capture_sessions']} ({val(m['capture_pct'], '%')}){trend('capture_pct', '%')}; attempted "
           f"without looking anything up: {m['capture_only_sessions']}",
           f"- Captures written: {m['captures']}{trend('captures')}; refused by the duplicate gate: "
           f"{m['gate_refusals']}; full page reads: {m['reads']}; captures per read: {val(m['captures_per_read'])}"
           f"{trend('captures_per_read')}",
           "", "## Retrieval", f"- Evidence briefs requested: {m['briefs']}",
           f"- Search queries: {m['queries']}; no hits: {val(m['zero_hit_pct'], '%')}{trend('zero_hit_pct', '%')}; "
           f"only partial matches: {val(m['partial_only_pct'], '%')}{trend('partial_only_pct', '%')}; sessions that "
           f"read a page after searching: {m['search_then_read_sessions']}",
           f"- Recall: {m['recall_sessions']} sessions were shown pages; read one of them afterwards: "
           f"{val(m['recall_opened_pct'], '%')}{trend('recall_opened_pct', '%')}; stall alarms shown: {m['stall_alarms']}"]
    if m.get("zero_hit_queries"):
        out.append("- Searched for and not found: " + "; ".join(f"{q!r}" + (f" (x{n})" if n > 1 else "")
                                                               for q, n in m["zero_hit_queries"]))
    if m.get("recall_unopened"):
        out.append("- Shown at session start or on a prompt, never opened: "
                   + ", ".join(f"[[{p}]] ({n} sessions)" for p, n in m["recall_unopened"]))
    if "interactive" in r:
        out += ["", *memory_audit.lines(r["interactive"]), ""]
    out.extend(benchmark_lines(b, trend, r.get("bench_skipped", ())))
    out += ["", "## Re-discovery",
            f"- Captures repeating an earlier capture from another session: {m['recaptured']}{trend('recaptured')}"
            + (f"; top: {', '.join(f'{t} (x{n})' for t, n in m['recaptured_topics'])}" if m["recaptured_topics"] else ""),
            *(["", "## Orientation (files most work sessions opened)"]
              + [f"- {repo} ({h['sessions']} sessions): " + ", ".join(f"`{p}` ({n})" for p, n in h["files"])
                 for repo, h in sorted(m["hot_files"].items(), key=lambda x: -x[1]["sessions"])]
              if m.get("hot_files") else []),
            "", "## Cost and latency",
            f"- Memex share of input-side tokens: ≈{val(m['memex_token_pct'], '%')}{trend('memex_token_pct', '%')}; "
            f"of output tokens: ≈{val(m['memex_output_pct'], '%')}",
            f"- Time spent writing captures: median {val(m['capture_seconds_median'], ' s')} each, "
            f"{m['capture_minutes_total']} min in total",
            "", "## Agent coverage",
            *[f"- {agent}: {metrics['sessions']} work sessions, {metrics['queries']} search queries, "
              f"{metrics['reads']} reads, {metrics['captures']} captures, "
              f"{metrics['incomplete_memex_calls']} incomplete Memex calls, "
              f"{metrics['unconfirmed_captures']} unconfirmed captures, "
              f"{metrics['sessions_without_usage']} sessions without token usage"
              for agent, metrics in r.get("agents", {}).items()],
            f"- Compressed transcripts: {r['coverage']['compressed']} included, "
            f"{r['coverage']['compressed_unavailable']} skipped for lack of Python compression.zstd.",
            f"- Transcript coverage: {r.get('coverage', {}).get('unsupported', 0)} unsupported, "
            f"{r.get('coverage', {}).get('unreadable', 0)} unreadable, "
            f"{r.get('coverage', {}).get('parse_warnings', 0)} parse warnings. "
            "Token shares and capture latency are estimates; incomplete results do not prove success.",
            "", "## Pipeline (now)",
            f"- Inbox: {h['inbox']} item(s)" + (f", STALLED since {h['inbox_stalled_since']}" if h["inbox_stalled_since"] else "")
            + (f"; {h['half_filed_raw']} raw file(s) filed but not committed" if h["half_filed_raw"] else "")
            + f"; last vault commit {h['last_commit']}",
            f"- Pages: {h['pages']}; unreviewed by the owner: {h['unreviewed']}; open conflicts: {h['open_conflicts']}; "
            f"system pages verified against code: {h['system_pages_verified']}/{h['system_pages']}",
            f"- hot.md last rewritten: {h['hot_md_rewritten'] or 'never'}; backup: "
            + ("none" if h["backup_age_days"] is None else f"{h['backup_age_days']} days old")]
    out += ["", "Queries that found nothing, pages shown but not read and the most-opened files are what sessions did, "
            "listed as leads to check: the audit can't see why. Whether lookups actually helped needs a reader: "
            "`memex audit --lookups` lists them for /audit to judge."]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="memex audit")
    ap.add_argument("--benchmark-only", action="store_true",
                    help="evaluate keyword search, cited evidence and prompt recall offline, without transcripts or writes")
    ap.add_argument("--hybrid", action="store_true",
                    help="also test the local vector engine in benchmark mode. Fail if unavailable")
    selection = ap.add_mutually_exclusive_group()
    selection.add_argument("--suite", help="benchmark only the selected split (default all, original rows are legacy)")
    selection.add_argument("--holdout", type=Path, metavar="FILE.tsv",
                           help="evaluate a separate set of questions absent from the usual benchmark")
    ap.add_argument("--compare", type=Path, help="compare each check with a JSON baseline")
    ap.add_argument("--strict", action="store_true",
                    help="fail even on first-place losses with retained matches after the corpus changes")
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--days", type=int)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--lookups", action="store_true", help="list every lookup in the window with its output")
    ap.add_argument("--report", action="store_true", help="also write meta/audit/<date>.md in the vault")
    ap.add_argument("--record", action="store_true", help="append the key numbers to .memex/audit.jsonl")
    a = ap.parse_args(argv)
    if a.strict and not a.compare:
        ap.error("--strict requires --compare")
    v = ml.vault()
    if a.benchmark_only:
        if a.since or a.until or a.days is not None or a.lookups or a.report or a.record:
            ap.error("--benchmark-only accepts only --json, --suite, --holdout, --hybrid, --compare and --strict")
        skipped = [] if a.holdout is None else None  # a holdout stays all-or-nothing
        try:
            result = bench(v, benchmark_only=True, suite=a.suite, hybrid=a.hybrid, holdout=a.holdout, skipped=skipped)
            if not result and (skipped or a.suite or a.holdout or a.compare or a.hybrid):
                ap.error("no benchmark cases selected" + ("; invalid rows skipped: " + "; ".join(skipped)
                                                          if skipped else ""))
            if a.compare:
                baseline = json.loads(a.compare.read_text(encoding="utf-8"))
                result.update(comparison(baseline, result, strict=a.strict))
        except (ValueError, OSError) as e:
            ap.error(clean(str(e)))
        if a.json:
            print(json.dumps(result, indent=2))
        elif result:
            if a.holdout:
                print("Holdout only. Line numbers refer to the separate TSV.")
            print("\n".join([*benchmark_lines(result, skipped=skipped), *review_lines(result)]))
            if a.compare:
                print("Benchmark cases changed." if result["case_set_changed"] else "Same benchmark cases.")
                if "corpus_changed" not in result:
                    print("Search corpus fingerprint unavailable. All losses fail the comparison.")
                elif result["corpus_changed"]:
                    print("Search corpus changed. Compare both versions on the same wiki and inbox to isolate code changes.")
                else:
                    print("Same search corpus.")
                rank_only, moved = set(result["rank_only"]), set(result["explained"])
                print(f"{len(result['regressions'])} case(s) with losses or missing, {len(rank_only)} rank only, "
                      f"{len(moved)} of them after a page added or edited since the baseline")
                for line in result["regressions"]:
                    print(line + (" (rank only, a changed page explains it)" if line in moved else
                                  " (rank only, no changed page explains it)" if line in rank_only else ""))
                print(f"{len(result['improvements'])} case(s) with gains", *result["improvements"], sep="\n")
                print("Comparison failed." if result["failed"] else "Comparison passed.")
        else:
            print("No benchmark rows in meta/audit/search-benchmark.tsv")
        return int(result["failed"]) if a.compare else 0
    if a.suite or a.holdout or a.compare or a.hybrid:
        ap.error("--suite, --holdout, --hybrid and --compare require --benchmark-only")
    if a.days is None:
        a.days = 14
    today = datetime.date.today()
    until = datetime.date.fromisoformat(a.until) if a.until else today
    since = datetime.date.fromisoformat(a.since) if a.since else until - datetime.timedelta(days=a.days - 1)
    start = datetime.datetime.combine(since, datetime.time()).timestamp()
    end = datetime.datetime.combine(until + datetime.timedelta(days=1), datetime.time()).timestamp()
    window = f"{since.isoformat()}..{until.isoformat()}"
    coverage = {}
    sessions = load(v, start, end, coverage)
    if a.lookups:
        for s in sessions:
            if s["kind"] != "work":
                continue
            for t in s["tools_unique"]:
                if set(operations(t)) & {"search", "read", "brief"}:
                    when = datetime.datetime.fromtimestamp(t["ts"]).strftime("%Y-%m-%d %H:%M") if t["ts"] else "?"
                    cmd, output = redact(t["cmd"])[0][:400], redact(t["text"])[0][:1200]
                    excerpt = f"## {when} {s['agent']} {Path(s['cwd']).name} · {s['file']} · tool {t['id']}\n$ {cmd}\n{output}\n"
                    print(redact(excerpt)[0])
        return 0
    m = measure(sessions, v)
    m["hot_files"] = hot_files(sessions)
    skipped = []  # invalid rows are reported, never a reason to lose the week's record
    try:
        b = bench(v, skipped=skipped)
    except ValueError as e:
        ap.error(clean(str(e)))
    m["bench_hit1"], m["bench_hit3"] = (b["hit1"], b["hit3"]) if b else (None, None)
    m["bench_case_set"] = b["case_set"] if b else None
    r = {"interactive": memory_audit.interactive(sessions, v), "generated": today.isoformat(), "window": window,
         "metrics": m, "health": health(v), "bench": b,
         "previous": previous(v, window), "coverage": coverage, "bench_skipped": skipped,
         "agents": {agent: measure([s for s in sessions if s["agent"] == agent], v)
                    for agent in ("claude", "codex")}}
    if a.json:
        print(json.dumps(r, indent=2, default=str))
    else:
        print(render(r))
    if a.report:
        dest = v / "meta" / "audit" / f"{today.isoformat()}.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("---\ntype: audit-report\n---\n" + render(r) + "\n", encoding="utf-8")
        print(f"report written: {ml.rel(dest)}")
    if a.record:
        line = {"date": today.isoformat(), "window": window, "schema_version": 4,
                "interactive": {k: value for k, value in r["interactive"].items() if k != "review"},
                "agent_coverage": ["claude", "codex"], **{k: m.get(k) for k in KEYS}}
        with open(v / ".memex" / "audit.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
        print("recorded in .memex/audit.jsonl")
    return 0


if __name__ == "__main__":
    sys.exit(main())
