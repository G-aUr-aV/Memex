"""Session ledger and transcript digests for /harvest (stdlib only).

The global SessionEnd hook (`memex hook session-end`) appends one line per agent session run outside the
vault to <vault>/.memex/sessions.jsonl. /harvest turns each worthwhile session into a digest: each turn's
prompt and the agent's last words in that turn, the files changed, commands and commits, *extracted* from
the transcript and never summarized, with secrets redacted. It files that as a raw source and compiles what's durable.

Transcripts: Claude Code (~/.claude/projects/<project>/<session>.jsonl) and Codex (~/.codex/sessions/…jsonl).
Both are read best-effort: unknown line shapes are skipped, never fatal.
"""
import datetime
import fcntl
import fnmatch
import json
import os
import re
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memexlib as ml  # noqa: E402
from markdown_notes import FENCE  # noqa: E402
from secretscan import redact  # noqa: E402

try:
    from compression import zstd  # Python 3.14+, optional on some builds
except ImportError:
    zstd = None

LEDGER = Path(".memex") / "sessions.jsonl"
MAX_PROMPTS, MAX_COMMANDS, MAX_FILES, MAX_PROMPT_CHARS, MAX_ANSWER_CHARS, MAX_FINAL_CHARS = 100, 40, 60, 1500, 4000, 4000
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "write_file"}
SHELL_TOOLS = {"Bash", "shell", "exec_command", "local_shell", "local_shell_call", "terminal", "container.exec"}
WRAPPER = re.compile(r"^\s*<(system-reminder|command-name|command-message|command-args|local-command-stdout|"
                     r"local-command-caveat|user-prompt-submit-hook|environment_context|user_instructions|"
                     r"permissions instructions|task-notification)\b")
PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.M)
OPEN_TAG = re.compile(r"^\s*<([A-Za-z_][\w-]*)[^>]*>")
# Codex "code mode": tools are called from JavaScript, e.g. tools.exec_command({cmd:"…", workdir:"…"})
JS_CMD = re.compile(r"exec_command\s*\(\s*\{[^{}]*?\bcmd\s*:\s*(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`[^`]*`)", re.S)
JS_CALL = re.compile(r"\b(?:exec_command|apply_patch|write_stdin|web__run)\s*\(")
BAD_NAME = re.compile(r"[:\\/#^\[\]|*?\"<>]")


def now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


# ---------- ledger ----------

def repo_of(cwd) -> str:
    top = ml.repo_top(Path(cwd)) if cwd else None
    return (top or Path(cwd or ".")).name


def excluded(cwd: str, patterns) -> bool:
    p = os.path.realpath(os.path.expanduser(cwd))
    for pat in patterns or []:
        q = os.path.realpath(os.path.expanduser(str(pat)))
        if p == q or p.startswith(q.rstrip(os.sep) + os.sep) or fnmatch.fnmatch(p, os.path.expanduser(str(pat))):
            return True
    return False


