"""Local ranking shared by search, capture, prompt recall, briefs and evaluation."""
import math
import re
from pathlib import Path

import memexlib as ml
from markdown_notes import HEADING, INLINE, prose, spans
from memexlib import LINK, as_list, frontmatter, iter_files, norm_heading, rel
from secretscan import redact

SCOPES = {"default": ["wiki", "inbox"], "wiki": ["wiki"], "inbox": ["inbox"], "raw": ["raw"], "journal": ["journal"],
          "notes": ["notes"], "all": ["wiki", "raw", "journal", "notes", "inbox", "outputs"]}
WORD = re.compile(r"[^\W_]+")
FIELD_WEIGHTS = {"title": 3.0, "aliases": 3.0, "summary": 2.0, "headings": 1.5, "body": 1.0}
K1, B = 1.2, 0.75
LONG_PAGE = 150  # read longer pages section by section


def stem(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def words(s: str):
    return [stem(w) for w in WORD.findall(s.lower())]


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
                "summary": words(str(fm.get("summary") or "")), **body_fields(body)}}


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


PRIOR_COMPILED, PRIOR_SOURCE, PRIOR_INBOX = 1.5, 0.8, 0.8
STOP = set("a an the and or of in on to for by is are was with from vs via it its as at be no not only into how why "
           "what when".split())


QUESTION = set(words("do did does we our i my me can could should would will please tell say said about where which "
                     "who have has had know whether actually after before instead many"))

# A request for background can put a title at either end of a sentence. These
# terms are disposable only *outside* an intact name, never inside a detail query.
BACKGROUND = set(words("what tell remind remember know explain describe summarize catch refresh overview "
                       "summary context background notes information details info refresher recap "
                       "written wrote documented recorded discussed learned captured saved say said"))
FRAMING = BACKGROUND | QUESTION | set(words(
    "you your us please hey just s a an the of in on to for is are was were it with about regarding any some "
    "anything everything briefly short quick brief up speed give get show teach need want like memory"))


COURTESY = re.compile(r"^\s*(?:(?:hello|hey|hi|please)[\s,.!]+)+|[\s,]+please[.!?]*\s*$", re.I)
NEGATIVE_AUX = set("isn aren wasn weren don doesn didn haven hasn hadn won wouldn shouldn couldn can mustn".split())
QUESTION_AUX = set(words("do does did can"))


def subject_query(query, corpus):
    """Reduce pure requests for background to the longest complete title or alias.
    Unknown terms, new constraints and comparisons must survive unchanged.
    """
    query = unaddressed(query)
    trimmed = COURTESY.sub("", query)
    if trimmed and trimmed != query:
        original = words(query)
        if any(original in doc["names"] for doc in corpus):
            return query
        query = trimmed
    spans = list(WORD.finditer(query))
    seq = [stem(m[0].lower()) for m in spans]
    if BACKGROUND.isdisjoint(seq):
        return query
    best = 0
    result = query
    for doc in corpus:
        for name in doc["names"]:
            if seq == name:
                return query
            n = len(name)
            if n <= best or not name or name[0] not in seq:
                continue
            for i in range(len(seq) - n + 1):
                if seq[i:i + n] != name:
                    continue
                rest = set(seq[:i] + seq[i + n:])
                if rest <= FRAMING and rest & BACKGROUND:
                    best = n
                    result = query[spans[i].start():spans[i + n - 1].end()]
    return result


# Injected messages are never owner requests for background knowledge.
PROMPT_MACHINE = re.compile(r"<(agent-message|task-notification|send_user_message_question_reply|skill)\b")
# Generic requests alone do not identify a page.
PROMPT_GENERIC = set(words("""see save saved each set up local level request result use used using store stored current add added
adding create created make made new old get got run running check fix fixed issue error why how what does do done can could should
would will need want way case also just like more one two first last now then still only all any some same other our your my me we
you they this that these those there here which who when where after before about into over under without within per hey ok okay
please let thing work working works change changes changed review staged code help tell give look looking find locate show think know sure right
wrong problem able time call called calls value values data list type return returns because since while again already even very
much many really id ids has have had did them stuff latest exact link page file commit committed push pushed
merge merged pull build built version branch repository repo release test tested pass passed confirm second third option keep continue next"""))


def focus_words(seq):
    """Filter conversational framing for coverage and intent, without changing duplicate detection."""
    # Keep the original text in the keyword index and exact-name checks.
    # In "which ... does X provide?" the closing verb asks for the answer.
    if (len(seq) > 3 and seq[0] in {"what", "which"} and seq[-1] in {"offer", "provide", "support", "allow"}
            and not QUESTION_AUX.isdisjoint(seq[1:-1])):
        seq = seq[:-1]
    # A conditional question should not require the page to say "happens if".
    if len(seq) > 3 and seq[0] == "what":
        start = 2 if seq[1] in ("would", "will", "could") else 1
        if seq[start] == "happen" and seq[start + 1] in ("if", "when"):
            seq = seq[start + 2:]
    # Tokenization splits both "doesn't" and “what’s”. Do not discard a
    # standalone T or S, which can be a model, keyboard shortcut or variable.
    ignore = set()
    for i, (a, b) in enumerate(zip(seq, seq[1:])):
        if (b == "t" and a in NEGATIVE_AUX) or (b == "s" and a in {"what", "where", "who", "how", "it"}):
            ignore.update((i, i + 1))
    return [w for i, w in enumerate(seq) if i not in ignore and w not in STOP and w not in QUESTION]


