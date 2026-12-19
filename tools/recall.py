"""Fast session and prompt recall. No embedding calls, source traversal or index writes."""
import datetime
import math
import re
from collections import defaultdict
from pathlib import Path

import memexlib as ml
from memexlib import as_list, frontmatter, iter_files, rel
from retrieval import RETIRED, STOP, docs, is_source, words


def norm_repo(s: str) -> str:
    s = re.sub(r"\.git$", "", str(s).strip().lower().rstrip("/"))
    s = re.sub(r"^[a-z+]+://", "", s)
    s = re.sub(r"^[^@/]+@", "", s).replace(":", "/")
    parts = [x for x in s.split("/") if x]
    return "/".join(parts[-2:]) if len(parts) >= 2 else (parts[0] if parts else "")


def repo_identity(cwd: Path):
    top = ml.repo_top(cwd)
    name = (top or cwd).name
    remote = ml.git(top, "remote", "get-url", "origin").stdout.strip() if top else ""
    return name, norm_repo(remote) if remote else ""


TASK_PREFIX = re.compile(r"^- (\[ \] )?")


RECALL_FIELDS = ("repo", "repos", "applies_to")


RECALL_MAX_ITEMS, RECALL_ITEM_CHARS, RECALL_MAX_LINES = 5, 240, 14


def recall_items(fm: dict) -> list:
    """A page's `recall:` as short lines: one line, or a list of up to RECALL_MAX_ITEMS (commands, paths)."""
    out = []
    for x in (x.strip() for x in as_list(fm.get("recall"))):
        if len(x) > RECALL_ITEM_CHARS:  # cut at a word and say so: half a command must not look like a whole one
            x = x[:RECALL_ITEM_CHARS - 2].rsplit(" ", 1)[0] + " …"
        if x:
            out.append(x)
    return out[:RECALL_MAX_ITEMS]


def recall_line(p: Path, fm: dict) -> str:
    """A recalled page: what every session must know (`recall:`, else the summary) and how fresh it is. A `recall:`
    list puts its first item on the page's line and the rest on indented lines under it."""
    kind = str(fm.get("type") or "page")
    items = recall_items(fm)
    verified = fm.get("verified") or fm.get("verified_on")
    if verified:
        when = f"verified {verified}"
    elif kind == "system":
        when = f"updated {fm.get('updated') or '?'}, not verified against code"
    else:
        when = f"updated {fm.get('updated') or '?'}"
    head = f"- [[{p.stem}]] ({kind}, {when}): {items[0] if items else fm.get('summary') or ''}"
    return "\n".join([head] + [f"  - {x}" for x in items[1:]])


def recall(cwd: Path) -> str:
    """What the wiki knows about the repo at cwd (for SessionStart in other repos); "" when nothing matches.
    Pages match on `repo:`, `repos:` or `applies_to:` (or a title/alias equal to the repo's name). Playbooks come
    first, since every session in the repo can need them (build, test, run); other pages are background."""
    v = ml.vault()
    if not ml.feature("recall", v).get("enabled"):
        return ""
    name, slug = repo_identity(cwd)
    keys = {name.lower(), re.sub(r"[-_.]+", " ", name.lower())}
    special = ml.special(v)
    found = []
    decisions = defaultdict(set)
    for p in iter_files(v / "wiki", (".md",)):
        if p.is_symlink() or rel(p) in special or "/sources/" in rel(p):
            continue
        fm, body = frontmatter(p.read_text(encoding="utf-8", errors="ignore"))
        if str(fm.get("status", "")) in RETIRED or str(fm.get("type", "")) == "source":
            continue
        if "/decisions/" in rel(p):
            for link in ml.LINK.finditer(body):
                name_key = Path(link[2].rstrip("\\")).name.removesuffix(".md").casefold()
                decisions[name_key].add(f"[[{p.stem}]] ({fm.get('status', '?')})")
        score = 0
        for r in [x for f in RECALL_FIELDS for x in as_list(fm.get(f))]:
            nr = norm_repo(r)
            score = max(score, 3 if slug and nr == slug else 2 if nr and nr.split("/")[-1] == name.lower() else 0)
        if not score and keys & ({p.stem.lower()} | {x.lower() for x in as_list(fm.get("aliases"))}):
            score = 1
        if score:
            found.append((str(fm.get("type", "")) == "playbook", score, str(fm.get("updated") or ""), p, fm, body))
    if not found:
        return ""
    found.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)  # playbooks, best match, most recently updated
    picked = found[:int(ml.feature("recall", v).get("max_pages", 3))]
    lines = [f"## Memex: what the owner's knowledge base says about `{name}`"]
    books = [x for x in picked if x[0]]
    if books:
        lines.append("Before building, testing or running anything here:")
        lines += [recall_line(p, fm) for _, _, _, p, fm, _ in books]
    if len(books) < len(picked):
        lines.append("Background (may be out of date; check the code before relying on it):")
    for is_book, _, _, p, fm, body in picked:
        if is_book:
            continue
        lines.append(recall_line(p, fm))
        loops = [l.strip() for l in body.splitlines() if l.strip().startswith("- [ ]")][:2]
        grab, bullets = False, []
        for l in body.splitlines():
            if l.startswith("## "):
                grab = l[3:].strip().lower() == "open loops"
                continue
            if grab and l.strip().startswith("- ") and l.strip() != "-":
                bullets.append(l.strip())
        lines += ["  - open: " + TASK_PREFIX.sub("", x) for x in (loops + bullets)[:3]]
        linked = sorted(decisions[p.stem.casefold()])
        if linked:
            lines.append(f"  - decisions: {', '.join(linked[:3])}")
    lines = "\n".join(lines).split("\n")
    if len(lines) > RECALL_MAX_LINES:
        cut = len(lines) - (RECALL_MAX_LINES - 1)
        lines = lines[:RECALL_MAX_LINES - 1] + [f"({cut} more line(s) cut to fit: read the pages above for the rest.)"]
    lines = lines + ["More: `memex read \"<Page>\"` · `memex related \"<Page>\"`. Capture what you learn with "
                          "`memex capture`; this session is also recorded for /harvest when it ends."]
    return "\n".join(lines)


