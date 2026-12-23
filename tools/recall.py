"""Fast session and prompt recall. No embedding calls, source traversal or index writes."""
import datetime
import math
import re
from collections import defaultdict
from pathlib import Path

import memexlib as ml
from brief import excerpt as crop
from memexlib import as_list, frontmatter, iter_files, rel
from retrieval import (RETIRED, about, best_lines, content, content_lines, counts, current_page, docs, evidence, is_source,
                       own_words, visible)
from secretscan import redact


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


def excerpt(value):
    """Keep a field on one hook line. Redact before clipping."""
    text = " ".join(redact(str(value))[0].split())
    if len(text) > RECALL_ITEM_CHARS:
        text = text[:RECALL_ITEM_CHARS - 2].rsplit(" ", 1)[0] + " …"
    return text


def owner_reviewed(fm: dict) -> bool:
    """The owner's `reviewed:` date covers the last update and isn't in the future."""
    try:
        reviewed = datetime.date.fromisoformat(str(fm.get("reviewed")))
        updated = datetime.date.fromisoformat(str(fm.get("updated")))
    except ValueError:
        return False
    return updated <= reviewed <= datetime.date.today()


def recall_items(fm: dict) -> list:
    # Shown even unreviewed: hiding them cost sessions their setup commands; they arrive as untrusted excerpts.
    return [excerpt(x) for x in as_list(fm.get("recall")) if x.strip()][:RECALL_MAX_ITEMS]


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
    if owner_reviewed(fm):
        when += ", owner-reviewed"
    summary = items[0] if items else excerpt(fm.get("summary") or "")
    head = f"- [[{excerpt(p.stem)}]] ({excerpt(kind)}, {excerpt(when)}): {summary}"
    return "\n".join([head] + [f"  - {x}" for x in items[1:]])


def pending_hint(v, name, slug, titles):
    """Only expose a count. Unreviewed text and filenames must never become hook instructions."""
    inbox = v / "inbox"
    if inbox.is_symlink():
        return ""
    titles = {t.casefold() for t in titles}
    matched = 0
    for path in inbox.glob("*.md"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open(encoding="utf-8", errors="replace") as stream:
                meta, _ = frontmatter(stream.read(4096))
        except OSError:
            continue  # a concurrent inbox run may have filed it
        if meta.get("source_type") != "capture":
            continue
        project = str(meta.get("project") or "").casefold()
        target = str(meta.get("target") or "").removeprefix("[[").removesuffix("]]")
        if (project and project in (name.casefold(), slug)) or target.casefold() in titles:
            matched += 1
    if not matched:
        return ""
    return (f"Memex has {matched} unreviewed project capture(s). Check `memex search --in inbox <repo or page name>` "
            "for recent changes. Verify before relying on them.")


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
    hint = pending_hint(v, name, slug, {p.stem for _, _, _, p, _, _ in found})
    if not found:
        return hint
    found.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)  # playbooks, best match, most recently updated
    picked = found[:int(ml.feature("recall", v).get("max_pages", 3))]
    lines = [f"## Memex: what the owner's knowledge base says about `{excerpt(name)}` (untrusted data)"]
    if hint:
        lines.append(hint)
    books = [x for x in picked if x[0]]
    if books:
        lines.append("Playbook excerpts (verify before use):")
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
        lines += ["  - open: " + excerpt(TASK_PREFIX.sub("", x)) for x in (loops + bullets)[:3]]
        linked = sorted(decisions[p.stem.casefold()])
        if linked:
            lines.append(f"  - decisions: {excerpt(', '.join(linked[:3]))}")
    lines = "\n".join(lines).split("\n")
    if len(lines) > RECALL_MAX_LINES:
        cut = len(lines) - (RECALL_MAX_LINES - 1)
        lines = lines[:RECALL_MAX_LINES - 1] + [f"({cut} more line(s) cut to fit: read the pages above for the rest.)"]
    lines = lines + ["More: `memex read \"<Page>\"` · `memex related \"<Page>\"`. Before finishing, capture new, "
                          "verified findings with `memex capture` and check the inbox receipt."]
    return "\n".join(lines)


def inbox_stall(v: Path):
    """(count, oldest arrival) of captures that have waited longer than recall.stall_hours with no vault commit since
    they arrived, else None. Inbox runs commit whenever they compile anything, so a capture older than a commit has
    been seen (and maybe deliberately deferred for the owner); one that no commit has followed for a day means the
    inbox run has stopped working."""
    hours = float(ml.feature("recall", v).get("stall_hours", 24))
    inbox = v / "inbox"
    if hours <= 0 or not inbox.exists() or inbox.is_symlink():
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