TOOL_NAME = "memex"  # what owners call the store itself
CLAUSE_BREAK = re.compile(r"[:;,()\[\]{}!?\"\n]|\.\s|\s[-–—]\s")  # between two words


def unaddressed(query):
    """Drop the store's own name where it says where to look, not what about ("check memex: X", "what does memex say
    about X"): it opens its clause, after at most one word besides framing, and no content word follows. Later in a
    sentence ("adding notes to Memex"), in a path, before a content word ("memex hybrid search") or with nothing
    specific left, it names the subject."""
    spans = list(WORD.finditer(query))
    framing = FRAMING | STOP
    drop = []
    for i, m in enumerate(spans):
        if m[0].lower() != TOOL_NAME or "/" in query[max(0, m.start() - 1):m.end() + 1]:
            continue
        start = i
        while start and not CLAUSE_BREAK.search(query[spans[start - 1].end():spans[start].start()]):
            start -= 1
        # shortcut: a verb acting on the tool itself ("install memex on …") also reads as an address; tell verbs apart
        # if real prompts show it.
        if sum(stem(s[0].lower()) not in framing for s in spans[start:i]) > 1:
            continue
        if i + 1 < len(spans):
            gap = query[m.end():spans[i + 1].start()]
            if gap in ("'", "’") or ((not gap.strip() or gap in ("-", "_", "."))
                                     and stem(spans[i + 1][0].lower()) not in framing):
                continue
        drop.append(m)
    rest = query
    for m in reversed(drop):
        rest = rest[:m.start()] + rest[m.end():]
    if not drop or not set(focus_words(words(rest))) - PROMPT_GENERIC:
        return query
    return rest.strip(" \t,:;-–—")


def phrase_in(seq, name) -> bool:
    n = len(name)
    return any(seq[i:i + n] == name for i in range(len(seq) - n + 1))


def named_topic(terms, hits):
    """Separate a named subject from the rest of the question, including for related pages."""
    focus = focus_words(terms)
    matches = [(focus_words(name), doc) for _, doc in hits[:3] for name in doc["names"]
               if name and str(doc["fm"].get("status", "")) not in RETIRED]
    names = [(name, doc) for name, doc in matches if name and phrase_in(focus, name)]
    if not names:
        return None, set()
    subject, doc = max(names, key=lambda x: len(x[0]))
    return doc, set(focus) - set(subject)


def related_forms(word):
    """Inflections are context, never an exact match or input to the duplicate gate."""
    if re.fullmatch(r"[a-z][aeiou][bdgmnprt]", word):
        return {word + word[-1] + "ed", word + word[-1] + "ing"}
    if len(word) < 4:
        return set()
    forms = {word + "ed", word + "ing", word + word[-1] + "ed", word + word[-1] + "ing"}
    if word.endswith("e"):
        forms.update((word + "d", word[:-1] + "ing"))
    if word.endswith("ie"):  # stem() already removed the plural s
        forms.add(word[:-2] + "y")
    elif word.endswith("y"):
        forms.add(word[:-1] + "ie")
    for suffix in ("ing", "ed"):
        if word.endswith(suffix) and len(word) >= len(suffix) + 3:
            root = word[:-len(suffix)]
            forms.update((root, root + "e"))
            if root[-1] == root[-2]:
                forms.add(root[:-1])
            if root.endswith("t"):
                forms.add(root + "ion")
    return forms


def context_forms(word):
    """Recognize short past tenses for coverage without changing claim ranking."""
    return {word + "d"} if re.fullmatch(r"[a-z]{2}e", word) else related_forms(word)


def matching_terms(wanted, tokens):
    """Count each requested word once, including its inflections."""
    return {w for w in wanted if w in tokens or not context_forms(w).isdisjoint(tokens)}


def visible_text(line):
    """Leave visible link text in place. A citation filename supplies no detail."""
    def label(m):
        return " " if (m[4] or "").strip().lower() == "src" else m[4] or m[2]
    return DESTINATION.sub(" ", LINK.sub(label, line))


def visible_words(line):
    return set(words(visible_text(line)))


def sentences(line):
    return (words(part) for part in re.split(r"[.!?;]\s+", visible_text(line)))


def page_words(doc):
    if "visible" not in doc:
        visible = visible_words(str(doc["fm"].get("summary", "")))
        for name in doc["names"]:
            visible.update(name)
        for _, line, _ in content_lines(doc, (), headings=True):
            visible.update(visible_words(line))
        doc["visible"] = visible
    return doc["visible"]


def detail_present(doc, detail):
    if not detail or term_cover(doc, detail)[0]:
        return True
    return any(term_cover(doc, related_forms(w))[0] for w in detail)