def append(v: Path, rec: dict):
    path = v / LEDGER
    path.parent.mkdir(exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def record(v: Path, payload: dict, agent: str) -> bool:
    """Append one ended session to the ledger. False when skipped (harvest off, vault session, excluded)."""
    h = ml.feature("harvest", v)
    cwd = str(payload.get("cwd") or os.getcwd())
    if not h.get("enabled") or ml.inside(cwd, v) or excluded(cwd, h.get("exclude")):
        return False
    append(v, {"event": "session", "ts": now(), "agent": agent, "session_id": str(payload.get("session_id") or ""),
               "cwd": cwd, "repo": repo_of(cwd), "transcript_path": str(payload.get("transcript_path") or ""),
               "reason": str(payload.get("reason") or "")})
    return True


def instant(ts):
    """A comparable time from a transcript stamp (UTC, often with Z) or a ledger stamp (local time)."""
    try:
        t = datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.astimezone()


def grew(rec, harvested):
    """True when the transcript has content newer than its harvest. Closing or reopening a thread adds none.
    Harvests recorded before `upto` existed are compared with the time they were marked."""
    last = instant(digest(rec.get("transcript_path"))["last"])
    since = instant(harvested.get("upto") or harvested.get("ts"))
    return bool(last and since and last > since)


def load(v: Path):
    """Sessions from the ledger, oldest first: the latest record per session id, plus its harvest record."""
    sessions, done, resumed = {}, {}, set()
    path = v / LEDGER
    for line in (path.read_text(encoding="utf-8", errors="ignore").splitlines() if path.exists() else []):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        sid = rec.get("session_id") or ""
        if not sid:
            continue
        if rec.get("event") == "session":
            prior = sessions.get(sid, {})
            first = prior.get("first_ts", rec.get("ts"))
            if not rec.get("transcript_path") and prior.get("transcript_path"):
                rec["transcript_path"] = prior["transcript_path"]
            if sid in done:
                resumed.add(sid)
            sessions[sid] = {**rec, "first_ts": first}
        elif rec.get("event") == "harvested":
            done[sid] = rec
            resumed.discard(sid)
    for sid in resumed:
        if grew(sessions[sid], done[sid]):
            del done[sid]  # a resumed thread with new turns may contain new findings
    # Time-ordered identifiers often share the first eight characters. Comparing
    # adjacent sorted IDs suffices to distinguish even sessions started together.
    ids = sorted(sessions)
    for i, sid in enumerate(ids):
        size = 8
        for other in ids[max(0, i - 1):i + 2]:
            if other != sid:
                size = max(size, 1 + len(os.path.commonprefix([sid, other])))
        sessions[sid].update(ref=sid[:size], harvested=done.get(sid))
    return sorted(sessions.values(), key=lambda r: r.get("first_ts") or "")


def find(v: Path, prefix: str):
    hits = [r for r in load(v) if r["session_id"].startswith(prefix)]
    for r in hits:
        if r["session_id"] == prefix:
            return r
    if len(hits) != 1:
        raise ml.VaultError(f"{'no' if not hits else 'several'} session(s) match {prefix!r}; use more of the id "
                            "(memex harvest lists them)")
    return hits[0]


def mark(v: Path, session_id: str, result: str, upto: str = ""):
    """`upto` is the transcript's last content stamp, so a later end without new turns keeps the session closed."""
    append(v, {"event": "harvested", "ts": now(), "session_id": session_id, "result": result, "upto": upto})


# ---------- transcripts ----------

def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content
                         if isinstance(b, dict) and b.get("type") in ("text", "input_text", "output_text"))
    return ""


def transcript_path(path):
    """Resolve a previously recorded Codex path after compression or archiving.
    Only try the same filename inside the active Codex home. Never search by partial id.
    """
    if not path:
        return None
    p = Path(path)
    if p.exists() or p.is_symlink():
        return p
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    candidates = [p]
    archive = home / "archived_sessions"
    if home / "sessions" in p.parents and p.name.startswith("rollout-") and not archive.is_symlink():
        candidates.append(archive / p.name)
    for candidate in candidates:
        if candidate.is_file() and not candidate.is_symlink():
            return candidate
        if candidate.suffix == ".jsonl":
            packed = candidate.with_suffix(".jsonl.zst")
            if packed.is_file() and not packed.is_symlink():
                return packed
    return p


def lines(path):
    path = Path(path)
    if path.name.endswith(".jsonl.zst"):
        if zstd is None:
            raise OSError("reading compressed transcripts needs Python with compression.zstd")
        try:
            with zstd.open(path, "rt", encoding="utf-8", errors="ignore") as stream:
                yield from stream
        except (EOFError, zstd.ZstdError) as e:
            raise OSError("unreadable compressed transcript") from e
    else:
        with path.open(encoding="utf-8", errors="ignore") as stream:
            yield from stream


def _objects(path: Path, strict=False):
    for line in lines(path):
        try:
            obj = json.loads(line)
        except ValueError:
            if strict and line.strip():
                raise
            continue
        if isinstance(obj, dict):
            yield obj
        elif strict:
            raise ValueError("invalid transcript record")