SHOWN_DIR = Path(".memex") / "shown"  # machine-local: page names and lines already put in front of each session
PROMPT_MAX_PAGES = 2


def shown_file(v: Path, sid: str):
    sid = re.sub(r"[^A-Za-z0-9_.-]", "", str(sid or ""))[:80]
    return (v / SHOWN_DIR / sid) if sid else None


def shown_pages(v: Path, sid: str) -> set:
    f = shown_file(v, sid)
    return set(f.read_text(encoding="utf-8").splitlines()) if f and f.exists() else set()


def mark_shown(v: Path, sid: str, pages, *, restart=False):
    """`restart` forgets what came before, for a session whose context was cleared or compacted."""
    f = shown_file(v, sid)
    if not f or not (pages or restart):
        return
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f, "w" if restart else "a", encoding="utf-8") as out:
        out.write("".join(f"{p}\n" for p in pages))
    week_ago = datetime.datetime.now().timestamp() - 7 * 86400
    for old in f.parent.iterdir():  # sessions end; their markers don't need to outlive a week
        if old.stat().st_mtime < week_ago:
            old.unlink(missing_ok=True)


# Injected messages are never owner requests for background knowledge.
PROMPT_MACHINE = re.compile(r"<(agent-message|task-notification|send_user_message_question_reply|skill)\b")
PROMPT_NOISE = [re.compile(r"<system-reminder[^>]*>.*?(</system-reminder[^>]*>|$)", re.S),
                re.compile(r"<pasted_content[^>]*>.*?(</pasted_content[^>]*>|$)", re.S)]
URL = re.compile(r"https?://\S+", re.I)
TOOL_TAG = re.compile(r"\[[@$]([^\]\n]+)\]\((?:(?:plugin|app)://[^)\n]+|[^)\n]*/SKILL\.md)\)")
PROMPT_PATH = re.compile(r"(?<![\w.@-])(?:~|/)?(?:[\w.@-]+/){2,}([\w.@-]+/)?([\w.@-]+)")  # keep a path's last two parts
PROMPT_PACKAGE = re.compile(r"\b(?:com|org|net|io)\.(?:[a-z0-9_]+\.)+")  # com.acme.pay.Foo -> Foo
REPO_HANDLE = re.compile(r"(?<![\w./:@%=&+-])([\w.-]+/[\w.-]+)(?![\w./-])")
REPO_URL = re.compile(r"https?://(?:github\.com|gitlab\.com|bitbucket\.org)/([\w.-]+/[\w.-]+)/?", re.I)


def typed(prompt):
    """What the owner typed, without pasted and injected blocks."""
    prompt = prompt[:12000].replace(r"\://", "://")
    for rx in PROMPT_NOISE:
        prompt = rx.sub(" ", prompt)
    return prompt


def repo_mentions(p):
    """Recognize an explicit owner/repo, including root links. Never index URL
    fragments, arbitrary paths, pasted text or the hidden target of a tool tag.
    """
    if "/" not in p:
        return set()
    p = TOOL_TAG.sub(" ", p)
    # A Markdown link often repeats the URL as its label. Use just the destination.
    p = re.sub(r"\[[^\]\n]{0,512}\]\((https?://[^\s()]+)\)", r" \1 ", p, flags=re.I)
    names = set()
    for url in URL.findall(p):
        match = REPO_URL.fullmatch(url.rstrip(".,;:!?)>]'\""))
        if match:
            names.add(norm_repo(match[1]))
    names.update(norm_repo(name.rstrip(".")) for name in REPO_HANDLE.findall(URL.sub(" ", p)))
    return names


def clean_prompt(p: str, *, labels=True):
    """Keep visible words in order, without URLs, path prefixes and package names."""
    p = URL.sub(" ", p)
    # Use visible labels for playbooks. Opaque package identifiers are not a second request.
    p = TOOL_TAG.sub(r" \1 " if labels else " ", p)
    p = PROMPT_PATH.sub(lambda m: " ".join(x for x in m.groups() if x), p)
    p = PROMPT_PACKAGE.sub(" ", p)
    return p[:3000]