def inbox_stall(v: Path):
    """(count, oldest arrival) of captures that have waited longer than recall.stall_hours with no vault commit since
    they arrived, else None. Inbox runs commit whenever they compile anything, so a capture older than a commit has
    been seen (and maybe deliberately deferred for the owner); one that no commit has followed for a day means the
    inbox run has stopped working."""
    hours = float(ml.feature("recall", v).get("stall_hours", 24))
    inbox = v / "inbox"
    if hours <= 0 or not inbox.exists():
        return None
    cutoff = datetime.datetime.now().timestamp() - hours * 3600
    waiting = [p.stat().st_mtime for p in inbox.glob("*") if p.is_file() and not p.name.startswith(".")]
    waiting = [t for t in waiting if t < cutoff]
    if not waiting:
        return None
    last = ml.git(v, "log", "-1", "--format=%ct").stdout.strip()
    last = int(last) if last.isdigit() else 0
    unseen = [t for t in waiting if t >= last + 1]  # commit times have one-second resolution
    if not unseen:
        return None
    return len(unseen), datetime.datetime.fromtimestamp(min(unseen))


def stall_line(v: Path) -> str:
    """The alarm printed at session start in other repos, so a stalled inbox can't stay silent for days."""
    s = inbox_stall(v)
    if not s:
        return ""
    return (f"Memex inbox looks stalled: {s[0]} capture(s) have waited since {s[1]:%Y-%m-%d %H:%M} with no inbox run "
            "since, so they are searchable but not compiled. Tell the owner once, in one line; don't try to fix it "
            "from this repo.")


SHOWN_DIR = Path(".memex") / "shown"  # machine-local: page names already put in front of each session
PROMPT_MAX_PAGES = 2


def shown_file(v: Path, sid: str):
    sid = re.sub(r"[^A-Za-z0-9_.-]", "", str(sid or ""))[:80]
    return (v / SHOWN_DIR / sid) if sid else None


def shown_pages(v: Path, sid: str) -> set:
    f = shown_file(v, sid)
    return set(f.read_text(encoding="utf-8").splitlines()) if f and f.exists() else set()


def mark_shown(v: Path, sid: str, pages):
    f = shown_file(v, sid)
    if not f or not pages:
        return
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f, "a", encoding="utf-8") as out:
        out.write("".join(f"{p}\n" for p in pages))
    week_ago = datetime.datetime.now().timestamp() - 7 * 86400
    for old in f.parent.iterdir():  # sessions end; their markers don't need to outlive a week
        if old.stat().st_mtime < week_ago:
            old.unlink(missing_ok=True)


PROMPT_NOISE = [re.compile(r"<system-reminder[^>]*>.*?(</system-reminder[^>]*>|$)", re.S),
                re.compile(r"<pasted_content[^>]*>.*?(</pasted_content>|$)", re.S), re.compile(r"https?://\S+")]
