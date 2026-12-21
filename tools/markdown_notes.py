"""Line-preserving Markdown primitives for reading, citation lookup and link checks."""
import re
from typing import NamedTuple

from memexlib import frontmatter, norm_heading

FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$")
INLINE = re.compile(r"(`+)[^`\n]*?\1")


class Heading(NamedTuple):
    index: int
    level: int
    title: str


def prose(lines):
    """Yield non-fenced lines and their original zero-based indices. A fence still open at the end means the fences
    are broken (an answer clipped mid-block, a closing fence glued to text), and every heading after the break would
    vanish, so then no line counts as code."""
    fenced, fence = set(), ""
    for i, line in enumerate(lines):
        match = FENCE.match(line)
        if fence:
            fenced.add(i)
            if match and match[1].startswith(fence) and not line[match.end():].strip():
                fence = ""
        elif match:
            fence = match[1]
            fenced.add(i)
    if fence:
        fenced = set()
    for i, line in enumerate(lines):
        if i not in fenced:
            yield i, line


def headings(lines):
    for i, line in prose(lines):
        m = HEADING.match(line)
        if m:
            yield Heading(i, len(m[1]), re.sub(r"\s+#+$", "", m[2]))


def spans(lines, title):
    """All matching [start, end) sections, including nested headings."""
    if title.startswith("^"):
        for i, line in prose(lines):
            if line.rstrip().split()[-1:] == [title]:
                yield i, i + 1
        return
    want = norm_heading(title)
    stack = []
    for h in headings(lines):
        while stack and stack[-1].level >= h.level:
            yield stack.pop().index, h.index
        if norm_heading(h.title) == want:
            stack.append(h)
    while stack:
        yield stack.pop().index, len(lines)


def section(text, title):
    lines = frontmatter(text)[1].splitlines()
    matches = list(spans(lines, title))
    if len(matches) > 1:
        raise ValueError(f"ambiguous heading {title!r} ({len(matches)} matches). Read the whole page.")
    if matches:
        start, end = matches[0]
        return "\n".join(lines[start:end]).rstrip() + "\n"