def last_answer(path) -> str:
    """The agent's latest words in the transcript of a running session, or ""."""
    p = transcript_path(path)
    if not p or not p.is_file() or p.is_symlink():
        return ""
    with p.open("rb") as stream:  # shortcut: only the last 400 KB, read more if long tool output hides the answer
        stream.seek(max(0, p.stat().st_size - 400_000))
        tail = stream.read().decode("utf-8", "ignore").split("\n")
    for line in reversed(tail):
        if '"assistant"' not in line:
            continue  # most long records are tool results
        try:
            obj = json.loads(line)
        except ValueError:
            continue  # the first one may be cut
        if not isinstance(obj, dict) or obj.get("isSidechain"):
            continue
        said = obj.get("message") if obj.get("type") == "assistant" else obj.get("payload")  # Claude Code, Codex
        if isinstance(said, dict) and said.get("role") == "assistant" and said.get("phase") != "commentary":
            text = _text(said.get("content"))
            if text.strip():
                return text
    return ""


def _js_string(lit: str) -> str:
    """Decode a JavaScript string literal well enough for a digest."""
    if lit.startswith('"'):
        try:
            return json.loads(lit)
        except ValueError:
            pass
    body = lit[1:-1]
    return body.replace("\\n", "\n").replace("\\t", "\t").replace("\\'", "'").replace('\\"', '"')


def unwrap(t: str) -> str:
    """Drop injected blocks at the start of a message (<environment_context>…</environment_context>,
    <command-name>…</command-name>, …) and return what the person actually typed, if anything."""
    while True:
        m = OPEN_TAG.match(t)
        close = f"</{m.group(1)}>" if m else ""
        if not m or close not in t:
            return t.strip()
        t = t[t.index(close) + len(close):]


def _shell(cmd) -> str:
    if isinstance(cmd, list):
        cmd = [str(c) for c in cmd]
        if len(cmd) >= 3 and os.path.basename(cmd[0]) in ("bash", "sh", "zsh") and cmd[1].startswith("-"):
            return cmd[2]
        return " ".join(cmd)
    return str(cmd or "")


def command_event(payload):
    """Codex records the executed shell separately from the model's (possibly dynamic) JS."""
    item = payload.get("item")
    if (payload.get("type") == "item_completed" and isinstance(item, dict)
            and item.get("type") == "CommandExecution" and isinstance(item.get("command"), (str, list))):
        return item
    return None


def owner_text(text):
    """Codex also sends workspace instructions and skill bodies in the user role. Claude Code marks an
    interrupted turn with a fixed text of its own, and wraps a typed /skill in tags."""
    skill = SKILL.match(text)
    if skill:
        args = re.search(r"<command-args>(.*?)</command-args>", text, re.S)
        return f"{skill[1].strip()} {args[1].strip() if args else ''}".strip()
    text = unwrap(text)
    if (text.startswith(("# AGENTS.md instructions", "<skill>", "<agent-message")) or WRAPPER.match(text)
            or INTERRUPTED.fullmatch(text)):
        return ""
    return text


INTERRUPTED = re.compile(r"\[Request interrupted by user[^\]\n]*\]")
SKILL = re.compile(r"\s*<command-message>.*?<command-name>\s*(/[^<]+)", re.S)  # built-ins such as /clear start with their name


def from_owner(obj):
    """Claude Code also writes compaction summaries, host notices and relayed agent or task messages in the
    user role. Their provenance fields say so; records from before those fields existed count as the owner's."""
    origin = obj.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    return not (obj.get("isMeta") or obj.get("isCompactSummary") or kind not in (None, "human")
                or obj.get("turnOrigin") not in (None, "human"))


# An explicit request to keep something. Naming Memex, or a product's own memory feature, is not one.
MEMORY_CUE = re.compile(
    r"(?<!not )(?<!n't )(?<!n’t )\b(?:memori[sz]e|remember\s+(?:this|that|my|for))\b"
    r"|\b(?:save|store|capture|add|include|record|keep|put|note|write)\b[^\n.?!]{0,40}?\b(?:in|to|into)\s+"
    r"(?:(?:my|the|our|your)\s+)?(?:memex|memory|wiki|knowledge\s*base)\b", re.I)