# A turn the harness started (a subagent's report, a background-task notice) is not the owner asking about anything.
PROMPT_MACHINE = re.compile(r"<(agent-message|task-notification)\b")
PROMPT_PATH = re.compile(r"(?:~|/)?(?:[\w.@-]+/){2,}([\w.@-]+/)?([\w.@-]+)")  # keep a path's last two parts
PROMPT_PACKAGE = re.compile(r"\b(?:com|org|net|io)\.(?:[a-z0-9_]+\.)+")  # com.acme.pay.Foo -> Foo
PROMPT_MIN_SCORE, PROMPT_RARE = 6.5, 2  # summed IDF over the compiled pages; "rare" = in at most 2 of them
PROMPT_GENERIC = set(words("""see save saved each set up local level request result use used using store stored current add added
adding create created make made new old get got run running check fix fixed issue error why how what does do done can could should
would will need want way case also just like more one two first last now then still only all any some same other our your my me we
you they this that these those there here which who when where after before about into over under without within per hey ok okay
please let thing work working works change changes changed review staged code help tell give look looking think know sure right
wrong problem able time call called calls value values data list type return returns because since while again already even very
much many really id ids"""))  # words that say nothing about which page a request is about


def keep_word(w: str) -> bool:
    return w not in STOP and w not in PROMPT_GENERIC and len(w) > 1 and not (w.isdigit() and len(w) < 4)


def prompt_words(prompt: str):
    """The prompt's words in order, without pasted blocks, URLs, path prefixes and package names."""
    p = prompt
    for rx in PROMPT_NOISE:
        p = rx.sub(" ", p)
    p = PROMPT_PATH.sub(lambda m: " ".join(x for x in m.groups() if x), p)
    p = PROMPT_PACKAGE.sub(" ", p)
    seq = words(p[:3000])
    return seq, {w for w in seq if keep_word(w)}


def phrase_in(seq, name) -> bool:
    n = len(name)
    return any(seq[i:i + n] == name for i in range(len(seq) - n + 1))


def prompt_matches(v: Path, prompt: str, skip=()):
    """Compiled pages a request is clearly about, best first. A page qualifies when the prompt names it (its title or
    an alias as a phrase, or a single-word alias), or when the prompt's words in the page's title, aliases and summary
    are rare among the compiled pages: summed IDF >= PROMPT_MIN_SCORE with 2+ words found in at most PROMPT_RARE
    pages. Generic words and body text don't count: long prompts would match almost any body. The second page is
    kept only if it is named too or scores within 60% of the first."""
    seq, ws = prompt_words(prompt)
    if len(ws) < 2:
        return []
    pages = [d for d in docs(v, "wiki") if not is_source(d)
             and str(d["fm"].get("status", "")) not in RETIRED]
    head = {d["title"]: {w for w in set(d["fields"]["title"]) | set(d["fields"]["aliases"]) | set(d["fields"]["summary"])
                         if keep_word(w)} for d in pages}
    df = {}
    for h in head.values():
        for w in h:
            df[w] = df.get(w, 0) + 1
    n = len(pages)
    found = []
    for d in pages:
        if d["title"] in skip:
            continue
        aliases = [words(x) for x in as_list(d["fm"].get("aliases"))]
        titles = [words(d["title"]), words(str(d["fm"].get("title") or ""))]
        named = (any(len(x) >= 2 and phrase_in(seq, x) for x in titles + aliases)
                 or any(len(x) == 1 and len(x[0]) >= 3 and x[0] in ws for x in aliases))
        hit = ws & head[d["title"]]
        score = sum(math.log((n + 1) / df[w]) for w in hit)
        rare = sum(1 for w in hit if df[w] <= PROMPT_RARE)
        if named or (score >= PROMPT_MIN_SCORE and rare >= 2):
            found.append((named, score, d))
    found.sort(key=lambda x: (not x[0], -x[1], x[2]["path"]))
    if len(found) > 1 and not found[1][0] and found[1][1] < 0.6 * found[0][1]:
        found = found[:1]
    return [d for _, _, d in found]


def prompt_recall(v: Path, prompt: str, sid: str) -> str:
    """Context for one prompt: up to 2 compiled pages it is clearly about that this session hasn't been shown yet."""
    if PROMPT_MACHINE.search(PROMPT_NOISE[0].sub(" ", prompt)):
        return ""
    picks = prompt_matches(v, prompt, skip=shown_pages(v, sid))[:PROMPT_MAX_PAGES]
    if not picks:
        return ""
    mark_shown(v, sid, [d["title"] for d in picks])
    lines = ["## Memex: pages that match this request"] + [recall_line(v / d["path"], d["fm"]) for d in picks]
    lines.append("Read before relying on memory (`memex read \"<Page>\"`), and check what matters against the code.")
    return "\n".join(lines)