def missing_qualifier(query, vocabulary, *, named=False, names_only=False):
    """A missing product, format or modifier can change the subject entirely.
    Require the name in 'export to FORMAT' and the middle word in 'offline <kind> game'. With `names_only` (the
    meaning ranking agrees on the page), an unknown lowercase word is a paraphrase; only names and acronyms count.
    """
    raw = WORD.findall(query)
    seq = [stem(x.lower()) for x in raw]
    focus = set(focus_words(seq))
    for i, word in enumerate(seq):
        if word not in focus or word in vocabulary or not context_forms(word).isdisjoint(vocabulary):
            continue
        if names_only:
            if raw[i].isupper() or (i and raw[i][0].isupper()):
                return True
            continue
        # Indefinite pronouns between two known words do not form a compound
        # noun. A named product or a missing destination still matters.
        compound = (not (named and word in {"anything", "something", "everything", "nothing"})
                    and 0 < i < len(seq) - 1 and seq[i - 1] in focus and seq[i + 1] in focus
                    and seq[i - 1] in vocabulary and seq[i + 1] in vocabulary)
        # For a named subject, a missing object or format can change the
        # answer. Preserve partial matches for unknown connective language.
        if word not in PROMPT_GENERIC:
            previous = seq[i - 1] if i else ""
            if previous in ("using", "via", "with", "as", "to"):
                return True
            if named and (i == len(seq) - 1 or previous in ("use", "support")
                          or (previous in ("a", "an", "the") and seq[i + 1] in focus)):
                return True
        if raw[i].isupper() or (i and raw[i][0].isupper()) or compound:
            return True
    return False


def split_action(doc, seq, focus):
    """An inflected action on one object cannot establish it on a different object."""
    # Only bind an explicit verb and modified object ("to paint the blue door").
    # Two nouns mentioned elsewhere on a page need not be competing objects.
    for i in range(len(seq) - 4):
        prep, verb, article, modifier, noun = seq[i:i + 5]
        if (prep != "to" or article not in ("a", "an", "the")
                or not {verb, modifier, noun} <= set(focus) - PROMPT_GENERIC):
            continue
        forms = context_forms(verb) | {verb}
        other = False
        for _, line, heading in content_lines(doc, ()):
            for prose in sentences(line):
                if noun not in prose or forms.isdisjoint(set(prose) | visible_words(heading)):
                    continue
                if modifier in prose:
                    return False
                other = True
        if other:
            return True
    return False


def citation_only(doc, focus):
    """Return terms indexed in citation filenames but absent from visible prose."""
    visible = page_words(doc)
    missing = (set(focus) - PROMPT_GENERIC) - visible
    if not missing:
        return set()
    filenames = {w for m in LINK.finditer(doc["body"]) if (m[4] or "").strip().lower() == "src"
                 for w in words(m[2])}
    return (missing & filenames) - matching_terms(missing, visible)


def qualifies(doc, detail, focus, query):
    """Apply visible-detail checks per page, never veto a different page's evidence."""
    if not detail_present(doc, detail):
        return False
    if not doc["path"].startswith("wiki/") or is_source(doc):
        return True
    visible = page_words(doc)
    if detail and not matching_terms(detail, visible):
        return False
    seq = words(VERSION.sub(" ", query))
    if split_action(doc, seq, focus):
        return False
    # A filename alone cannot supply a modifier. Leave other missing terms
    # to the normal qualifier checks, including literal identifiers in code.
    hidden = citation_only(doc, set(focus).intersection(seq))
    if not hidden:
        return True
    if any(a in ("a", "an", "the") and b in hidden and c in focus
           for a, b, c in zip(seq, seq[1:], seq[2:])):
        return False
    return not missing_qualifier(query, set(words(query)) - hidden, named=bool(detail))


def anchored(doc, terms):
    """Rescue paraphrases only when multiple terms occur together, not across a whole page."""
    wanted = set(terms)
    if len(wanted) < 3:
        return False
    fields = doc["fields"]
    title = set(fields["title"] + fields["aliases"])
    matches = sum(w in title or not related_forms(w).isdisjoint(title) for w in wanted)
    if matches >= 3 and 2 * matches >= len(wanted):
        return True
    head = title.union(fields["summary"], fields["headings"])
    supported = bool(title & wanted) and 2 * len(head & wanted) >= len(wanted)
    lines = [str(doc["fm"].get("summary", "")), *doc["body"].splitlines()]
    for line in lines:
        if supported or len(line) <= 500:
            together = len(wanted.intersection(words(line)))
            if together >= 3 and (supported or 2 * together >= len(wanted)):
                return True
    return False


TRANSFER = {form: verb for verb in ("import", "export", "upload", "download")
            for form in (verb, verb + "ed", verb + "ing")}
DESTINATION = re.compile(r"\]\([^)\n]*\)|https?://\S+", re.I)
SKIP = {"timeline", "sources", "connections", "related", "references"}
VERSION = re.compile(r"(?<![\w.$/])v?(\d+(?:\.\d+){1,2})(?!\w|\.\d)", re.I)


def requested_versions(query, hits):
    """Keep release identifiers atomic. A decimal measurement need not be a release."""
    wanted = set()
    for match in VERSION.finditer(query):
        prefix = words(query[:match.start()])
        if (match[0].lower().startswith("v") or match[1].count(".") == 2
                or (prefix and prefix[-1] in {"release", "version", "build"})
                or any(prefix[-len(name):] == name for _, doc in hits[:3] for name in doc["names"] if name)
                or any(match[1] in versions_in(doc["title"]) and phrase_in(words(query), words(doc["title"]))
                       for _, doc in hits[:3])):
            wanted.add(match[1])
    return wanted