COMMITMENT = (
    r"i (?:would )?prefer|i (?:chose|choose)|from now on|going forward|(?:always|never) (?:use|keep)"
    r"|keep (?:[\w-]+ ){0,5}(?:private|local-only|offline|read-only)"
    r"|(?:do not|don['’]t|never) (?:publish|disclose|share|expose|upload)"
    r"|let['’]s (?:go with|choose)")
DECISION_CUE = re.compile(
    rf"\b(?:{COMMITMENT}"
    r"|as (?:my|our|the) default|let['’]s switch|switch (?:back )?to|across (?:all |my )?projects|keep using"
    r"|let['’]s use|remember (?:this|that|my))\b", re.I)

# Reviewing past sessions can tolerate leads. Interrupting a live turn needs
# stronger evidence, such as a direct choice at the start of a sentence.
# Switching context is routine. Only a stated standing scope in the same
# sentence makes a switch lasting; what is being switched is never the signal.
LASTING_SWITCH = (
    r"let['’]s switch\b[^.!?]*\b(?:permanently|going forward|from now on|by default|"
    r"as (?:my|our|the) (?:default|standard)|across (?:all |my |our )?projects)")
DIRECT_CHOICE = re.compile(
    rf"(?:^|[.!]\s+)(?:(?:ok(?:ay)?|yes|please)[, ]+)?(?:{COMMITMENT}|{LASTING_SWITCH})\b", re.I)
SKIP_CHOICE = re.compile(
    r"\b(?:off[- ]the[- ]record|for now|this time|just for|only for|temporary|temporarily|maybe|unless|if|"
    r"for this (?:run|task|session|example|demo|test)|"
    r"save|store|capture|remember|forget|persist|retain|notes?|memory|memex|record|log|write|"
    r"credentials?|password|secret|token|api[-_ ]?key)\b",
    re.I)


def decision_reminder(prompt):
    """A fixed reminder only. Never reproduce, persist or classify the prompt as a settled fact."""
    text = prompt.strip()
    if (not text or len(text) > 600 or not text[0].isalpha()
            or any(c in text for c in "\n\r?<>[]{}`")
            or not DIRECT_CHOICE.search(text) or SKIP_CHOICE.search(text) or redact(text)[1]):
        return ""
    return ("Memex reminder · If this settles a lasting decision, check for prior coverage. "
            "Only if permitted, capture the missing non-sensitive detail and verify its inbox receipt.")


def capture_title(cmd):
    m = re.search(r"--title(?:\s+|=)([\"'])(.*?)\1", cmd)
    return m.group(2) if m else ""


RECEIPT = re.compile(r"^inbox/([^/\r\n]+\.md)[ \t]*\r?$", re.M)


def receipts(tool):
    """Only a completed capture can earn credit. A shell can print several paths at once."""
    if tool.get("pending") or tool.get("failed") or "capture" not in tool.get("memex_ops", ()):
        return []
    return RECEIPT.findall(tool["text"])[:tool["memex_ops"].count("capture")]


HEREDOC = re.compile(r"(?<!<)<<-?\s*['\"]?([A-Za-z_]\w*)['\"]?(?:\s|$)")
ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")


