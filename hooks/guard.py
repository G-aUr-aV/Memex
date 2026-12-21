#!/usr/bin/env python3
"""Memex pre-tool guard: one script for Claude Code, Codex and Hermes.

Wiring (rendered into the vault by `memex sync`, and installed globally by setup.sh):
  Claude Code  PreToolUse     Edit|Write|MultiEdit|NotebookEdit|Bash  <vault>/.claude/settings.json, ~/.claude/settings.json
  Codex        PreToolUse     apply_patch|Edit|Write|Bash             <vault>/.codex/hooks.json, ~/.codex/hooks.json
  Hermes       pre_tool_call  write_file|patch|terminal               ~/.hermes/config.yaml

It enforces the ownership table in the vault's AGENTS.md for paths inside THE VAULT ($MEMEX_VAULT, or
"vault" in ~/.config/memex/config.json), whatever directory the agent is working in. Paths outside the
vault pass, and with no vault configured every call passes.
  notes/     the owner's writing: never written, moved or deleted by an agent
  raw/       create-only: existing sources are immutable
  journal/   create-only, except edits confined to the `> [!brief]` callout; never deleted
  wiki/      `> [!mine]` blocks survive verbatim; full overwrites may not shrink a page by >30%
  content    deleting files in wiki/ inbox/ outputs/ goes through `memex rm` (trash + backlink check)
  managed    files rendered from the framework by `memex sync` (AGENTS.md, .claude/skills, …) are never
             changed inside the vault; .git/, .memex/vault.json and .memex/state.json belong to the owner and the tools
  container  the vault, or a folder holding it (such as the framework clone), is never deleted or moved;
             where the vault sits inside that folder, `git clean -ff/-x/-X` and `git stash --all` are blocked
  outside    an agent whose session runs outside the vault (in another project) changes the vault only
             through the inbox, with `memex capture` (`--action update|supersede|delete` to change a page):
             its file tools, shell writes, `memex rm|file` and `obsidian` writes into the vault are blocked
  owner-only attaching or changing the vault's remote, moving the vault and uninstalling Memex
             (`memex remote set|remove`, `memex move`, `memex uninstall`, `setup.sh --remote|--uninstall|
             --remove-agents`) are the owner's to run; agents hand over the command. In the vault, raw
             `git push` and `git remote …` changes are blocked: `memex commit`/`memex push` sync it
Shell commands get a best-effort check (rm, mv, sed -i, redirects, obsidian delete… naming protected
files). A here-document or here-string is checked as code only when a shell reads it; otherwise it is data,
apart from the $(…) and `…` the shell runs in an unquoted one. Git history and the
pre-commit hook remain the backstop.
Exit 2 blocks the call and stderr is the reason: Claude Code, Codex and Hermes all accept this.
"""
import sys

sys.dont_write_bytecode = False  # runs on every tool call: cache the modules below even under PYTHONDONTWRITEBYTECODE=1
import glob  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shlex  # noqa: E402

FOLD = sys.platform == "darwin" or os.name == "nt"  # case-insensitive filesystems by default


def fold(s):
    return s.lower() if FOLD else s


def configured_vault():
    v = os.environ.get("MEMEX_VAULT")
    if not v:
        try:
            with open(os.path.join(os.path.expanduser("~"), ".config", "memex", "config.json"), encoding="utf-8") as f:
                v = (json.load(f) or {}).get("vault")
        except Exception:
            v = None
    if not v:
        return None
    v = os.path.realpath(os.path.expanduser(str(v)))
    return v if os.path.isdir(v) else None


FRAMEWORK = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
ROOT = configured_vault()
MINE = re.compile(r"(?im)^> \[!mine\][+-]?[^\n]*\n(?:>[^\n]*(?:\n|$))*")
BRIEF = re.compile(r"(?m)^> \[!brief\][+-]?[^\n]*\n(?:>[^\n]*(?:\n|$))*")
PLACEHOLDERS = {"", "(none yet)", "(none yet.)", "-"}
SHRINK_EXEMPT = {"wiki/hot.md"}
IMMUTABLE = {"raw", "notes", "journal"}            # never deleted, moved or overwritten by an agent
CONTENT = IMMUTABLE | {"wiki", "inbox", "outputs"}  # deletions here go through `memex rm`
OWNER_ONLY = {".memex/vault.json", ".memex/state.json", ".memex/sessions.jsonl", ".memex/backup.json",
              ".memex/remote.json"}