def versions_in(text):
    # A filename, a link destination or crossed-out prose cannot establish the release.
    text = re.sub(r"~~.*?~~|\]\([^)]*\)", " ", LINK.sub(" ", text))
    return set(VERSION.findall(text))


def version_matches(wanted, available):
    """A series includes its patches. 4.1 does not match 4.10 or 1.4."""
    return any(v == q or v.startswith(q + ".") for q in wanted for v in available)


def cited_statements(line):
    """Split only after a complete inline citation and sentence boundary.
    Keep adjacent references together, and leave line offsets to the caller.
    """
    start = 0
    visible = INLINE.sub(lambda m: " " * len(m[0]), line)
    for link in LINK.finditer(visible):
        end = re.match(r"\)?[.!?]\s+", line[link.end():])
        if end and (link[4] or "").strip().lower() == "src":
            stop = link.end() + end.end()
            yield line[start:stop].rstrip()
            start = stop
    if start < len(line):
        yield line[start:]


def scoped_lines(doc, versions):
    """Preserve physical line numbers and inherit releases from nested headings.
    Keep all headings so callers can still track non-content sections.
    """
    lines = prose(doc["body"].splitlines())
    scopes = {0: versions_in(doc["title"])} if versions else {}
    for i, line in lines:
        heading = HEADING.match(line)
        if heading and versions:
            level = len(heading[1])
            scopes = {k: v for k, v in scopes.items() if k < level}
            scopes[level] = versions_in(heading[2]) or scopes[max(scopes)]
        if heading or (not versions and "~~" not in line):
            yield i, line
            continue
        if line.count("~~") % 2:
            continue
        for part in cited_statements(line):
            # A fully withdrawn sentence may precede its cited replacement.
            # Keep partial corrections and any old sources out of the excerpt.
            part = re.sub(r"^\s*(?:[-*+>]\s+)?~~[^~]+[.!?]~~\s+(?=\w)", "", part)
            if "~~" not in part and (not versions or version_matches(versions, versions_in(part) or scopes[max(scopes)])):
                yield i, part


def summary_for(summary, versions):
    releases = versions_in(summary) if versions else set()
    return "" if releases and not version_matches(versions, releases) else summary


def requested_transfer(query, detail):
    """Extract a single named operation and its argument, in either word order.
    An open question about formats or a comparison need not specify a target.
    """
    if not detail.intersection(TRANSFER):
        return None
    seq = [w for w in words(VERSION.sub(" ", query)) if w not in {"a", "an", "the", "be"}]
    positions = [i for i, w in enumerate(seq) if w in detail and w in TRANSFER]
    objects = (detail.intersection(seq) - TRANSFER.keys() - PROMPT_GENERIC
               - {"support", "allow", "format", "possible", "available"})
    if len(positions) != 1 or not objects:
        return None
    # Prefer an explicit destination over a nearby noun ("export charts as X").
    # Only bind arguments next to the operation or its preposition. A verb
    # later in "which export formats does the tool provide?" is not a format.
    i = positions[0]
    targets = {b for a, b in zip(seq[i:], seq[i + 1:]) if a in {"to", "as", "into", "from", "in"} and b in objects}
    if not targets:
        targets = objects.intersection(seq[max(0, i - 1):i + 2])
    if targets:
        return TRANSFER[seq[i]], targets
    return None


CLAUSE = re.compile(r"[.;!?](?:\s|$)|\b(?:but|whereas|while)\b|\band\s+(?=(?:we|they|it|the|you|i)\b)", re.I)
COORDINATION = re.compile(r",|\b(?:and|or)\b", re.I)


def transfer_matches(line, heading, request):
    """A reference name, unrelated sentence or opposite operation is not evidence."""
    action, targets = request
    visible = DESTINATION.sub(" ", LINK.sub(" ", line))
    # A dedicated operation heading can govern a list of supported formats.
    section = set(words(heading)) - {"format", "supported"}
    for clause in CLAUSE.split(visible):
        tokens = words(clause)
        if not targets.issubset(tokens):
            continue
        actions = {TRANSFER[w] for w in tokens if w in TRANSFER}
        if actions == {action} or (not actions and section == {action}):
            return True
        # Adjacent verbs can share an object ("import and export maps").
        verbs = [w for w in tokens if w not in {"and", "or"}]
        if action in actions and any(a in TRANSFER and b in TRANSFER for a, b in zip(verbs, verbs[1:])):
            return True
        # Split lists only when there are competing actions. A comma can
        # separate a condition from its consequence or two supported formats.
        for part in COORDINATION.split(clause):
            terms = set(words(part))
            if targets <= terms and {TRANSFER[w] for w in terms if w in TRANSFER} == {action}:
                return True
    return False


def citation_count(line):
    return sum((m[4] or "").strip().lower() == "src" for m in LINK.finditer(INLINE.sub("", line)))


def content_lines(doc, versions, transfer=None, *, headings=False, group=False):
    """Keep claim selection and confidence on the same active, visible statements."""
    skip_level = 0
    heading = ""
    for i, line in scoped_lines(doc, versions):
        h = HEADING.match(line)
        if h:
            if skip_level and len(h[1]) > skip_level:
                continue
            heading = h[2]
            skip_level = len(h[1]) if norm_heading(heading) in SKIP else 0
            if headings and not skip_level:
                yield i, line, heading
        elif not skip_level:
            # If the first two citations already reach both statements, keep
            # the context even when the second has additional references.
            parts = cited_statements(line)
            if group and not transfer:
                parts = list(parts)
                if citation_count(line) <= 2 or (len(parts) == 2 and citation_count(parts[0]) == 1):
                    yield i, line, heading
                    continue
            for part in parts:
                if not transfer or transfer_matches(part, heading, transfer):
                    yield i, part, heading