def memex_ops(cmd):
    """Recognize common command positions without treating quoted examples or here-docs as actions.
    Shell expansions and dynamically constructed command names remain unknown. Never run transcript text.
    """
    if "memex" not in cmd:
        return []
    keep, ends = [], []
    for line in cmd.splitlines():
        if ends:
            if line.strip() == ends[0]:
                ends.pop(0)
            continue
        keep.append(line)
        ends.extend(HEREDOC.findall(line))
    lex = shlex.shlex("\n".join(keep).replace("\\\n", " "), posix=True, punctuation_chars=";&|()\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    ops, state = [], "start"
    comment = False
    try:
        for word in lex:
            if "\n" in word and not word.strip(";&|()\n"):
                comment = False
            if comment or word.startswith("#"):
                comment = True
            elif word and not word.strip(";&|()\n"):
                state = "start"
            elif state == "start":
                if word in ("if", "then", "else", "do", "env", "command", "{", "!") or ASSIGNMENT.match(word):
                    continue
                if re.fullmatch(r"python(?:3(?:\.\d+)?)?", os.path.basename(word)):
                    continue
                state = "command" if os.path.basename(word) in ("memex", "memex.py") else "args"
            elif state == "command":
                if re.fullmatch(r"[a-z][\w-]*", word):
                    ops.append(word)
                state = "args"
    except ValueError:
        pass  # an incomplete preview may still contain earlier complete commands
    return ops


def digest(path) -> dict:
    try:
        return _digest(path)
    except (OSError, ValueError, TypeError, AttributeError):
        # A compressed or temporarily unreadable file is never safe to mark trivial.
        return dict(_digest(None), missing=False, unparsed=True)


def _digest(path) -> dict:
    """Extract what a session did. Never raises for odd content; a missing file gives an empty digest."""
    d = {"prompts": [], "turns": [], "files": [], "commands": [], "commits": [], "final": "", "tool_calls": 0,
         "started": "", "ended": "", "last": "", "branch": "", "missing": False, "unparsed": False,
         "attempted": False, "memory_cue": False, "turn_count": 0}
    p = transcript_path(path)
    if not p or not p.is_file() or p.is_symlink():
        d["missing"] = True
        return d

    def scrub(t):
        text, labels = redact(t)
        d["redactions"] = sorted(set(d.get("redactions", [])) | set(labels))
        return text

    def touch():  # the stamp of the latest turn, answer or tool call: metadata the app appends later has none
        d["last"] = ts or d["last"]

    def prompt(t):
        t = owner_text(t or "")
        if not t:
            return
        if MEMORY_CUE.search(t) or DECISION_CUE.search(t):
            d["memory_cue"] = True
        t = scrub(t)
        clipped = t[:MAX_PROMPT_CHARS] + ("…" if len(t) > MAX_PROMPT_CHARS else "")
        touch()
        if d["prompts"] and d["prompts"][-1] == clipped and not d["turns"][-1]["answer"]:
            return
        d["turn_count"] += 1
        if len(d["prompts"]) >= MAX_PROMPTS:
            # Retain the initial goal and the latest decisions, without attributing
            # the last answer to an unrelated earlier question.
            del d["prompts"][1]
            del d["turns"][1]
        d["prompts"].append(clipped)
        d["turns"].append({"prompt": clipped, "answer": "", "number": d["turn_count"]})

    def answer(t):
        t = (t or "").strip()
        if not t:
            return
        t = scrub(t)
        touch()
        d["final"] = t
        if d["turns"]:  # the agent's last words in each turn usually hold the finding, not just the final reply
            d["turns"][-1]["answer"] = t[:MAX_ANSWER_CHARS] + ("…" if len(t) > MAX_ANSWER_CHARS else "")

    def add_file(f):
        f = str(f or "").strip()
        if f and f not in d["files"] and len(d["files"]) < MAX_FILES:
            d["files"].append(f)

    def shell_cmd(cmd):
        cmd = cmd.strip()
        if not cmd:
            return
        short = scrub(cmd.splitlines()[0])[:300] + (" …" if len(cmd) > 300 or "\n" in cmd else "")
        if "capture" in memex_ops(cmd):
            d["attempted"] = True
        if "git commit" in cmd:
            if short not in d["commits"]:
                d["commits"].append(short)
        else:  # the latest ones: early commands explore, late ones fix and check
            d["commands"] = [*d["commands"], short][-MAX_COMMANDS:]

    def code_mode(src):
        calls = len(JS_CALL.findall(src)) or 1
        d["tool_calls"] += calls - 1  # the caller counted one already
        for m in JS_CMD.finditer(src):
            shell_cmd(_js_string(m.group(1)))
        if "*** Begin Patch" in src:
            for f in PATCH_FILE.findall(src.replace("\\n", "\n")):
                add_file(f.strip().strip("\"'`"))

    def tool(name, inp):
        d["tool_calls"] += 1
        touch()
        name = str(name or "")
        if name.rsplit(".", 1)[-1] == "exec" and isinstance(inp, dict) and isinstance(inp.get("input"), str):
            code_mode(inp["input"])
            return
        if not isinstance(inp, dict):
            inp = {"input": inp}
        text = str(inp.get("input") or inp.get("patch") or inp.get("command") or "")
        if name in EDIT_TOOLS:
            add_file(inp.get("file_path") or inp.get("path") or inp.get("notebook_path"))
        elif name in ("apply_patch", "patch") or "*** Begin Patch" in text:
            for f in PATCH_FILE.findall(text):
                add_file(f)
        elif name in SHELL_TOOLS or name.startswith("shell"):
            shell_cmd(_shell(inp.get("command") if inp.get("command") is not None else inp.get("cmd")))

    records = known = 0
    for obj in _objects(p, strict=True):
        if obj.get("type") not in ("session_meta", "turn_context", "token_usage_record"):
            records += 1
        ts = str(obj.get("timestamp") or "")
        if ts:
            d["started"] = d["started"] or ts
            d["ended"] = ts
        if obj.get("type") == "event_msg" and isinstance(obj.get("payload"), dict):
            event = obj["payload"]
            change = event.get("item")
            if (event.get("type") == "item_completed" and isinstance(change, dict)
                    and change.get("type") == "FileChange" and change.get("status") == "completed"):
                known += 1
                touch()
                for file in change.get("changes") or {}:
                    if isinstance(file, str):
                        add_file(file)
            item = command_event(event)
            if item:
                known += 1
                touch()
                cmd = _shell(item["command"])
                if "capture" in memex_ops(cmd):
                    d["attempted"] = True
                if "git commit" in cmd and item.get("exit_code") == 0:
                    shell_cmd(cmd)
        if isinstance(obj.get("message"), dict) and obj.get("type") in ("user", "assistant"):  # Claude Code
            known += 1
            if obj.get("isSidechain") or obj.get("isMeta"):
                continue
            d["branch"] = obj.get("gitBranch") or d["branch"]
            msg = obj["message"]
            content = msg.get("content")
            if msg.get("role") == "user":
                if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                    result = obj.get("toolUseResult")
                    chosen = result.get("answers") if isinstance(result, dict) else None  # the owner's answers to a question card
                    if isinstance(chosen, dict):
                        prompt("\n".join(f"{q} → {', '.join(map(str, a)) if isinstance(a, list) else a}" for q, a in chosen.items()))
                    continue
                if from_owner(obj):
                    prompt(_text(content))
            elif msg.get("role") == "assistant" and isinstance(content, list):
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text":
                        answer(str(b.get("text", "")))
                    elif b.get("type") == "tool_use":
                        tool(b.get("name"), b.get("input") or {})
        elif obj.get("type") == "attachment" and not obj.get("isSidechain"):  # a message typed while the agent was working
            queued = obj.get("attachment")
            if isinstance(queued, dict) and queued.get("type") == "queued_command" and from_owner(queued):
                prompt(_text(queued.get("prompt")))
        elif obj.get("type") == "response_item" and isinstance(obj.get("payload"), dict):  # Codex
            known += 1
            pl = obj["payload"]
            kind = pl.get("type")
            if kind == "message":
                t = _text(pl.get("content"))
                if pl.get("role") == "user":
                    prompt(t)
                elif pl.get("role") == "assistant" and pl.get("phase") != "commentary":
                    answer(t)
            elif kind in ("function_call", "custom_tool_call", "local_shell_call"):
                args = pl.get("arguments") or pl.get("input") or pl.get("action") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {"input": args}
                tool(pl.get("name") or kind, args)
    d["final"] = d["final"][:MAX_FINAL_CHARS] + ("…" if len(d["final"]) > MAX_FINAL_CHARS else "")
    d["unparsed"] = records > 0 and not known  # a format this parser doesn't know: never treat it as trivial
    return d


def worthwhile(d, minimum):
    return (d["unparsed"] or d["attempted"] or d["memory_cue"] or bool(d["files"] or d["commits"])
            or (d["tool_calls"] >= minimum and not d["missing"]))


def can_skip(rec, d):
    """Recheck capture results only for --skip-captured. A receipt covers at most one turn."""
    if d["unparsed"] or not d["attempted"] or d["turn_count"] != 1:
        return False
    import audit
    try:
        s = audit.parse(transcript_path(rec["transcript_path"]), rec.get("agent"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False
    caps = [t for t in s["tools"] if "capture" in t["memex_ops"]]
    return bool(caps) and not s["warnings"] and all(
        len(receipts(t)) >= t["memex_ops"].count("capture") for t in caps)


def quote(text):
    """Transcript text as a blockquote, so its own headings and code fences stay inside the turn they came from.
    A clipped excerpt can end inside a code block: close it with the same marker, at least as long."""
    lines, fence = text.splitlines(), ""
    for line in lines:
        m = FENCE.match(line)
        if fence:
            if m and m[1].startswith(fence) and not line[m.end():].strip():
                fence = ""
        elif m and not (m[1][0] == "`" and "`" in line[m.end():]):  # a backtick in the info string: inline code
            fence = m[1]
    return "\n".join("> " + line if line else ">" for line in lines + ([fence] if fence else []))


def render(rec: dict, d: dict, domain: str):
    """(file name, markdown, redacted labels) for a session digest, ready for inbox/."""
    short = rec.get("ref") or rec["session_id"][:8]
    date = (d["started"] or rec.get("first_ts") or now())[:10]
    title = re.sub(r"\s+", " ", BAD_NAME.sub(" ", f"Session {rec.get('repo') or 'unknown'} {short}")).strip()
    fm = ["---", f"title: {json.dumps(title)}", f"source: {json.dumps(rec.get('agent', 'agent') + ' session ' + rec['session_id'])}",
          "source_type: session", f"published: {date}", f"captured: {datetime.date.today().isoformat()}",
          f"domain: {domain}", f"repo: {json.dumps(rec.get('repo') or '')}", f"agent: {rec.get('agent', '')}",
          f"session_id: {json.dumps(rec['session_id'])}", f"tool_calls: {d['tool_calls']}",
          "why: \"harvested automatically from an agent session\"", "tags: [session, capture]", "---", ""]
    body = [f"# {title}", "",
            "> Extracted from the session transcript by `memex harvest` (verbatim excerpts, not a summary).", "",
            "## Session",
            f"- agent: {rec.get('agent', '')} · repo: {rec.get('repo', '')} · branch: {d['branch'] or '-'}",
            f"- folder: {rec.get('cwd', '')}",
            f"- from {d['started'] or '?'} to {d['ended'] or '?'} · {d['tool_calls']} tool calls", ""]
    if d["turn_count"] > len(d["turns"]):
        body.append(f"({d['turn_count'] - len(d['turns'])} intermediate turns omitted.)")
    for turn in d["turns"]:
        i = turn["number"]
        body += [f"## Turn {i}", "**Owner:**", quote(turn["prompt"]), ""]
        if turn["answer"]:
            body += ["**Agent:**", quote(turn["answer"]), ""]
    if not d["turns"] and d["final"]:
        body += ["## Final message", quote(d["final"]), ""]
    sections = [("Files changed", [f"- `{f}`" for f in d["files"]]),
                ("Commands", [f"- `{c}`" for c in d["commands"]]),
                ("Commits", [f"- `{c}`" for c in d["commits"]])]
    for heading, lines in sections:
        if lines:
            body += [f"## {heading}", *lines, ""]
    text, labels = redact("\n".join(fm + body))
    return f"{date} {title}.md", text, sorted(set(labels) | set(d.get("redactions", [])))
