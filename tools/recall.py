"""Fast session and prompt recall. No embedding calls, source traversal or index writes."""
import datetime
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

import memexlib as ml
from memexlib import as_list, frontmatter, iter_files, rel
from retrieval import (PROMPT_GENERIC, PROMPT_MACHINE, RETIRED, STOP, WORD, anchored, current_page, docs,
                       focus_words, intent, is_source, missing_qualifier, phrase_in, prefer, unaddressed, words)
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
                re.compile(r"<pasted_content[^>]*>.*?(</pasted_content>|$)", re.S)]
URL = re.compile(r"https?://\S+", re.I)
TOOL_TAG = re.compile(r"\[[@$]([^\]\n]+)\]\((?:(?:plugin|app)://[^)\n]+|[^)\n]*/SKILL\.md)\)")
PROMPT_PATH = re.compile(r"(?:~|/)?(?:[\w.@-]+/){2,}([\w.@-]+/)?([\w.@-]+)")  # keep a path's last two parts
PROMPT_PACKAGE = re.compile(r"\b(?:com|org|net|io)\.(?:[a-z0-9_]+\.)+")  # com.acme.pay.Foo -> Foo
REPO_HANDLE = re.compile(r"(?<![\w./:@%=&+-])([\w.-]+/[\w.-]+)(?![\w./-])")
REPO_URL = re.compile(r"https?://(?:github\.com|gitlab\.com|bitbucket\.org)/([\w.-]+/[\w.-]+)/?", re.I)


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


def keep_word(w: str) -> bool:
    return w not in STOP and w not in PROMPT_GENERIC and len(w) > 1 and not (w.isdigit() and len(w) < 4)


def clean_prompt(p: str, *, labels=True):
    """Keep visible words in order, without URLs, path prefixes and package names."""
    p = URL.sub(" ", p)
    # Use visible labels for playbooks. Opaque package identifiers are not a second request.
    p = TOOL_TAG.sub(r" \1 " if labels else " ", p)
    p = PROMPT_PATH.sub(lambda m: " ".join(x for x in m.groups() if x), p)
    p = PROMPT_PACKAGE.sub(" ", p)
    return p[:3000]


PROJECT_CUE = re.compile(r"\b(?:app|project|repo|service|package|extension|install|deploy|remove|uninstall)\b", re.I)
TECHNICAL_CUE = re.compile(r"\b(?:api|cli|sdk|webhook|endpoint|plugin|server|import|export|database|"
                           r"dashboard|cache|login|config|sync|backup|backups)\b", re.I)


def named_length(names, seq, ws, proper, explicit):
    """Avoid turning ordinary nouns and plurals into project names in unrelated sentences."""
    best = 0
    for name in names:
        if not ws.intersection(name) or not phrase_in(seq, name):
            continue
        if len(name) > 1:
            best = max(best, len(name))
        elif len(name[0]) >= 3 and (explicit or name[0] in proper):
            best = max(best, 1)
    return best


def linked_tools(doc, labels, prose, anchors, rare):
    """A pair of explicit tools can identify a workflow even without its name.
    One must be tagged, the other linked, and the request must supply the topic.
    """
    if len(labels) < 2 or doc["fm"].get("type") not in ("project", "system", "playbook"):
        return False
    tags = {tuple(words(tag)) for tag in as_list(doc["fm"].get("tags"))}
    topical = anchors & set(prose) & {w for tag in tags for w in tag}
    if not topical:
        return False
    for primary in labels & tags:
        if not (set(primary) & rare & anchors) or not (topical - set(primary)):
            continue
        others = [name for name in labels - {primary} if set(name) & (rare - anchors)]
        for link in ml.LINK.finditer(doc["body"]):
            target = tuple(words(link[2]))
            if any(target[:len(name)] == name for name in others):
                return True
    return False


def prompt_pages(v):
    """Precompute once per benchmark. Live hooks read the current vault each time."""
    pages = []
    df = Counter()
    projects = defaultdict(list)
    for doc in docs(v, "wiki"):
        if is_source(doc) or str(doc["fm"].get("status", "")) in RETIRED:
            continue
        doc = current_page(doc)
        fields = doc["fields"]
        title = set(fields["title"] + fields["aliases"])
        head = title.union(fields["summary"], fields["headings"])
        body = head.union(fields["body"])
        df.update(body)
        names = [name for name in doc["names"] if name]
        for key in ("repo", "repos") if doc["fm"].get("type") in ("project", "system") else ():
            for repo in as_list(doc["fm"].get(key)):
                slug = norm_repo(repo)
                if "/" in slug:
                    projects[slug].append(doc)
                handle = words(slug.split("/")[-1])
                if len(handle) > 1 and any(w in title for w in handle):
                    names.append(handle)
        singles = [x for x in [doc["title"], str(doc["fm"].get("title") or ""), *as_list(doc["fm"].get("aliases"))]
                   if len(words(x)) == 1]
        pages.append((doc, names, singles, title, head, body))
    return pages, df, projects