def cited_matches(doc, focus, query):
    """Find local support for a partial match without changing literal term counts.

    Reuse the three-word rule from anchored(). An exact phrase can anchor
    a longer paraphrase. Keep identifiers and coordinated objects local.
    """
    if (not doc["path"].startswith("wiki/") or is_source(doc) or str(doc["fm"].get("status")) in RETIRED
            or requested_versions(query, [(0, doc)]) or not TRANSFER.keys().isdisjoint(focus)):
        return {}
    wanted = set(focus) - PROMPT_GENERIC
    if not wanted:
        return {}
    # A broad lookup can use vocabulary across the result set. An additional
    # claim must stand on this page alone. With an explicit subject, every
    # substantive detail must be visible here, even if other pages mention it.
    subject, detail = named_topic(focus, [(0, doc)])
    visible = page_words(doc)
    if missing_qualifier(query, visible, named=bool(subject)):
        return {}
    if (detail & wanted) - matching_terms(wanted, visible):
        return {}
    required = {stem(w.lower()) for i, w in enumerate(WORD.findall(query))
                if any(c.isdigit() for c in w) or w.isupper() or (i and w[0].isupper())} & set(focus)
    seq = words(query)
    required.update(b for a, b in zip(seq, seq[1:]) if a in ("and", "or", "vs") and b in wanted)
    pairs = {(a, b) for a, b in zip(seq, seq[1:]) if a != b and {a, b} <= wanted}
    title = set(doc["fields"]["title"])
    for name in doc["names"]:
        if focus_words(name) and phrase_in(focus, focus_words(name)):
            title.update(name)
    matches = {}
    # Title and summary can establish the topic of a section. They cannot
    # supply the three hits required in the statement itself.
    context = title | visible_words(str(doc["fm"].get("summary", "")))
    for i, line, heading in content_lines(doc, ()):
        if not citation_count(line):
            continue
        section = visible_words(heading)
        for prose in sentences(line):
            tokens = set(prose)
            hit = matching_terms(wanted, tokens)
            if not hit - title or not required <= (title | section | tokens):
                continue
            complete = set(focus) <= matching_terms(focus, title | tokens)
            phrase = not pairs.isdisjoint(zip(prose, prose[1:]))
            anchored_here = phrase or 2 * len(matching_terms(wanted, context | section | tokens)) >= len(wanted)
            if complete or (len(hit) >= 3 and len(hit - title) >= 2 and anchored_here):
                key = doc["offset"] + i + 1, line
                if len(hit) > len(matches.get(key, ())):
                    matches[key] = hit
    return matches


def unsupported(query, focus, hits, transfer, confirmed=False):
    """A generic follow-up or a missing qualifier cannot support a confident answer.
    A mention in an unrelated raw source cannot qualify a compiled page. `confirmed`: hybrid search's meaning ranking
    also put the leading page first, so unknown everyday words are a paraphrase rather than a missing subject.
    """
    if PROMPT_MACHINE.match(query.lstrip()):
        return True
    # Unreviewed captures can be discovered in default search. Their words
    # cannot supply an absent qualifier or version for a compiled result.
    if hits and hits[0][1]["path"].startswith("wiki/"):
        hits = [hit for hit in hits if not hit[1]["path"].startswith("inbox/")]
    query = COURTESY.sub("", query)
    topic, detail = named_topic(focus, hits)
    if not topic and len(focus) > 1 and not set(focus) - PROMPT_GENERIC:
        return True
    current = [d for _, d in hits if not is_source(d) and str(d["fm"].get("status")) not in RETIRED]
    if not current:
        return False
    versions = requested_versions(query, hits)
    if versions:
        subject = topic or current[0]
        available = versions_in(subject["title"])
        for _, line in prose(subject["body"].splitlines()):
            available.update(versions_in(line))
        if any(not version_matches({q}, available) for q in versions):
            return True
        # Version support was checked as a whole. A v prefix on the query
        # must not make an otherwise supported release look like a missing qualifier.
        query = VERSION.sub(" ", query)
    raw = WORD.findall(query)
    seq = [stem(x.lower()) for x in raw]
    if topic and detail:
        if transfer and not any(content_lines(topic, versions, transfer)):
            return True
        # Require the subject and an explicit product or format on the same page.
        qualifiers = {word for i, word in enumerate(seq) if i and raw[i][0].isupper()}
        if len(seq) >= 3 and seq[-2] in ("to", "as", "with", "via", "using", "on"):
            qualifiers.add(seq[-1])
        # A bare modified noun ("the X reports") needs its modifier even
        # in lower case. A grounded action and object can support a paraphrase.
        modifiers = {seq[i] for i in range(1, len(seq) - 1)
                     if seq[i - 1] in ("a", "an", "the") and seq[i] in detail and seq[i + 1] in detail}
        if modifiers and sum(detail_present(topic, {w}) for w in detail - PROMPT_GENERIC) < 2:
            qualifiers |= modifiers
        # A comparison can legitimately name several different pages.
        named = {word for doc in current[:3] for name in doc["names"]
                 if name and phrase_in(focus, focus_words(name)) for word in name}
        important = (qualifiers & detail) - PROMPT_GENERIC - named
        if important:
            required = (set(focus) - detail) | important
            if not any(term_cover(doc, required)[0] == len(required) for doc in current):
                return True
    vocab = {word for doc in current for field in doc["fields"].values() for word in field}
    # Avoid matching a long, generic follow-up on incidental repetition.
    if not topic and len(focus) >= 4 and len((set(focus) & vocab) - PROMPT_GENERIC) < 2:
        return True
    if transfer:
        # The statement check already established the action, including
        # inflections. A capability question need not repeat "support".
        vocab.update(w for w in detail if w in TRANSFER or w in {"support", "allow"})
    return missing_qualifier(query, vocab, named=bool(topic), names_only=confirmed)


