"""Read-only wiki graph. Only source citations and explicit basis links imply dependencies."""
from collections import Counter, defaultdict, deque
from datetime import date
from pathlib import Path
import hashlib
import json
import re
from typing import NamedTuple

import memexlib as ml
from memexlib import as_list
from markdown_notes import INLINE, prose, spans
from retrieval import RETIRED, current_page, docs


class Link(NamedTuple):
    target: str
    heading: str
    line: int
    kind: str
    path: str
    error: str


def references(doc):
    """Body references carry physical file lines. Metadata edges have no claim line."""
    for key in ("basis", "raw", "sources"):
        values = doc["fm"].get(key) or []
        # Legacy unquoted [[Name]] and [[First], [Second]] parse as nested lists.
        for item in values if isinstance(values, list) else [values]:
            value = ", ".join(map(str, item)) if isinstance(item, list) else str(item)
            links = list(ml.LINK.finditer(value))
            if not links and value.strip():
                yield value.strip(), "", 0, key
            for m in links:
                yield m[2].strip(), (m[3] or "")[1:], 0, key
    for i, line in prose(doc["body"].splitlines()):
        for m in ml.LINK.finditer(INLINE.sub("", line)):
            target = m[2].rstrip("\\").strip()
            if target:
                kind = "citation" if (m[4] or "").strip().lower() == "src" else "link"
                yield target, (m[3] or "")[1:].rstrip("\\"), doc["offset"] + i + 1, kind


def source_key(stem):
    """Keep every word and the date, ignoring punctuation and case."""
    return tuple(re.findall(r"[^\W_]+", stem.casefold()))


def iso(value):
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