PYTHONS = {"python", "python3"}
OBSIDIAN_WRITES = re.compile(r"delete|move|rename|create|write|append|prepend|set|remove|toggle|eval|plugin", re.I)
OUTSIDE_SESSION = False  # set by evaluate(): the agent's session runs outside the vault
DELETE_VERBS = {"rm", "rmdir", "unlink", "shred", "trash", "srm"}
WRITE_VERBS = {"truncate", "tee"}
COPY_VERBS = {"cp", "install", "rsync", "ln"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
STDIN_SHELLS = SHELLS | {"eval", "source", "."}  # run what they read on stdin as shell
INLINE = {"python": "-c", "python3": "-c", "perl": "-e", "node": "-e", "ruby": "-e", "osascript": "-e"}
HEREDOC = re.compile(r"""<<(-?)[ \t]*((?:[^\s;&|()<>'"\\]|\\.|'[^']*'|"[^"]*")+)""")
PROTECTED_DIR = re.compile(r"(?<![\w.-])(?:notes|raw|journal|\.git|\.memex)/", re.I)
SEPARATORS = ";&|()\n"
REDIRECTS = {">", ">>", ">|", ">&", "&>", "&>>", "<>", "<", "<<", "<<<", "<&"}
WRAPPERS = {  # options that consume another word
    "sudo": {"-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt"},
    "nice": {"-n", "--adjustment"}, "env": {"-u", "--unset"},
    "xargs": {"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "--max-args", "--max-procs"},
    "command": set(), "exec": {"-a"}, "nohup": set(), "time": {"-f", "-o"},
}
_managed = None


class Deny(Exception):
    pass


def where(path, cwd):
    """Return (vault-relative posix path, top folder) for a path inside the vault, else None."""
    if not path or not ROOT:
        return None
    path = os.path.expandvars(os.path.expanduser(str(path)))
    if not os.path.isabs(path):
        path = os.path.join(cwd, path)
    real = os.path.realpath(path)
    if fold(real) == fold(ROOT):
        return ".", "."
    if not fold(real).startswith(fold(ROOT) + os.sep):
        return None
    r = real[len(ROOT) + 1:].replace(os.sep, "/")
    return r, r.split("/", 1)[0].lower()


def holds_vault(path):
    """True if path is the vault or a folder that contains it."""
    if not ROOT:
        return False
    real = fold(os.path.realpath(path).rstrip(os.sep))
    return fold(ROOT) == real or fold(ROOT).startswith(real + os.sep)


def managed():
    """Files and folders `memex sync` renders into the vault (from .memex/state.json)."""
    global _managed
    if _managed is None:
        try:
            with open(os.path.join(ROOT, ".memex", "state.json"), encoding="utf-8") as f:
                state = json.load(f)
            _managed = ({fold(k) for k in state.get("files", {})}, [fold(d).rstrip("/") + "/" for d in state.get("dirs", [])])
        except Exception:
            _managed = (set(), [])
    return _managed


def is_managed(r):
    files, dirs = managed()
    fr = fold(r)
    return fr in files or any(fr.startswith(d) for d in dirs)


def check_outside(r):
    """From a session outside the vault, knowledge goes in only through the inbox (memex capture)."""
    if OUTSIDE_SESSION and r != ".":
        raise Deny(f"{r}: agents working outside the vault don't write, move or delete vault files. Queue it "
                   "instead: memex capture --title \"…\" --domain … for new knowledge, plus --action "
                   "update|supersede|delete --target \"<Page>\" to change a page. A session in the vault applies "
                   "it under the vault's rules.")


def outside_target(tok, cwd):
    if OUTSIDE_SESSION and tok and not tok.startswith("-"):
        w = where(tok, cwd)
        if w:
            check_outside(w[0])


def worktree(path):
    """The git working tree that holds path, or None."""
    while not os.path.exists(os.path.join(path, ".git")):
        if os.path.dirname(path) == path:
            return None
        path = os.path.dirname(path)
    return path


def owner_path(r):
    return fold(r) in OWNER_ONLY or fold(r.split("/", 1)[0]) == ".git"


def check_owned(r):
    if owner_path(r):
        raise Deny(f"{r} holds the vault's settings or sync state; only the owner (or memex setup/sync) changes it.")
    if is_managed(r):
        raise Deny(f"{r} is rendered from the Memex framework by `memex sync`, so a change here would be overwritten. "
                   f"Change it in the framework ({FRAMEWORK}) with the owner's approval, or propose a vault-only rule "
                   "for .memex/local.md.")


def read(path):
    with open(path, encoding="utf-8", errors="ignore") as f:
        return f.read()


def apply_edits(old, edits):
    """edits: list of (old_string, new_string, replace_all). Returns (new_text, all_found)."""
    new, found = old, True
    for o, n, all_ in edits:
        if not o:
            continue
        if o not in new:
            found = False
            continue
        new = new.replace(o, n) if all_ else new.replace(o, n, 1)
    return new, found


def block_body(block):
    lines = block.rstrip("\n").split("\n")[1:]
    return "\n".join(l.lstrip(">").strip() for l in lines).strip()


def real_mine_blocks(text):
    return [b for b in MINE.findall(text) if block_body(b).lower() not in PLACEHOLDERS]


# ---------- tool payloads -> operations ----------

def parse_patch(text):
    """Codex apply_patch / Hermes patch(mode=patch) format -> operations."""
    ops, cur = [], None
    for line in text.splitlines():
        for tag, kind in (("*** Add File: ", "add"), ("*** Update File: ", "update"), ("*** Delete File: ", "delete")):
            if line.startswith(tag):
                cur = {"kind": kind, "path": line[len(tag):].strip(), "lines": [], "hunks": [[]], "move": None}
                ops.append(cur)
                break
        else:
            if line.startswith("*** Move to: ") and cur and cur["kind"] == "update":
                cur["move"] = line[len("*** Move to: "):].strip()
            elif line.startswith("***") or cur is None:
                continue
            elif cur["kind"] == "add":
                cur["lines"].append(line[1:] if line.startswith("+") else line)
            elif cur["kind"] == "update":
                if line.startswith("@@"):
                    cur["hunks"].append([])
                else:
                    cur["hunks"][-1].append(line)
    out = []
    for op in ops:
        if op["kind"] == "add":
            out.append(("write", op["path"], "\n".join(op["lines"]) + "\n"))
        elif op["kind"] == "delete":
            out.append(("delete", op["path"], None))
        else:
            edits = []
            for h in op["hunks"]:
                if not any(l[:1] in "+-" for l in h if l):
                    continue
                old = "\n".join(l[1:] if l[:1] in " -" else l for l in h if l[:1] != "+")
                new = "\n".join(l[1:] if l[:1] in " +" else l for l in h if l[:1] != "-")
                edits.append((old, new, False))
            out.append(("edit", op["path"], edits))
            if op["move"]:
                out.append(("move", op["path"], op["move"]))
    return out


def shell_text(cmd):
    if isinstance(cmd, list):  # Codex may send argv, e.g. ["bash", "-lc", "…"]
        if len(cmd) >= 3 and os.path.basename(str(cmd[0])) in SHELLS and str(cmd[1]).startswith("-") and "c" in str(cmd[1]):
            return str(cmd[2])
        return " ".join(shlex.quote(str(c)) for c in cmd)
    return str(cmd or "")


def operations(d):
    tool = d.get("tool_name") or ""
    ti = d.get("tool_input") or d.get("args") or {}
    if not isinstance(ti, dict):
        ti = {"command": ti}
    cmd = ti.get("command")
    if tool in ("Bash", "terminal", "shell", "exec_command", "local_shell"):
        shell = shell_text(cmd if cmd is not None else ti.get("cmd"))
        # A patch piped through a shell needs both checks. A marker never suppresses the shell check.
        return [("shell", None, shell)] + (parse_patch(shell) if "*** Begin Patch" in shell else [])
    patch = ti.get("patch") or ti.get("input") or cmd or ""
    if tool == "apply_patch" or (tool == "patch" and (ti.get("mode") == "patch" or "*** Begin Patch" in str(patch))):
        return parse_patch(str(patch))
    if tool in ("Write", "write_file"):
        return [("write", ti.get("file_path") or ti.get("path"), ti.get("content", ""))]
    if tool in ("Edit", "patch"):
        return [("edit", ti.get("file_path") or ti.get("path"),
                 [(ti.get("old_string", ""), ti.get("new_string", ""), bool(ti.get("replace_all")))])]
    if tool == "MultiEdit":
        return [("edit", ti.get("file_path"),
                 [(e.get("old_string", ""), e.get("new_string", ""), bool(e.get("replace_all"))) for e in ti.get("edits") or []])]
    if tool == "NotebookEdit":
        return [("edit", ti.get("notebook_path"), None)]
    return []


# ---------- rules ----------

def check_write(r, top, path, content):
    exists = os.path.exists(path)
    if top == "notes":
        raise Deny(f"{r} is the owner's own writing (notes/). Suggest the text in chat instead.")
    if top == "raw" and exists:
        raise Deny(f"{r} is an immutable raw source. Put annotations on the wiki source page instead.")
    if top == "journal" and exists:
        raise Deny(f"{r} is the owner's journal. You may only create today's note or edit its > [!brief] block.")
    if top == "wiki" and exists and path.endswith(".md") and content is not None:
        old = read(path)
        check_mine(r, old, content)
        if r not in SHRINK_EXEMPT and len(old) > 400 and len(content) < 0.7 * len(old):
            raise Deny(f"overwriting {r} would shrink it by more than 30%. Use surgical edits (or split the page) instead of rewriting it.")


def check_mine(r, old, new):
    # An old block must reappear as an exact block, so appending lines inside it (writing in the owner's voice) is blocked too.
    new_blocks = {b.rstrip("\n") for b in MINE.findall(new)}
    for block in real_mine_blocks(old):
        if block.rstrip("\n") not in new_blocks:
            raise Deny(f"this edit would change, extend or remove one of the owner's > [!mine] blocks in {r}. Keep it verbatim and write outside it (leave a blank line after it).")


def check_edit(r, top, path, edits):
    if top == "notes":
        raise Deny(f"{r} is the owner's own writing (notes/). Suggest the text in chat instead.")
    if not os.path.exists(path):
        return
    if top == "raw":
        raise Deny(f"{r} is an immutable raw source. Put annotations on the wiki source page instead.")
    if top not in ("journal", "wiki") or not path.endswith(".md"):
        return
    old = read(path)
    if edits is None:
        raise Deny(f"{r}: this kind of edit can't be checked; use a plain text edit.")
    new, found = apply_edits(old, edits)
    if top == "journal":
        if not found:
            raise Deny(f"{r}: couldn't match this edit to the file's current text. Re-read it and edit exact lines of the > [!brief] block.")
        if BRIEF.sub("", old) != BRIEF.sub("", new):
            raise Deny(f"{r}: only the > [!brief] callout may be edited (keep every line of it starting with '>').")
    elif top == "wiki":
        if not found and real_mine_blocks(old):
            raise Deny(f"{r}: couldn't match this edit to the file's current text, so the owner's > [!mine] blocks can't be verified. Re-read the file and edit exact lines.")
        check_mine(r, old, new)


def check_delete(r, top):
    if r == ".":
        raise Deny(f"this would delete or move the Memex vault ({ROOT}) or a folder that contains it.")
    if top in IMMUTABLE:
        raise Deny(f"{r} can't be deleted: raw/ is immutable, and notes/ and journal/ belong to the owner.")
    check_owned(r)
    if top in CONTENT:
        raise Deny(f"delete {r} with `memex rm \"{r}\"`, which checks backlinks and keeps a copy in .trash/.")


def check_move(r, top):
    if r == ".":
        raise Deny(f"this would move the Memex vault ({ROOT}) or a folder that contains it; the vault's path is recorded in ~/.config/memex/config.json.")
    if top in IMMUTABLE:
        raise Deny(f"{r} can't be moved or renamed: raw/ is immutable, and notes/ and journal/ belong to the owner.")
    check_owned(r)


def arithmetic(text, i):
    """Length of the (( … )) or $(( … )) at i, where << is a shift, not a here-document."""
    depth = 0
    for j in range(i, len(text)):
        depth += {"(": 1, ")": -1}.get(text[j], 0)
        if depth == 0 and text[j] == ")":
            return j + 1 - i
    return len(text) - i


def shell_parts(text, body=False):
    """Read shell text as the shell does: quotes, comments, $(…), `…`, arithmetic and here-documents.
    Returns the text without comments and here-document bodies (each `<<WORD` becomes `<< \\0N`), the bodies
    as [(text, literal)], and, for an unquoted here-document body (body=True), its top-level $(…) and `…`."""
    out, bodies, pending, subs = [], [], [], []
    stack = [("H" if body else "", None)]  # contexts: "" or "(" or "`" read as shell; "H" a body; quotes
    i = 0
    while i < len(text):
        c, ctx, step = text[i], stack[-1][0], 1
        if ctx in ("'", "$'"):
            if c == "'":
                stack.pop()
            elif c == "\\" and ctx == "$'":
                step = 2
        elif c == "\\":
            step = 2
        elif c == '"' and ctx == '"':
            stack.pop()
        elif text.startswith("$((", i) or (text.startswith("((", i) and ctx in ("", "(", "`")):
            step = arithmetic(text, i)
        elif text.startswith("$(", i) or (c == "`" and ctx != "`"):
            stack.append(("(" if c == "$" else "`", i + 1 + (c == "$")))
            step = 1 + (c == "$")
        elif (c == ")" and ctx == "(") or (c == "`" and ctx == "`"):
            start = stack.pop()[1]
            if start is not None and len(stack) == 1 and body:
                subs.append(text[start:i])
        elif ctx in ('"', "H"):
            pass
        elif c == "(" and ctx == "(":
            stack.append(("(", None))
        elif c == "#" and (i == 0 or text[i - 1] in " \t\n;&|()"):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
            continue
        elif c in "'\"" or text.startswith("$'", i):
            stack.append((text[i:i + 2] if c == "$" else c, None))
            step = 1 + (c == "$")
        elif text.startswith("<<<", i):  # a here-string
            step = 3
        elif match := HEREDOC.match(text, i):
            delimiter = re.sub(r"""\\(.)|['"]""", r"\1", match[2])
            pending.append((len(bodies), delimiter, match[1] == "-"))
            bodies.append(("", delimiter != match[2]))
            out.append(f"<< \0{len(bodies) - 1} ")
            i = match.end()
            continue
        elif c == "\n" and pending:  # the bodies start on the next line, in operator order
            out.append(c)
            i += 1
            for n, delimiter, tabs in pending:
                lines = []
                while i < len(text):
                    end = text.find("\n", i)
                    end = len(text) if end < 0 else end
                    line = text[i:end].lstrip("\t") if tabs else text[i:end]
                    i = end + 1
                    if line == delimiter:
                        break
                    lines.append(line)
                bodies[n] = ("\n".join(lines), bodies[n][1])
            pending = []
            continue
        out.append(text[i:i + step])
        i += step
    return "".join(out), bodies, subs


def tokens(cmd, cwd):
    punctuation = SEPARATORS + "<>"
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=punctuation)
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        for word in lex:
            if word and not word.strip(punctuation):
                # shlex groups adjacent punctuation, including a semicolon followed by newlines.
                yield from re.findall(r"&>>?|>>|>\||>&|<<<|<<|<>|<&|.", word, re.S)
            else:
                yield word
    except ValueError:
        if where(cwd, cwd) or fold(ROOT) in fold(cmd):
            raise Deny("couldn't parse this vault command. Check quoting or split it into simpler calls.")
        yield from cmd.split()


def protected(tok, cwd, tops, whole=False, owned=False):
    """Existing vault paths in tops, plus new notes and (when owned) managed and owner-only paths.
    With whole=True, the vault itself or a folder containing it counts too (reported as ".").
    A glob counts for what it matches and for its literal name (quoted, or matching nothing)."""
    if not tok or tok.startswith("-") or not ROOT:
        return None
    names = [tok]
    if any(c in tok for c in "*?["):
        try:
            names += glob.glob(os.path.join(cwd, os.path.expandvars(os.path.expanduser(tok))))
        except re.error:  # an invalid range such as [6-1] matches nothing
            pass
    for name in names:
        w = where(name, cwd)
        if not w:
            if whole and holds_vault(os.path.join(cwd, os.path.expandvars(os.path.expanduser(name)))):
                return ".", "."
            continue
        r, top = w
        if r == ".":
            if whole:
                return w
        elif owned and (owner_path(r) or is_managed(r)):
            return w
        elif top in tops and (top == "notes" or os.path.exists(os.path.join(ROOT, r))):
            return w
    return None


def check_output(target, cwd, how="overwrite"):
    outside_target(target, cwd)
    w = protected(target, cwd, IMMUTABLE, owned=True)
    if not w:
        return
    if w[1] in IMMUTABLE:
        raise Deny(f"this command would {how} {w[0]}; raw/ is immutable and notes/ and journal/ belong to the owner.")
    check_owned(w[0])


def q(arg):
    """Quote an argument for the owner to paste, keeping a leading ~/ expandable."""
    if arg.startswith("~/"):
        return "~/" + (shlex.quote(arg[2:]) if arg[2:] else "")
    return shlex.quote(arg)


def owner_only(what, command):
    raise Deny(f"{what} is the owner's decision, so agents don't run it. If the owner asked for it, tell them to run "
               f"this in their terminal:  {command}")


def check_owner_only(verb, args):
    """memex remote set|remove, memex move, memex uninstall and the matching setup.sh / vault.py forms."""
    if verb in PYTHONS and args and not args[0].startswith("-"):
        verb, args = os.path.basename(args[0]), args[1:]
    elif verb in SHELLS and args and os.path.basename(args[0]) == "setup.sh":
        verb, args = "setup.sh", args[1:]
    words = [a for a in args if not a.startswith("-")]
    cmd = " ".join(["memex"] + [q(a) for a in args])
    if verb in ("memex", "memex.py"):
        if words[:1] in (["rm"], ["file"]):
            check_outside(f"memex {words[0]}")
        if words[:1] == ["remote"] and words[1:2] and words[1] in ("set", "add", "remove", "rm"):
            owner_only("Attaching or changing the vault's git remote", cmd)
        if words[:1] in (["move"], ["uninstall"]):
            owner_only("Moving the vault or uninstalling Memex", cmd)
    elif verb == "vault.py" and words[:1] in (["uninstall"], ["move"], ["setup"]) and \
            (words[0] != "setup" or any(a.split("=")[0] == "--remote" for a in args)):
        owner_only("This vault operation", "python3 tools/vault.py " + " ".join(q(a) for a in args))
    elif verb == "integrate.py" and "--remove" in args:
        owner_only("Removing the agent wiring", "bash setup.sh --remove-agents")
    elif verb == "setup.sh":
        flags = {a.split("=")[0] for a in args}
        if flags & {"--remote", "--uninstall", "--remove-agents"}:
            owner_only("This setup step", "bash setup.sh " + " ".join(q(a) for a in args))


def check_git(args, cwd):
    hook_override = targets_vault = False
    while args and args[0].startswith("-"):  # global options: git -C <dir> …, git -c k=v …
        opt, args = args[0], args[1:]
        if opt in ("-C", "-c", "--config-env", "--git-dir", "--work-tree") and args:
            opt += ("=" if opt.startswith("--") else "") + args[0]
            args = args[1:]
        if opt.startswith("-C"):
            cwd = os.path.join(cwd, os.path.expanduser(opt[2:]))
        elif opt.startswith(("--git-dir=", "--work-tree=")) and where(opt.partition("=")[2], cwd):
            targets_vault = True
        elif opt.lower().startswith(("-ccore.hookspath=", "--config-env=core.hookspath=")):
            hook_override = True
    if not args:
        return
    targets_vault = targets_vault or where(cwd, cwd) is not None
    sub, rest = args[0], args[1:]
    for i, option in enumerate(rest):
        if option == "--":
            break
        if option.startswith("--output=") or (option == "--output" and i + 1 < len(rest)):
            target = option[len("--output="):] if "=" in option else rest[i + 1]
            check_output(target, cwd)
            # The vault's settings let git diff, log and show run unasked, so in the vault they only read.
            if not OUTSIDE_SESSION and not where(target, cwd):
                raise Deny("git --output here may only write inside the vault. Read the output directly instead.")
    if sub == "diff" and not OUTSIDE_SESSION:  # with --no-index, or outside its repository, git diff reads any file
        tree = None if "--no-index" in rest else worktree(os.path.realpath(cwd))
        for a in rest:
            path = os.path.realpath(os.path.join(cwd, os.path.expandvars(os.path.expanduser(a))))
            if (not a.startswith("-") and not where(a, cwd) and (os.path.isfile(path) or os.path.isdir(path))
                    and not (tree and fold(path + os.sep).startswith(fold(tree + os.sep)))):
                raise Deny(f"git diff would read {a}, outside the vault. Use your file tools, which check permissions.")
    flags = [a for a in rest if a.startswith("-")]
    short = "".join(a[1:] for a in flags if not a.startswith("--"))
    if sub == "clean":
        if targets_vault:
            raise Deny("git clean inside the vault would delete uncommitted captures and notes.")
        forces = short.count("f") + flags.count("--force")
        if holds_vault(cwd) and (forces >= 2 or "x" in short or "X" in short):
            raise Deny(f"this git clean could delete the Memex vault ({ROOT}), which sits inside this folder and "
                       "has no remote. Clean specific paths instead.")
    if targets_vault:
        # git takes any unambiguous prefix (--no-veri), and -n after other letters that take no value (-en, -on)
        if hook_override or any(len(a) > 8 and "--no-verify".startswith(a) for a in flags) or (
                sub == "commit" and any(re.match(r"^-[aeiopqsvz]*n", a) for a in flags)):
            raise Deny("vault git hooks must run. Use memex commit for vault changes.")
        # git restore without --staged (or with --worktree) discards working-tree edits, like git checkout -- <path>.
        restores_files = sub == "restore" and (
            any(f.startswith("--w") for f in flags) or "W" in short or not ("--staged" in flags or "S" in short))
        if (sub in ("checkout", "switch") or (sub == "reset" and {"--hard", "--merge", "--keep"}.intersection(flags))
                or (sub == "stash" and rest[:1] not in (["list"], ["show"])) or restores_files):
            raise Deny(f"git {sub} can replace protected vault files. Leave this operation to the owner.")
        if sub == "push":
            raise Deny("the vault isn't pushed with git push: `memex commit` syncs it (or `memex push`), and only to "
                       "the private remote the owner attached.")
        if sub == "remote" and rest and rest[0] in ("add", "set-url", "remove", "rm", "rename", "set-head"):
            owner_only("Changing the vault's git remotes", "memex remote set <url>   (or: memex remote remove)")
        if sub == "config":
            keys = [a.lower() for a in rest if not a.startswith("-")]
            writes = (len(keys) > 1 and keys[0] != "get") or any(
                a.startswith(("--unset", "--remove-section", "--rename-section")) for a in flags)
            if writes and any(k.startswith(("remote.", "core.hookspath", "url.")) for k in keys):
                raise Deny("only `memex remote set` (owner) and `memex doctor --fix` change the vault's remote or hooks.")
    if sub == "stash" and holds_vault(cwd) and ("--all" in flags or "a" in short):
        raise Deny(f"git stash --all would sweep the Memex vault ({ROOT}), which sits inside this folder, into a stash.")
    if sub in ("rm", "mv", "checkout", "restore"):
        paths = [a for a in rest if not a.startswith("-")]
        for a in paths:
            w = protected(a, cwd, CONTENT if sub in ("rm", "mv") else IMMUTABLE, whole=True, owned=True)
            if w:
                raise Deny(f"git {sub} on {w[0]} isn't allowed: raw/ is immutable, notes/ and journal/ belong "
                           "to the owner, and other files are removed with `memex rm` or moved with `obsidian move`.")


def command_words(segment, cwd):
    """Check redirections and unwrap common command prefixes. xargs adds paths we cannot see.
    Also returns what the command reads on stdin: here-document placeholders and here-strings."""
    words, stdin = [], []
    it = iter(segment)
    for word in it:
        if word in REDIRECTS:
            target = next(it, "")
            if ">" in word and not (word == ">&" and re.fullmatch(r"\d+-?|-", target)):  # 2>&1, >&2, 2>&-: no file
                check_output(target, cwd)
            elif word in ("<<", "<<<"):
                stdin.append((word, target))
        else:
            words.append(word)
    dynamic = False
    while words:
        prefix = os.path.basename(words[0])
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words = words[1:]
        elif prefix in WRAPPERS:
            dynamic |= prefix == "xargs"
            words = words[1:]
            while words and words[0].startswith("-"):
                option = words[0]
                words = words[2 if option in WRAPPERS[prefix] else 1:]
                if option == "--":
                    break
        else:
            break
    return words, dynamic, stdin


def check_program(program, cwd):
    # Inline code isn't shell syntax. Refuse explicit protected paths, without trying
    # to interpret arbitrary programs or dynamically constructed paths.
    if (where(cwd, cwd) or fold(ROOT) in fold(program)) and PROTECTED_DIR.search(program):
        raise Deny("can't check an inline program using protected vault paths. Use a direct read or Memex command.")


def check_input(text, literal, readers, cwd, depth):
    """Text a pipeline reads on stdin (a here-document body or here-string) is code only for a shell that reads
    it. Otherwise it is data, interpreter programs included (like script files, which the guard doesn't read), but
    the shell runs an unquoted body's $(…) and `…`."""
    if depth >= 3:
        return
    if readers & STDIN_SHELLS:
        check_shell(text, cwd, depth + 1)
        return
    if not literal:
        for command in shell_parts(text, body=True)[2]:
            check_shell(command, cwd, depth + 1)


def check_shell(cmd, cwd, depth=0):
    # shortcut: $(…) and `…` inside double quotes ("$(rm x)") run unchecked; check them per segment if agents write that way
    text, bodies, _ = shell_parts(cmd)
    seg, segs = [], []
    for t in tokens(text, cwd):
        if t and t in SEPARATORS:
            segs.append((seg, t))
            seg = []
        else:
            seg.append(t)
    segs.append((seg, ""))
    feeds = []  # per segment: (command name, what it reads on stdin, cwd)
    for seg, _ in segs:
        words, dynamic, stdin = command_words(seg, cwd)
        feeds.append((os.path.basename(words[0]) if words else "", stdin, cwd))
        if not words:
            continue
        verb, args = os.path.basename(words[0]), words[1:]
        check_owner_only(verb, args)
        if verb == "cd":
            target = os.path.expanduser(args[0]) if args else os.path.expanduser("~")
            cwd = target if os.path.isabs(target) else os.path.join(cwd, target)
            continue
        if verb in SHELLS and depth < 3:
            for i, a in enumerate(args):
                if a.startswith("-") and "c" in a and i + 1 < len(args):
                    check_shell(args[i + 1], cwd, depth + 1)
                    break
            continue
        if verb in INLINE and INLINE[verb] in args:
            check_program(" ".join(args), cwd)
        inplace = verb in ("sed", "gsed", "perl") and any(
            a.startswith("-i") or a == "--in-place" or (verb == "perl" and re.match(r"^-[a-z]*i", a)) for a in args)
        if dynamic and (inplace or verb in DELETE_VERBS | WRITE_VERBS | COPY_VERBS | {"mv"}):
            if where(cwd, cwd) or fold(ROOT) in fold(cmd):
                raise Deny("xargs hides the vault paths this command changes. Name them directly.")
        paths = [a for a in args if not a.startswith("-")]
        if verb in DELETE_VERBS | {"mv"}:
            for a in paths:
                outside_target(a, cwd)
        elif verb == "obsidian" and OUTSIDE_SESSION and args and OBSIDIAN_WRITES.search(args[0]):
            check_outside(f"obsidian {args[0]}")
        if verb in DELETE_VERBS:
            for a in paths:
                w = protected(a, cwd, CONTENT, whole=True, owned=True)
                if w:
                    check_delete(*w)
        elif verb == "mv":
            for a in paths[:-1]:
                w = protected(a, cwd, CONTENT, whole=True, owned=True)
                if w:
                    check_move(*w)
                    raise Deny("move vault files with `obsidian move path=\"…\" to=\"…\"` (it keeps links intact), not mv.")
            if paths:
                check_output(paths[-1], cwd)
        elif verb in WRITE_VERBS | COPY_VERBS or inplace:
            for a in paths[-1:] if verb in COPY_VERBS else paths:
                check_output(a, cwd, "edit in place" if inplace else "overwrite")
        elif verb == "find" and "-delete" in args:
            for a in paths:
                if protected(a, cwd, CONTENT, whole=True, owned=True):
                    raise Deny("find -delete inside the vault isn't allowed; remove files with `memex rm`.")
        elif verb == "git" and args:
            check_git(args, cwd)
        elif verb == "obsidian" and args and args[0] in ("delete", "move", "rename"):
            for a in args[1:]:
                k, _, v = a.partition("=")
                if not v:
                    continue
                if k == "path":
                    w = where(v, ROOT)
                elif k == "file":
                    w = next((x for x in (where(p, ROOT) for p in find_named(v)) if x), None)
                elif k == "to":
                    dst = where(v, ROOT)
                    if (dst or ("", ""))[1] == "notes":
                        raise Deny("agents don't write into notes/ (the owner's own writing).")
                    if dst:
                        check_owned(dst[0])
                    continue
                else:
                    continue
                if not w:
                    continue
                if args[0] == "delete":
                    check_delete(*w)
                elif w[1] in IMMUTABLE:
                    check_move(*w)
                else:
                    check_owned(w[0])
    for k, (_, stdin, at) in enumerate(feeds):
        readers, j = {feeds[k][0]}, k  # a pipeline passes stdin on: cat <<'EOF' | sh
        while segs[j][1] == "|" and j + 1 < len(feeds):
            j += 1
            readers.add(feeds[j][0])
        for op, target in stdin:
            if op == "<<<":
                check_input(target, True, readers, at, depth)
            elif target[:1] == "\0":
                check_input(*bodies[int(target[1:])], readers, at, depth)


def find_named(name):
    target = name.lower().removesuffix(".md")
    for top in sorted(CONTENT):
        for dirpath, dirnames, files in os.walk(os.path.join(ROOT, top)):
            for f in files:
                if f.lower().removesuffix(".md") == target:
                    yield os.path.join(dirpath, f)


def evaluate(d):
    global OUTSIDE_SESSION
    if not ROOT:
        return
    cwd = d.get("cwd") or os.getcwd()
    OUTSIDE_SESSION = where(cwd, cwd) is None
    for kind, target, data in operations(d):
        if kind == "shell":
            check_shell(data or "", cwd)
            continue
        if kind == "move":
            dst = where(data, cwd)
            if dst:
                check_outside(dst[0])
                check_owned(dst[0])
                check_write(*dst, os.path.join(ROOT, dst[0]), None)
        w = where(target, cwd)
        if not w:
            continue
        r, top = w
        path = os.path.join(ROOT, r)
        check_outside(r)
        if kind == "write":
            check_owned(r)
            check_write(r, top, path, data)
        elif kind == "edit":
            check_owned(r)
            check_edit(r, top, path, data)
        elif kind == "delete":
            check_delete(r, top)
        elif kind == "move":
            check_move(r, top)


def main():
    try:
        d = json.load(sys.stdin)
    except Exception:
        if ROOT and where(os.getcwd(), os.getcwd()):
            print("Memex guard: malformed tool input in the vault.", file=sys.stderr)
            sys.exit(2)
        sys.exit(0)
    try:
        evaluate(d)
    except Deny as e:
        print(f"Memex guard: {e}", file=sys.stderr)
        sys.exit(2)
    except Exception as e:  # a guard bug must not block unrelated work outside the vault
        if ROOT and (where(os.getcwd(), os.getcwd()) or fold(ROOT) in fold(json.dumps(d, ensure_ascii=False))):
            print(f"Memex guard: couldn't check this call ({type(e).__name__}: {e}); blocked to be safe.", file=sys.stderr)
            sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