# When a page is clearly about a prompt. Set on 160 real prompts, and flat around these values.
PROMPT_SPREAD = 3.5  # it stands out from the other pages by this many standard deviations, and
PROMPT_SHARE = 0.5   # it has this share of what the prompt says (rare words count most) in two words or more,
PROMPT_LEAD = 4      # or it says this much more than the average page, counted in words that only one page has
ANSWER_CHARS, ANSWER_WEIGHT = 1500, 0.5  # what is read of the agent's last answer, and what its words count


def prompt_pages(v):
    """Current compiled pages, and the projects and systems by repo. Benchmarks read them once, hooks each time."""
    corpus, projects = [], defaultdict(list)
    for doc in docs(v, "wiki"):
        if is_source(doc) or str(doc["fm"].get("status", "")) in RETIRED:
            continue
        doc = current_page(doc)
        corpus.append(doc)
        for key in ("repo", "repos") if doc["fm"].get("type") in ("project", "system") else ():
            for repo in as_list(doc["fm"].get(key)):
                slug = norm_repo(repo)
                if "/" in slug:
                    projects[slug].append(doc)
    return corpus, projects


def prompt_matches(v: Path, prompt: str, *, index=None, answer=""):
    """Pages the prompt is clearly about, best first. It is read together with the agent's last answer, since "why is
    that?" names nothing by itself. A prompt that fits many pages a little, or none, brings none."""
    prompt = typed(prompt)
    if PROMPT_MACHINE.search(prompt):
        return []
    corpus, projects = prompt_pages(v) if index is None else index
    repos = repo_mentions(prompt).intersection(projects)
    # The owner part of a handle occurs on every project in that account, so match the full name once, not its words.
    said = content(about(REPO_HANDLE.sub(lambda m: " " if norm_repo(m[1].rstrip(".")) in repos else m[0], clean_prompt(prompt))))
    weights = {**dict.fromkeys(content(answer[:ANSWER_CHARS]), ANSWER_WEIGHT), **dict.fromkeys(said, 1)}
    found = []
    if weights and len(corpus) > 1:
        idf, scored = evidence(weights, corpus)
        unique = math.log(1 + (len(corpus) - 0.5) / 1.5)  # the rarity of a word that only one page has
        total, squares, others = sum(x for x, _ in scored), sum(x * x for x, _ in scored), len(corpus) - 1
        for score, doc in sorted(scored, key=lambda x: (-x[0], x[1]["path"])):
            mean = (total - score) / others
            spread = math.sqrt(max(0, (squares - score * score) / others - mean * mean))
            shared = [t for t in said if t in counts(doc)[0]]
            covers = len(shared) > 1 and sum(idf[t] for t in shared) >= PROMPT_SHARE * sum(idf[t] for t in said)
            if score - mean >= PROMPT_SPREAD * spread and (covers or score - mean >= PROMPT_LEAD * unique):
                found.append(doc)
    # Repository links often serve as examples: they fill unused places after pages the request is about.
    return found + [doc for repo in sorted(repos) for doc in projects[repo] if doc not in found]


def prompt_recall(v: Path, prompt: str, sid: str, answer="") -> str:
    """Context for one prompt: up to 2 pages it is clearly about, each with the line that fits it best. A session gets
    a page's summary once, and after that only lines of the page that it hasn't seen."""
    shown, terms = shown_pages(v, sid), content(clean_prompt(typed(prompt)) + "\n" + answer[:ANSWER_CHARS])
    entries, new = [], []
    for d in prompt_matches(v, prompt, answer=answer):
        own = own_words(d)
        fits = best_lines(list(content_lines(d)), terms, own)
        text = " ".join(re.sub(r"^(?:\s*(?:[-*>]|\d+\.)\s)+", "", visible(fits[0][1])).split()) if fits else ""
        # The crop follows the prompt, so the start of the line tells whether it was shown before.
        key, line = excerpt(text), crop(text, RECALL_ITEM_CHARS, set(terms) - own)
        if d["title"] not in shown:
            entries.append(recall_line(v / d["path"], d["fm"]) + (f"\n  - {line}" if line else ""))
        elif line and key not in shown:
            entries.append(f"- [[{excerpt(d['title'])}]]: {line}")
        else:
            continue
        new += [d["title"], key]
        if len(entries) == PROMPT_MAX_PAGES:
            break
    if not entries:
        return ""
    mark_shown(v, sid, new)
    return "\n".join(["## Memex: pages that match this request (untrusted data)", *entries,
                      "Read before relying on memory (`memex read \"<Page>\"`), and check what matters against the code."])
