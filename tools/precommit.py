#!/usr/bin/env python3
"""Git hooks for Memex. setup.sh installs the pre-commit check in two repos; it runs in whichever is committing:
  vault      refuse likely secrets or card numbers, leftover conflict markers, changes to existing raw/ sources
             (raw/ is create-only), and any commit whose author or committer isn't the vault's identity
  framework  refuse knowledge folders, vault config, embedded repositories (a vault added by mistake) and
             likely secrets outside tools/ (whose tests and patterns contain fake ones)
With --pre-push (the vault's pre-push hook): refuse every push unless the owner attached a private remote
(.memex/remote.json), and then allow only `memex push` (MEMEX_PUSH=1) to that URL, with no likely secrets in
the outgoing changes.
Only the owner bypasses it, from their own terminal (git commit --no-verify), e.g. after redacting a raw file;
the guard refuses --no-verify from agents.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from memexlib import DEFAULT_IDENTITY, FRAMEWORK, KNOWLEDGE_DIRS  # noqa: E402
from secretscan import hits  # noqa: E402

VERB = {"M": "modified", "D": "deleted", "T": "type changed"}
CONFLICT = re.compile(r"(?m)^(<{7} |>{7} )")
SCANNED = (".md", ".txt", ".canvas", ".base", ".json")


def git(*args):
    r = subprocess.run(["git", *args], capture_output=True)
    if r.returncode:
        sys.exit(f"Memex hook blocked — git {args[0]} failed, so the safety check could not finish.")
    # text=True would normalize carriage returns in paths. Keep the exact Git bytes.
    return r.stdout.decode("utf-8", errors="surrogateescape")


def block(title, items, advice, what="pre-commit: commit"):
    print(f"Memex {what} blocked — {title}:\n  " + "\n  ".join(items), file=sys.stderr)
    print(advice, file=sys.stderr)
    sys.exit(1)


def changes():
    """One header and one literal path per change. A rename is a deletion and an addition."""
    raw = git("diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev", "--no-ext-diff")
    fields = raw.split("\0")
    if fields.pop() or len(fields) % 2:
        sys.exit("Memex hook blocked — incomplete staged file listing.")
    pairs = iter(fields)
    for header, path in zip(pairs, pairs):
        _, mode, _, oid, status = header.split()
        yield path, status, mode, oid


def scan(staged, check_conflicts=False):
    found, markers = [], []
    for path, oid in staged:
        if not path.lower().endswith(SCANNED):
            continue
        content = git("cat-file", "blob", oid)
        if check_conflicts and CONFLICT.search(content):
            markers.append(path)
        found += [f"{path}: possible {label}" for label in hits(content)]
    if markers:
        block("unresolved merge conflicts", markers,
              "Edit each file: keep both sides' facts, remove the <<<<<<< / ======= / >>>>>>> lines, then commit again.")
    if found:
        block("possible secrets", found,
              "Remove them (store a pointer such as '1Password: <item>'). If this is a false positive, the owner commits "
              "from their own terminal with --no-verify.")


def framework():
    staged = list(changes())
    gitlinks = [path for path, _, mode, _ in staged if mode == "160000"]
    if gitlinks:
        block("embedded git repositories (a vault?) staged in the framework", gitlinks,
              "Unstage them (git rm --cached <path>) and add the folder to .git/info/exclude; vaults stay separate.")
    files = [(path, oid) for path, status, _, oid in staged if status != "D"]
    knowledge = [f for f, _ in files if f.split("/", 1)[0] in KNOWLEDGE_DIRS or f.endswith(".memex/vault.json")]
    if knowledge:
        block("knowledge files staged in the framework repo", knowledge,
              "The framework holds no knowledge: unstage them (git rm --cached <file>). Knowledge lives in your vault.")
    scan((f, oid) for f, oid in files if not f.startswith("tools/"))


def ident(var):
    m = re.match(r"^(.*) <(.*)> \d+ [+-]\d{4}$", git("var", var).strip())
    return (m.group(1), m.group(2)) if m else None


def vault(top: Path):
    try:
        cfg = json.loads((top / ".memex" / "vault.json").read_text(encoding="utf-8")).get("identity") or {}
    except Exception:
        cfg = {}
    want = (cfg.get("name") or DEFAULT_IDENTITY["name"], cfg.get("email") or DEFAULT_IDENTITY["email"])
    wrong = [f"{var.split('_')[1].lower()}: {got[0]} <{got[1]}>" if got else f"{var}: unknown"
             for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT") if (got := ident(var)) != want]
    if wrong:
        block(f"this vault only takes commits from {want[0]} <{want[1]}>", wrong,
              "Commit with `memex commit \"<op>: <title>\"`, or fix the vault's identity with `memex doctor --fix`.")
    staged = list(changes())
    raw_hits = [f"{path} ({VERB.get(status, status)})" for path, status, _, _ in staged
                if status != "A" and path.startswith("raw/")]
    if raw_hits:
        block("raw/ sources are immutable", raw_hits,
              "Annotate the wiki source page instead. The owner restores them (git restore --staged --worktree <file>) "
              "or, for a deliberate change such as a redaction, commits from their own terminal with --no-verify.")
    scan(((path, oid) for path, status, _, oid in staged if status != "D"), check_conflicts=True)


def pre_push(top: Path, url: str):
    import remote
    cfg = remote.settings(top)
    if not cfg:
        block("this vault is local-only, so pushing is disabled", [url or "(no URL)"],
              "Its history stays on this machine. The owner can attach a private remote with `memex remote set <url>`.",
              "pre-push: push")
    if url != cfg["url"]:
        block("the vault pushes only to the private remote the owner attached", ["unexpected destination"],
              "Nothing was pushed.", "pre-push: push")
    if os.environ.get("MEMEX_PUSH") != "1":
        block("push the vault with `memex push` (or let `memex commit` do it)", [url],
              "It checks the remote is still private and syncs first.", "pre-push: push")
    if remote.load(top).get("visibility") not in ("private", "local"):
        sys.exit("Memex pre-push blocked — no successful remote privacy check.")
    added = []
    for line in sys.stdin.read().splitlines():
        parts = line.split()
        if len(parts) != 4:
            sys.exit("Memex pre-push blocked — could not read the proposed ref update.")
        local_sha = parts[1]
        if not local_sha.strip("0"):
            block("deleting branches on the remote isn't allowed", [parts[2]], "Nothing was pushed.", "pre-push: push")
        log = git("log", "-p", "--no-color", "--format=", local_sha, "--not", "--remotes=origin")
        added += [l[1:] for l in log.splitlines() if l.startswith("+") and not l.startswith("+++")]
    found = hits("\n".join(added))
    if found:
        block("possible secrets in the commits being pushed", [f"possible {f}" for f in found],
              "Remove them in a new commit (store a pointer such as '1Password: <item>'), then memex push. Nothing was "
              "pushed.", "pre-push: push")


if __name__ == "__main__":
    top = Path(git("rev-parse", "--show-toplevel").removesuffix("\n")).resolve()
    if sys.argv[1:2] == ["--pre-push"]:
        pre_push(top, sys.argv[3] if len(sys.argv) > 3 else "")
    else:
        framework() if top == FRAMEWORK else vault(top)