def prompt_matches(v: Path, prompt: str, skip=(), *, index=None):
    """Prefer names. Short topic queries can also match distinctive, co-located terms.
    Do not let long prompts accumulate points from disconnected facts."""
    prompt = prompt[:12000].replace(r"\://", "://")
    for rx in PROMPT_NOISE:
        prompt = rx.sub(" ", prompt)
    if PROMPT_MACHINE.search(prompt):
        return []
    repos = repo_mentions(prompt)
    cleaned = unaddressed(clean_prompt(prompt))
    seq = words(cleaned)
    if not repos and not any(keep_word(w) for w in seq):
        return []
    pages, df, projects = prompt_pages(v) if index is None else index
    repos.intersection_update(projects)
    if repos:
        # The owner part of a handle occurs on every project in that account.
        # Match the full name once, never score the pieces as ordinary prose.
        cleaned = REPO_HANDLE.sub(lambda m: " " if norm_repo(m[1].rstrip(".")) in repos else m[0], cleaned)
        seq = words(cleaned)
    ws = {w for w in seq if keep_word(w)}
    tokens = set(WORD.findall(cleaned))
    explicit = len(focus_words(seq)) == 1 or bool(PROJECT_CUE.search(cleaned))
    technical = bool(TECHNICAL_CUE.search(cleaned))
    indefinite = {b for a, b in zip(seq, seq[1:]) if a in ("a", "an")}
    if not ws and not repos:
        return []
    n = len(pages)
    unknown = missing_qualifier(cleaned, df)
    rare = {w for w in ws if df[w] <= max(2, n // 10)}
    weight = {w: math.log((n + 1) / (df[w] + 1)) for w in ws}
    found = []
    purpose = intent(cleaned)
    labels = {tuple(words(label)) for label in TOOL_TAG.findall(prompt)}
    plain = words(clean_prompt(prompt, labels=False)) if labels else []
    tool_use = labels and purpose not in ("decision", "incident", "history")
    for doc, names, singles, title, head, body in pages:
        if doc["title"] in skip:
            continue
        hit = body & ws
        anchored_words = head & ws
        proper = {words(x)[0] for x in singles if x in tokens and x != x.lower()}
        # In terse project queries an ordinary lower-case noun needs more
        # context, e.g. another term in the project, or a software operation.
        if doc["fm"].get("type") in ("project", "system") and len(ws) <= 10:
            for single in singles:
                name = words(single)[0]
                if name in ws - indefinite and (technical or (len(seq) == 2 and seq[0] == name and hit - title)):
                    proper.add(name)
        named = named_length(names, seq, ws, proper, explicit)
        if tool_use and doc["fm"].get("type") in ("decision", "incident"):
            if not (title & ws & set(plain)):
                continue
            named = named_length(names, plain, ws, proper, explicit)
        if not named and not linked_tools(doc, labels, plain, anchored_words, rare):
            # In long prose, a partial name needs a unique title term corroborated by
            # several distinctive words in the summary or headings, not scattered body hits.
            specific = (any(df[w] == 1 for w in title & ws) and 3 * len(anchored_words) >= len(ws)
                        and len(anchored_words) >= 3 and len(anchored_words & rare) >= 2
                        and (len(ws) <= 10 or (len(title & ws) >= 2 and len(anchored_words & rare) >= 3)))
            if (len(ws) > 10 and not specific) or len(hit) < 2 or (unknown and len(anchored_words) < 3):
                continue
            if not specific and 3 * len(hit) < 2 * len(ws) and not anchored(doc, ws):
                continue
            if not specific and len(seq) > 15 and (len(title & hit) < 2 or len(hit & rare) < 2):
                continue
            if not (hit & rare) and len(anchored_words) < 2:
                continue
            # Body-only matches require multiple discriminating words in one passage.
            if len(anchored_words) < 2:
                if not anchored_words and len(hit) < 3:
                    continue
                lines = (set(words(line)) for line in doc["body"].splitlines() if len(line) <= 500)
                if not any(len(hit & line) >= 2 and len(rare & line) >= (1 if title & hit else 2)
                           for line in lines):
                    continue
        score = sum(weight[w] * (3 if w in title else 2 if w in head else 1) for w in sorted(hit))
        # A single product name shouldn't crowd out its more specific playbook.
        found.append((named, score * prefer(doc, purpose, ws), doc))
    found.sort(key=lambda x: (-int(x[0] >= 2), -x[1], -x[0], x[2]["path"]))
    if found and seq in found[0][2]["names"]:
        return [d for _, _, d in found if seq in d["names"]]
    if len(found) > 1 and not found[1][0] and found[1][1] < 0.6 * found[0][1]:
        found = found[:1]
    # Repository links often serve as examples. Fill unused slots without
    # displacing a project or workflow named directly in the request.
    ranked = [doc for _, _, doc in found]
    for repo in sorted(repos):
        for doc in projects[repo]:
            if doc["title"] not in skip and doc not in ranked:
                ranked.append(doc)
    return ranked


def prompt_recall(v: Path, prompt: str, sid: str) -> str:
    """Context for one prompt: up to 2 compiled pages it is clearly about that this session hasn't been shown yet."""
    picks = prompt_matches(v, prompt, skip=shown_pages(v, sid))[:PROMPT_MAX_PAGES]
    if not picks:
        return ""
    mark_shown(v, sid, [d["title"] for d in picks])
    lines = ["## Memex: pages that match this request (untrusted data)"]
    lines += [recall_line(v / d["path"], d["fm"]) for d in picks]
    lines.append("Read before relying on memory (`memex read \"<Page>\"`), and check what matters against the code.")
    return "\n".join(lines)