def intent(query):
    """Use document type as a tie-break for requests about a procedure or decision."""
    if re.search(r"\b(?:how (?:do|can|should|to)|fix|troubleshoot)\b", query, re.I):
        return "playbook"
    if re.search(r"\b(?:why|decision|chose|decided)\b", query, re.I):
        return "decision"
    if re.search(r"\b(?:caused|incident|failure|failed|outage|crash|postmortem|root cause|went wrong)\b", query, re.I):
        return "incident"
    if re.search(r"\b(?:was|were|did|previously|history|historical|20\d\d)\b", query, re.I):
        # A past failure points to an incident. Recovery on its own can be a product feature.
        if re.search(r"\b(?:recovery|downtime|broke|regression)\b", query, re.I):
            return "incident"
        return "history"
    if re.match(r"\s*should\b", query, re.I) or (
            query.rstrip().endswith("?") and re.search(r"\bshould\b", query, re.I)):
        return "decision"
    return ""


def prefer(doc, purpose, focus):
    """Bounded tie-breakers for page type and the specificity of a title match."""
    kind = doc["fm"].get("type")
    weight = 1.0
    if purpose and purpose == kind:
        weight = 1.2
    elif kind in ("incident", "decision") and purpose in ("", "playbook") and len(focus) > 1:
        weight = 0.9
    # Raw term frequency saturates on long pages. Reward coverage of a
    # concise title without giving a lengthy title a bonus for every word.
    title = set(focus_words(doc["fields"]["title"]))
    return weight * (1 + 0.1 * len(title.intersection(focus)) / max(1, len(title)))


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
    return {w for w in words(s) if w not in STOP and not re.fullmatch(r"(19|20)\d\d", w)}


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


def rank(v: Path, query: str, scope="default", corpus=None, *, focus=None):
    """BM25 over weighted fields (title and aliases ×3, summary ×2, headings ×1.5, body ×1), scaled by prior().
    A page whose title or an alias is exactly the query comes first. Pages that contain every term come next; if
    none do, pages with some of the terms are returned instead. Focused searches and briefs
    retain partial matches for reranking. Duplicate detection passes literal terms."""
    qwords = words(query) if focus is None else focus
    terms = list(dict.fromkeys(qwords))
    corpus = list(docs(v, scope)) if corpus is None else corpus
    if not terms or not corpus:
        return terms, [], False
    n = len(corpus)
    lengths = [sum(len(d["fields"][f]) * w for f, w in FIELD_WEIGHTS.items()) for d in corpus]
    avg = (sum(lengths) / n) or 1.0
    df = {t: sum(1 for d in corpus if any(t in d["fields"][f] for f in FIELD_WEIGHTS)) for t in terms}
    scored = []
    for d, length in zip(corpus, lengths):
        score, matched = 0.0, 0
        for t in terms:
            tf = sum(d["fields"][f].count(t) * w for f, w in FIELD_WEIGHTS.items())
            if not tf:
                continue
            matched += 1
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            score += idf * tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / avg))
        if matched:
            scored.append((matched, score * prior(d), d))
    full = [s for s in scored if s[0] == len(terms)]
    pool = full if full and focus is None else scored
    pool.sort(key=lambda s: (qwords not in s[2]["names"], s[0] < len(terms), -s[1], s[2]["path"]))
    return terms, [(round(s, 3), d) for _, s, d in pool], not bool(full)


# FUSE_ALPHA: meaning's share of a fused score, the value Bruch et al. (2022) found robust; not tuned on any vault.
FUSE_ALPHA, FUSE_DEPTH, INLINE_STALE = 0.8, 50, 20
RETIRED = ("superseded", "archived")
HISTORY = re.compile(r"\b(?:timeline|history|historical|previously|change ?log)\b", re.I)
# Every English question opener: wh-words and the auxiliaries of yes/no questions ("can you…", "is there…").
INTERROGATIVE = re.compile(r"^\s*(?:how|what|when|where|who|whom|whose|which|why|do|does|did|can|could|shall|should|"
                           r"will|would|may|might|must|is|are|was|were|has|have|had)\b", re.I)