class Wiki:
    def __init__(self, root: Path):
        self.root = root
        self.pages = {d["path"]: d for d in sorted(docs(root, "wiki"), key=lambda d: d["path"])}
        paths = [p for p in ml.iter_files(root, (".md",)) if not p.is_symlink()]
        self.index = ml.LinkIndex(root, paths)
        self.out = defaultdict(list)
        self.incoming = defaultdict(set)
        self.bases = defaultdict(set)
        self.citing = defaultdict(set)
        self.sources = defaultdict(set)
        self.rank_neighbors = defaultdict(set)
        self.raw_names = defaultdict(set)
        for p in paths:
            name = ml.rel(p, root)
            if name.startswith("raw/"):
                self.raw_names[source_key(p.stem)].add(name)
        self._files = {}
        self._ranges = {}
        for path, doc in self.pages.items():
            timeline = current_page(doc).get("timeline_lines", ())
            for target, heading, line, kind in references(doc):
                dest, error = self.resolve(target)
                if kind == "basis":
                    if dest in self.pages:
                        self.bases[dest].add(path)
                    else:
                        error = error or "basis must be a wiki page"
                elif dest.startswith(("raw/", "journal/")):
                    self.citing[dest].add(path)
                    self.sources[path].add(dest)
                elif kind in ("citation", "raw"):
                    error = error or "citation must point to raw/ or journal/"
                if dest and dest != path:
                    self.incoming[dest].add(path)
                    # Historical links remain navigable but cannot break a
                    # tie between otherwise equally relevant current answers.
                    if line not in timeline:
                        if dest in self.pages:
                            self.rank_neighbors[dest].add(path)
                        elif dest.startswith(("raw/", "journal/")):
                            self.rank_neighbors[path].add(dest)
                self.out[path].append(Link(target, heading, line, kind, dest, error))

    def resolve(self, target):
        choices = self.index.matches(target)
        if len(choices) != 1:
            return "", "ambiguous page" if choices else "missing page"
        return ml.rel(choices[0], self.root), ""

    def lookup(self, name):
        path, error = self.resolve(name)
        if error == "missing page":
            matches = [p for p, d in self.pages.items()
                       if name.casefold() in {a.casefold() for a in as_list(d["fm"].get("aliases"))}]
            if len(matches) == 1:
                return matches[0]
            if matches:
                error = "ambiguous alias"
        if error:
            raise ValueError(f"{error}: {name!r}. Try a vault-relative path.")
        return path

    def related(self, path):
        """Find co-citations through the inverted index, without rescanning the vault."""
        links = {edge.path for edge in self.out[path]}
        if path not in self.pages:
            # Preserve direct navigation from a journal, raw note or index without
            # turning its outbound links into dependencies of every wiki lookup.
            text = (self.root / path).read_text(encoding="utf-8", errors="replace")
            body = ml.frontmatter(text)[1]
            links = {self.resolve(target)[0] for target, *_ in references({"fm": {}, "body": body, "offset": 0})}
        sources = {p for p in links if p != path and p.startswith(("raw/", "journal/"))}
        counts = Counter(p for src in sources for p in self.citing[src] if p != path)
        targets = links.intersection(self.pages) - {path}
        return {"Links here": sorted(self.incoming[path]), "Links to": sorted(targets),
                "Cites": sorted(sources),
                "Cites the same sources": sorted(counts, key=lambda p: (-counts[p], p))[:10]}

    def impact(self, path):
        """Breadth first, one shortest dependency chain per affected page. Cycles terminate."""
        queue = deque([[path]])
        seen = {path}
        while queue:
            chain = queue.popleft()
            last = chain[-1]
            for page in sorted(self.citing[last] | self.bases[last]):
                if page in seen:
                    continue
                seen.add(page)
                route = chain + [page]
                queue.append(route)
                yield {"path": page, "chain": route, "status": self.pages[page]["fm"].get("status", "")}

    def passage(self, edge):
        """Return source body lines, zero-based start offset and error. Never widen a bad anchor."""
        if edge.error:
            return [], 0, edge.error
        path = edge.path
        if not path.startswith(("raw/", "journal/")) or not self.citing.get(path):
            return [], 0, "not a source"
        if path not in self._files:
            text = (self.root / path).read_text(encoding="utf-8", errors="replace")
            body = ml.frontmatter(text)[1]
            if len(self._files) >= 16:  # a full review should not retain every raw transcript
                self._files.pop(next(iter(self._files)))
            self._files[path] = body.splitlines(), text.count("\n") - body.count("\n")
        lines, offset = self._files[path]
        if not edge.heading:
            return lines, offset, ""
        key = path, edge.heading
        if key not in self._ranges:
            self._ranges[key] = list(spans(lines, edge.heading))
        matches = self._ranges[key]
        if len(matches) != 1:
            return [], 0, "ambiguous anchor" if matches else "missing anchor"
        start, end = matches[0]
        return lines[start:end], offset + start, ""

    def snapshot(self, paths):
        """Capture what the reader used. Ignore cosmetic metadata and the owner's review date."""
        paths = sorted(set(paths))
        payload = []
        for path in paths:
            if path not in self.pages:
                raise ValueError(f"basis requires a compiled wiki page: {path}")
            doc = self.pages[path]
            fm = doc["fm"]
            payload.append([path, fm.get("status"), fm.get("summary"), doc["body"]])
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        return {"basis": [f"[[{p[:-3]}]]" for p in paths],
                "basis_digest": "v1-" + hashlib.sha256(data).hexdigest()}

    def replacement(self, edge):
        """Suggest only. Never silently use a guess as evidence, even on a unique match."""
        if edge.path in self.pages and self.pages[edge.path]["fm"].get("type") == "source":
            candidates = {e.path for e in self.out[edge.path]
                          if e.kind == "raw" and not e.error and e.path.startswith("raw/")}
        elif edge.error == "missing page" and "/" not in edge.target:
            # Older source-page titles have the date last, immutable originals have it first.
            match = re.fullmatch(r"(.+) (\d{4}-\d{2}-\d{2})", edge.target.removesuffix(".md"))
            if not match or not iso(match[2]):
                return ""
            candidates = self.raw_names[source_key(match[2] + " " + match[1])]
        else:
            return ""
        return next(iter(candidates)) if len(candidates) == 1 else ""

    def issues(self, path):
        doc = self.pages[path]
        fm = doc["fm"]
        if str(fm.get("status")) in RETIRED:
            return
        for i, line in prose(doc["body"].splitlines()):
            if re.match(r"^>\s*\[!conflict\]", line, re.I):
                yield "conflict", doc["offset"] + i + 1, "owner decision needed"
        checked = iso(fm.get("filed") or fm.get("updated"))
        basis = [e for e in self.out[path] if e.kind == "basis"]
        digest = fm.get("basis_digest")
        if digest and not basis:
            yield "basis", 0, "snapshot has no basis links"
        elif digest and all(not e.error for e in basis):
            current = self.snapshot(e.path for e in basis)
            if current["basis_digest"] != digest:
                yield "basis", 0, "basis changed since the saved snapshot"

        for edge in self.out[path]:
            if edge.kind == "basis":
                if edge.error:
                    yield "basis", 0, f"{edge.target}: {edge.error}"
                    continue
                parent = self.pages[edge.path]["fm"]
                changed = iso(parent.get("updated"))
                if edge.path == path:
                    yield "basis", 0, "self reference"
                elif str(parent.get("status")) in RETIRED:
                    yield "basis", 0, f"{edge.path} is {parent['status']}"
                elif digest:
                    continue
                elif not checked or not changed:
                    yield "basis", 0, f"{edge.path}: missing or invalid comparison date"
                elif changed > checked:
                    yield "basis", 0, f"{edge.path} updated {changed}, last checked {checked}"
            elif edge.kind in ("raw", "citation", "sources") or edge.path.startswith(("raw/", "journal/")):
                error = edge.error or (self.passage(edge)[2] if edge.heading else "")
                if error:
                    target = edge.target + ("#" + edge.heading if edge.heading else "")
                    hint = self.replacement(edge)
                    detail = f"{target}: {error}" + (f" — check {hint}" if hint else "")
                    yield "citation", edge.line, detail

    def review(self):
        priority = {"conflict": 0, "citation": 1, "basis": 2}
        rows = []
        for path in self.pages:
            for kind, line, detail in set(self.issues(path)):
                rows.append(dict(path=path, line=line, kind=kind, detail=detail))
        return sorted(rows, key=lambda r: (priority[r["kind"]], r["path"], r["line"], r["detail"]))