def fuse(v: Path, query: str, corpus, hits, cfg, vecs=None):
    """Convex fusion of the keyword hits with the wiki pages nearest in meaning: a page scores FUSE_ALPHA x its
    cosine plus the rest x its keyword score, each scaled from its lowest possible value (-1, 0) to the query's best.
    Unlike rank fusion this keeps how far ahead a page is, so framing words that reshuffle the keyword order matter
    less. Ties go to the keyword order. Raises vectors.Unavailable."""
    import vectors
    by_path = {d["path"]: d for d in corpus}
    if vecs is None:
        vecs, _ = vectors.refresh(v, cfg, corpus, inline=INLINE_STALE)
    focus, purpose = focus_words(words(query)), intent(query)
    near = sorted(((cos * prior(by_path[p]) * prefer(by_path[p], purpose, focus), p)
                   for cos, p in vectors.nearest(cfg, query, vecs) if p in by_path),
                  key=lambda x: (-x[0], x[1]))
    best = max((s for s, _ in hits), default=0.0) or 1.0
    top = near[0][0] + 1 if near else 1.0
    score = {d["path"]: (1 - FUSE_ALPHA) * s / best for s, d in hits}
    for cos, p in near:
        score[p] = score.get(p, 0.0) + FUSE_ALPHA * (cos + 1) / top
    place = {d["path"]: i for i, (_, d) in enumerate(hits)}
    order = sorted(score, key=lambda p: (-score[p], place.get(p, len(place)), p))[:FUSE_DEPTH]
    lead = near[0][1] if near else None  # `weak` trusts a paraphrase that the meaning ranking also puts first
    return [(round(score[p], 4), dict(by_path[p], nearest=True) if p == lead else by_path[p]) for p in order]


def cites_together(candidate, subject, missing):
    """A cross-reference must connect the subject and missing detail in one statement."""
    return any(missing.issubset(seq) and any(name and phrase_in(seq, name) for name in subject["names"])
               for _, line, _ in content_lines(candidate, ()) if citation_count(line)
               for seq in sentences(line))


def search(v: Path, query: str, scope="default", engine=None, *, corpus=None, vecs=None, question=False):
    """What `memex search` shows: (terms, hits, partial, note). The engine is `search.engine` in .memex/vault.json
    unless given. "hybrid" fuses rank() with local embeddings and falls back to rank() alone, saying why in note,
    whenever they can't be used. Superseded and archived pages go below current ones; an exact title or alias
    still comes first. Benchmarks can pass a fixed corpus and local vectors for the whole run. `question` reads
    the query as a question even without "?" or a question word, as briefs do."""
    cfg = ml.feature("search", v)
    corpus = list(docs(v, scope)) if corpus is None else corpus
    query = subject_query(query, corpus)
    qwords = words(query)
    focus, purpose = focus_words(qwords), intent(query)
    if not HISTORY.search(query):
        corpus = [current_page(d) for d in corpus]
    # Filter framing before BM25 and full-match selection for questions.
    # Preserve literal phrases like "not found" and searches of raw records.
    exact = any(qwords in doc["names"] for doc in corpus)
    question = question or query.rstrip().endswith("?") or INTERROGATIVE.match(query)
    focused = focus if question and not exact and "wiki" in SCOPES[scope] else None
    terms, hits, partial = rank(v, query, scope, corpus, focus=focused or None)
    hits = [(round(score * prefer(doc, purpose, focus), 3), doc) for score, doc in hits]
    hits.sort(key=lambda h: -h[0])
    if not partial and focused and len(terms) > 1:
        # Preserve strong partial matches, but don't give a stray word the
        # same fusion vote as a page covering the entire request.
        full = {d["path"] for _, d in hits if term_cover(d, terms)[0] == len(terms)}
        best = max((s for s, d in hits if d["path"] in full), default=0)
        hits = [(s, d) for s, d in hits if s >= best or d["path"] in full]
    note = ""
    if (engine or cfg["engine"]) == "hybrid" and terms and "wiki" in SCOPES[scope]:  # only wiki pages have vectors
        import vectors
        try:
            hits = fuse(v, query, corpus, hits, cfg, vecs)
        except vectors.Unavailable as e:
            note = f"hybrid search unavailable ({e}); used keyword search"
    hits.sort(key=lambda h: (qwords not in h[1]["names"], str(h[1]["fm"].get("status") or "") in RETIRED,
                            not focus or focus not in h[1]["names"]))
    if hits and focus:
        # A full match in passing on a different project should not outrank
        # the requested page when it also covers every meaningful term.
        leader = hits[0][1]
        if not set(focus).intersection(leader["fields"]["title"] + leader["fields"]["aliases"]):
            topic, detail = named_topic(focus, hits)
            if (topic and detail and not is_source(topic) and term_cover(topic, focus)[0] == len(focus)
                    and coherent(topic, focus)):
                hits.sort(key=lambda hit: hit[1] is not topic)
    if hits and weak(terms, hits, query):
        # A weak winner can be a cross-reference with frequent, scattered
        # mentions. Prefer a corroborated title match already in the top three.
        leading = hits[0][1]
        topic, detail = named_topic(focus, hits)
        gap = set()
        if (topic is leading and detail and leading["path"].startswith("wiki/") and not is_source(leading)
                and not HISTORY.search(query) and not requested_versions(query, hits)
                and not requested_transfer(query, detail)):
            gap = citation_only(leading, detail)
        contenders = hits[1:3] if gap or not set(focus).intersection(leading["fields"]["title"]) else []
        for i, (_, candidate) in enumerate(contenders, 1):
            if (is_source(candidate) or str(candidate["fm"].get("status")) in RETIRED
                    or not anchored(candidate, focus)):
                continue
            if gap:
                if not candidate["path"].startswith("wiki/") or not cites_together(candidate, leading, gap):
                    continue
            elif not set(focus).intersection(candidate["fields"]["title"]):
                continue
            trial = [hits[i], *hits[:i], *hits[i + 1:]]
            if not weak(terms, trial, query):
                hits = trial
                break
        else:
            # Without an answer, lead with the named subject and retain the warning.
            topic, _ = named_topic(terms, hits)
            if (topic and topic is not leading and not set(focus).intersection(leading["fields"]["title"])
                    and weak(terms, [(0, topic)], query)):
                hits.sort(key=lambda hit: hit[1] is not topic)
    if hits and not partial and "wiki" in SCOPES[scope]:
        # Full keyword matches can come exclusively from cross-references on
        # other pages. Keep the explicitly named subject reachable after them.
        present = {doc["path"] for _, doc in hits}
        for doc in corpus:
            if (doc["path"] in present or not doc["path"].startswith("wiki/") or is_source(doc)
                    or str(doc["fm"].get("status", "")) in RETIRED):
                continue
            if any(name and focus_words(name) and phrase_in(qwords, name) for name in doc["names"]):
                hits.append((0.0, dict(doc, context_only=True)))
    return terms, hits, partial, note


def term_cover(d, terms):
    """(found, asked): how many of the query's terms a page contains, leaving out stop words."""
    asked = [t for t in terms if t not in STOP] or list(terms)
    return sum(1 for t in asked if any(t in d["fields"][f] for f in FIELD_WEIGHTS)), len(asked)


def unseen_terms(terms, pages):
    """Terms no page contains in any inflection: possibly a missing subject, not just other wording."""
    pages = list(pages)

    def seen(t):
        forms = context_forms(t) | {t}
        return any(not forms.isdisjoint(d["fields"][f]) for d in pages for f in FIELD_WEIGHTS)
    return [t for t in dict.fromkeys(terms) if t not in STOP and not seen(t)]


def coherent(doc, terms):
    """An incomplete query needs at least two terms together, not scattered across a long page."""
    wanted = set(terms)
    if len(wanted) < 3:
        return True
    if any(len(wanted.intersection(name)) >= 2 for name in doc["names"]):
        return True
    return any(len(wanted.intersection(words(line))) >= 2
               for line in [str(doc["fm"].get("summary", "")), *doc["body"].splitlines()])


def weak(terms, hits, query="", *, warning=False) -> bool:
    """Warn about thin topical coverage even if the page matches question boilerplate. `warning`: judge the results as
    shown, where keyword search reads words other results use as wording; choosing a leader keeps the strict test."""
    if not hits:
        return True
    query = unaddressed(query)  # callers pass the question as typed
    doc = hits[0][1]
    focus = focus_words(terms)
    if terms in doc["names"] or (focus and focus in doc["names"]):
        return False
    topic, detail = named_topic(terms, hits)
    explicit_history = HISTORY.search(query)
    valid = detail_present(doc, detail) if explicit_history else qualifies(doc, detail, focus, query)
    if not valid:
        return True
    found, asked = term_cover(doc, focus or terms)
    transfer = requested_transfer(query, detail)
    confirmed = bool(doc.get("nearest"))
    if query and unsupported(query, focus, hits, transfer, confirmed):
        return True
    if transfer and topic is doc and not is_source(doc):
        return False
    if found == asked:
        return not coherent(doc, focus)
    if asked <= 2:
        return 2 * found < asked
    if (3 * found >= 2 * asked or anchored(doc, focus)) and coherent(doc, focus):
        return False
    # A partial passage can identify a page only if it singles out the
    # leader. Briefs may still show evidence from competing candidates.
    if explicit_history:
        return True
    if not cited_matches(doc, focus, query):
        if warning and not any(d.get("nearest") for _, d in hits):
            # Keyword search alone: a word other results use is wording or framing; a word none uses may be the subject.
            return bool(unseen_terms(focus, (d for _, d in hits)))
        return not confirmed
    return any(cited_matches(other, focus, query) for _, other in hits[1:3])


def snippet(doc, terms, versions=()) -> str:
    # A project name can recur in every source filename. Prefer co-located
    # details in the actual prose. Keep literal code matches in raw notes.
    wiki = doc["path"].startswith("wiki/")
    details = set(focus_words(terms)) - set(doc["fields"]["title"]) - PROMPT_GENERIC if wiki and not versions else set()
    lines = scoped_lines(doc, versions) if wiki or versions else enumerate(doc["body"].splitlines())
    best, score = "", (False, 0, False, 0)
    section = set()
    for _, line in lines:
        heading = HEADING.match(line)
        if heading:
            section = set(words(heading[2])) & details
            if versions:
                continue
        if not line.strip() or line.startswith("---"):
            continue
        ws = set(words(line))
        matches = details & set(words(LINK.sub("", line))) if details and not heading else set()
        dedicated = len(section) >= 2 and bool(section & matches)
        together = len(matches) if len(matches) >= 2 else 0
        hit = (dedicated, together, bool(together and section & matches), sum(t in ws for t in terms) + bool(versions))
        if hit > score:
            best, score = line.strip(), hit
    return redact(best)[0][:160]
