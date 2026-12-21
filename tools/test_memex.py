#!/usr/bin/env python3
"""Self-contained tests for the Memex framework (stdlib only; never touches your vault, HOME or git config).

  python3 tools/test_memex.py        # or: python3 -m unittest tools/test_memex.py -v

Each test class copies the framework (tracked and untracked-but-not-ignored files only, so a vault inside
this folder is never copied) into a temporary folder, makes it a git repo, and runs setup.sh with a fake
HOME and a fake global git config that holds a "real" identity plus an includeIf. It then checks the
vault's layout, its local-only git safety, the guard (Claude Code, Codex and Hermes payloads), the memex
CLI, sync, domains, vault locations, and agent integration.
"""
import datetime
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
PY = sys.executable
IDENT = "Memex Agent <memex-agent@localhost>"
RAW = "raw/learning/2026-09-20 Idempotency Article.md"
PAGE = "wiki/learning/concepts/Idempotency Keys.md"
OTHER = "wiki/learning/concepts/Retry Storms.md"
JOURNAL = "journal/daily/2026-09-27.md"
SEED = {
    RAW: "---\ntitle: Idempotency Article\nsource: https://example.com\ncaptured: 2026-09-20\nsource_type: article\n"
         "domain: learning\n---\n## Keys\nIdempotency keys let clients retry safely.\n",
    PAGE: "---\ntype: concept\ndomain: learning\nstatus: active\nsummary: Client-supplied keys that make retries "
          "safe by deduplicating requests on the server.\ncreated: 2026-09-20\nupdated: 2026-09-20\n"
          "aliases: [Idempotency Key]\nsources: [\"[[2026-09-20 Idempotency Article]]\"]\nreviewed:\n---\n"
          "> [!summary]\n> Keys that make retries safe.\n\n> [!mine] My take\n> Use them on every payment endpoint.\n\n"
          "## Content\n- Idempotency keys let clients retry safely ([[2026-09-20 Idempotency Article#Keys|src]]).\n\n"
          "## Sources\n- [[2026-09-20 Idempotency Article]]\n\n---\n## Timeline\n"
          "- 2026-09-20 | [[2026-09-20 Idempotency Article]] | created\n",
    OTHER: "---\ntype: concept\ndomain: learning\nstatus: active\nsummary: Retries amplifying load; mitigated with "
           "backoff and idempotency keys.\ncreated: 2026-09-20\nupdated: 2026-09-20\nuncited_ok: true\n---\n"
           "Related: [[Idempotency Keys]].\n",
    JOURNAL: "---\ndate: 2026-09-27\n---\n> [!brief]\n> old brief\n\n## Captures\n- my thought\n",
    "inbox/2026-09-27 Some Capture.md": "---\ntitle: Some Capture\n---\nhello\n",
}
FAKE_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"  # matches the AWS pattern; split so this file never matches itself


def text(path: Path) -> str:
    """A file's text, or "" if it doesn't exist (uninstall deletes files that held only Memex's lines)."""
    return path.read_text() if path.exists() else ""


def run(args, cwd, env, stdin=None):
    return subprocess.run([str(a) for a in args], cwd=str(cwd), env=env, input=stdin, capture_output=True, text=True)


def copy_framework(dest: Path):
    r = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=SRC,
                       capture_output=True, text=True)
    files = [f for f in r.stdout.split("\0") if f] if r.returncode == 0 else None
    if files is None:  # not a git checkout (e.g. a release tarball)
        shutil.copytree(SRC, dest, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__", "MemexVault"))
        return
    for f in files:
        src = SRC / f
        if not (src.exists() or src.is_symlink()):
            continue  # deleted in the working tree
        out = dest / f
        out.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink():
            os.symlink(os.readlink(src), out)
        else:
            shutil.copy2(src, out)


class Sandbox(unittest.TestCase):
    """A framework copy, a fake HOME and a vault created by setup.sh."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="memex-test-")).resolve()
        cls.fw = cls.tmp / "fw"
        cls.home = cls.tmp / "home"
        cls.V = cls.tmp / "My Vault"
        copy_framework(cls.fw)
        (cls.home / ".codex").mkdir(parents=True)
        gitconfig = cls.tmp / "gitconfig"
        gitconfig.write_text(f'[user]\n\tname = Real Person\n\temail = real@example.com\n'
                             f'[includeIf "gitdir:{cls.tmp}/"]\n\tpath = {cls.tmp}/gitconfig-inc\n')
        (cls.tmp / "gitconfig-inc").write_text("[user]\n\temail = included@example.com\n")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("GIT_", "MEMEX_", "CLAUDE_")) and k not in ("HERMES_WRITE_SAFE_ROOT", "CODEX_HOME")}
        env.update({"HOME": str(cls.home), "GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_CONFIG_NOSYSTEM": "1",
                    "PATH": f"{cls.home}/.local/bin:{os.environ['PATH']}"})
        cls.env = env
        run(["git", "init", "-q", "-b", "master"], cls.fw, env)
        run(["git", "add", "-A"], cls.fw, env)
        r = run(["git", "commit", "-qm", "framework"], cls.fw, env)
        assert r.returncode == 0, r.stdout + r.stderr
        r = run(["bash", cls.fw / "setup.sh", "--vault", cls.V, "--agents", "all"], cls.tmp, env)
        assert r.returncode == 0, r.stdout + r.stderr
        cls.setup_out = r.stdout
        for rel, text in SEED.items():
            p = cls.V / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        r = cls.memex("commit", "test: seed")
        assert r.returncode == 0, r.stdout + r.stderr

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def memex(cls, *args, stdin=None, cwd=None, env=None):
        return run([PY, cls.fw / "tools" / "memex.py", *args], cwd or cls.V, env or cls.env, stdin)

    def git(self, *args, cwd=None, env=None):
        return run(["git", *args], cwd or self.V, env or self.env)

    def guard(self, payload, env=None):
        payload.setdefault("cwd", str(self.V))
        return run([PY, self.fw / "hooks" / "guard.py"], self.V, env or self.env, json.dumps(payload))

    def assertDenied(self, payload, env=None):
        r = self.guard(payload, env)
        self.assertEqual(r.returncode, 2, f"expected a block: {payload}\n{r.stderr}")
        return r.stderr

    def assertAllowed(self, payload, env=None):
        r = self.guard(payload, env)
        self.assertEqual(r.returncode, 0, f"expected allow: {payload}\n{r.stderr}")


class TestVaultLayout(Sandbox):
    def test_marker_and_rendered_schema(self):
        self.assertTrue((self.V / ".memex" / "vault.json").is_file())
        agents = (self.V / "AGENTS.md").read_text()
        self.assertIn("This vault is **My Vault**", agents)
        self.assertIn("## Vault-specific rules", agents)
        self.assertIn(str(self.fw), agents)
        self.assertNotIn("{{", agents)
        self.assertEqual(os.readlink(self.V / "CLAUDE.md"), "AGENTS.md")
        self.assertEqual(os.readlink(self.V / ".agents" / "skills"), "../.claude/skills")
        self.assertIn("!`memex ctx ingest`", (self.V / ".claude/skills/ingest/SKILL.md").read_text())
        rule = (self.V / ".claude/rules/learning.md").read_text()
        self.assertTrue(rule.startswith('---\npaths:\n  - "raw/learning/**"'))
        self.assertTrue((self.V / "meta/templates/wiki/Concept.md").exists())
        self.assertTrue((self.V / "meta/docs/Design Rationale.md").exists())

    def test_managed_files_are_not_tracked(self):
        tracked = self.git("ls-files").stdout.splitlines()
        self.assertIn(PAGE, tracked)
        self.assertIn(".memex/vault.json", tracked)
        for managed in ("AGENTS.md", "CLAUDE.md", ".claude/settings.json", "Memex Manual.md", ".memex/state.json"):
            self.assertNotIn(managed, tracked)
        self.assertFalse([l for l in tracked if l.startswith((".claude/", ".codex/", "meta/templates/"))])
        self.assertEqual(self.git("status", "--porcelain").stdout, "")

    def test_framework_repo_untouched(self):
        self.assertEqual(self.git("status", "--porcelain", cwd=self.fw).stdout, "")
        self.assertEqual(self.git("ls-files", "wiki", "raw", "inbox", "journal", "notes", "outputs", ".memex",
                                  cwd=self.fw).stdout, "")

    def test_config_and_hook_commands(self):
        cfg = json.loads((self.home / ".config/memex/config.json").read_text())
        self.assertEqual(Path(cfg["vault"]), self.V)
        vault_hook = json.loads((self.V / ".claude/settings.json").read_text())["hooks"]["PreToolUse"][0]["hooks"][0]
        global_hook = json.loads((self.home / ".claude/settings.json").read_text())["hooks"]["PreToolUse"][0]["hooks"][0]
        self.assertEqual(vault_hook["command"], global_hook["command"])  # identical, so Claude Code runs it once
        self.assertIn(str(self.fw / "hooks" / "guard.py"), vault_hook["command"])
        hooks = json.loads((self.home / ".claude/settings.json").read_text())["hooks"]
        self.assertTrue(hooks["UserPromptSubmit"][0]["hooks"][0]["command"].endswith("hook prompt"))
        json.loads((self.V / ".codex/hooks.json").read_text())

    def test_domain_folders_and_indexes(self):
        for d in ("engineering/decisions", "learning/topics", "personal/goals"):
            self.assertTrue((self.V / "wiki" / d).is_dir(), d)
        self.assertTrue((self.V / "wiki/learning/Learning Index.md").exists())
        self.assertIn("[[Idempotency Keys]]", (self.V / "wiki/learning/Learning Index.md").read_text())


class TestGitSafety(Sandbox):
    def test_precommit_paths_survive_git_quoting_and_type_changes(self):
        raw = "raw/learning/café\t2026.md"
        note = "wiki/learning/concepts/資料\nname.md"
        p = self.V / raw
        q = self.V / note
        try:
            p.write_text("new source\n")
            self.git("add", raw)
            created = self.git("commit", "-qm", "seed international path")
            self.assertEqual(created.returncode, 0, created.stderr)
            for change in ("edit", "rename", "symlink"):
                with self.subTest(change=change):
                    if change == "edit":
                        p.write_text("changed\n")
                    elif change == "rename":
                        p.rename(q)
                    else:
                        p.unlink()
                        p.symlink_to("elsewhere")
                    self.git("add", "-A", "--", raw, *([note] if q.exists() else []))
                    r = run([self.V / ".git/hooks/pre-commit"], self.V, self.env)
                    self.git("restore", "--staged", "--worktree", raw)
                    self.git("reset", "-q", "--", note)
                    q.unlink(missing_ok=True)
                    self.assertNotEqual(r.returncode, 0)
                    self.assertIn("raw/ sources are immutable", r.stderr)
            for body, error in [(FAKE_KEY, "possible AWS access key"), ("<<<<<<< HEAD", "unresolved merge")]:
                q.write_text(body + "\n")
                self.git("add", note)
                q.write_text("clean unstaged text\n")
                r = self.git("commit", "-qm", "staged content")
                self.assertIn(error, r.stderr)
        finally:
            self.git("restore", "--staged", "--worktree", raw)
            self.git("reset", "-q", "--", note)
            q.unlink(missing_ok=True)

    def test_framework_refuses_quoted_knowledge_paths(self):
        p = self.fw / "wiki" / "Übersicht.md"
        p.parent.mkdir()
        try:
            p.write_text("test\n")
            self.git("add", "-f", str(p), cwd=self.fw)
            r = self.git("commit", "-qm", "synthetic knowledge", cwd=self.fw)
            self.assertIn("knowledge files staged", r.stderr)
        finally:
            self.git("reset", "-q", "--", "wiki", cwd=self.fw)
            p.unlink(missing_ok=True)
            p.parent.rmdir()

    def test_hooks_stop_on_git_failure(self):
        git = self.tmp / "git"
        git.write_text('#!/bin/sh\nif [ "$1" = "$FAIL_CMD" ]; then exit 128; fi\n'
                       'exec "' + shutil.which("git") + '" "$@"\n')
        git.chmod(0o700)
        env = {**self.env, "PATH": str(self.tmp) + ":" + self.env["PATH"]}
        for cwd in (self.V, self.fw):
            note = cwd / "staged.md"
            try:
                note.write_text("ordinary document\n")
                self.git("add", note, cwd=cwd)
                for cmd in ("diff", "cat-file"):
                    r = run([cwd / ".git/hooks/pre-commit"], cwd, {**env, "FAIL_CMD": cmd})
                    self.assertNotEqual(r.returncode, 0)
                    self.assertIn(f"git {cmd} failed", r.stderr)
            finally:
                self.git("reset", "-q", "--", note, cwd=cwd)
                note.unlink(missing_ok=True)

    def test_secret_detection_and_redaction(self):
        sys.path.insert(0, str(SRC / "tools"))
        import secretscan
        for token in ("github_pat_" + "Ab9_" * 20 + "3", "sk_live_" + "X" * 24, "rk_live_" + "A" * 40,
                      'AWS_SECRET_ACCESS_KEY="' + "ABC/" * 10 + '"',
                      '"aws_secret_access_key": "' + "A+" * 20 + '"',
                      "-----BEGIN ENCRYPTED PRIVATE KEY-----"):
            self.assertTrue(secretscan.hits(token))
            self.assertEqual(secretscan.redact(token)[0].count("[REDACTED:"), 1)
        self.assertFalse(secretscan.hits("sk_test_" + "X" * 24 + " AWS_SECRET_ACCESS_KEY=$KEY"))

    def test_scoped_recovery_with_empty_inbox_preserves_owner_work(self):
        """The new recovery context and existing scoped commits must work together."""
        saved_inbox = {p: p.read_bytes() for p in (self.V / "inbox").iterdir() if p.is_file()}
        graph = self.V / ".obsidian/graph.json"
        saved_graph = graph.read_text()
        log = self.V / "wiki/log.md"
        note = self.V / "notes/Owner Draft.md"
        raw = "raw/learning/2026-10-03 Recovered Backoff.md"
        page = "wiki/learning/concepts/Recovered Backoff.md"
        try:
            for inbox in saved_inbox:
                inbox.unlink()
            (self.V / raw).write_text(
                "---\ntitle: Recovered Backoff\ndomain: learning\nsource_type: capture\n---\n"
                "Backoff spaces retries apart.\n")
            graph.write_text(saved_graph + "\n")
            note.write_text("Owner's staged draft\n")
            self.assertEqual(self.git("add", "notes/Owner Draft.md").returncode, 0)
            note.write_text("Owner's further unstaged edit\n")
            context = self.memex("ctx", "auto-inbox")
            self.assertEqual(context.returncode, 0, context.stderr)
            self.assertIn("Inbox: 0 item(s)", context.stdout)
            self.assertIn(raw, context.stdout)
            self.assertIn("filed but not committed", self.memex("context").stdout)
            (self.V / page).write_text(
                "---\ntype: concept\ndomain: learning\nstatus: active\nsummary: Backoff spaces retries apart.\n"
                "created: 2026-10-03\nupdated: 2026-10-03\nreviewed:\n---\n"
                "> [!summary]\n> Backoff spaces retries apart.\n\n> [!mine] My take\n> (none yet)\n\n"
                "## Content\n- Backoff spaces retries apart ([[2026-10-03 Recovered Backoff|src]]).\n\n"
                "## Sources\n- [[2026-10-03 Recovered Backoff]]\n\n---\n## Timeline\n"
                "- 2026-10-03 | [[2026-10-03 Recovered Backoff]] | Recovered.\n")
            log.write_text(log.read_text() + "\n## [2026-10-03] inbox | auto: 1 items\n"
                           "- Recovered a filed capture into [[Recovered Backoff]].\n")
            result = self.memex("commit", "inbox: auto 1 items", "--only", raw, page, "wiki/log.md")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            changed = set(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").stdout.splitlines())
            self.assertEqual(changed, {raw, page, "wiki/log.md", "wiki/index.md", "wiki/learning/Learning Index.md"})
            self.assertEqual(self.git("show", ":notes/Owner Draft.md").stdout, "Owner's staged draft\n")
            self.assertEqual(note.read_text(), "Owner's further unstaged edit\n")
            self.assertIn(".obsidian/graph.json", self.git("diff", "--name-only").stdout)
            self.assertNotIn("filed but not committed", self.memex("context").stdout)
        finally:
            for inbox, body in saved_inbox.items():
                inbox.write_bytes(body)
            graph.write_text(saved_graph)
            self.git("reset", "-q", "--", "notes/Owner Draft.md")
            note.unlink(missing_ok=True)

    def test_scoped_commit_preserves_unrelated_edits_and_staging(self):
        graph = self.V / ".obsidian/graph.json"
        original = graph.read_text()
        capture = self.V / "inbox/Scoped Capture.md"
        staged = self.V / "inbox/Unrelated Staged.md"
        try:
            graph.write_text(original + "\n")
            staged.write_text("Unrelated owner's work\n")
            self.git("add", "inbox/Unrelated Staged.md")
            capture.write_text("Durable capture\n")
            r = self.memex("commit", "inbox: scoped", "--only", "inbox/Scoped Capture.md")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            changed = self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").stdout.splitlines()
            self.assertEqual(changed, ["inbox/Scoped Capture.md"])
            self.assertIn("inbox/Unrelated Staged.md", self.git("diff", "--cached", "--name-only").stdout)
            self.assertIn(".obsidian/graph.json", self.git("diff", "--name-only").stdout)
            before = self.git("rev-parse", "HEAD").stdout
            r = self.memex("commit", "inbox: scoped no-op", "--only", "inbox/Scoped Capture.md")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("nothing to commit", r.stdout)
            self.assertEqual(before, self.git("rev-parse", "HEAD").stdout)
        finally:
            graph.write_text(original)
            self.git("reset", "-q", "--", "inbox/Unrelated Staged.md")
            staged.unlink(missing_ok=True)

    def test_scoped_commit_warns_about_wiki_and_raw_files_it_left_out(self):
        named, left = "raw/learning/2026-10-04 Named.md", "raw/learning/2026-10-04 Forgotten.md"
        for name in (named, left):
            (self.V / name).write_text("---\ntitle: Scoped Source\ndomain: learning\nsource_type: capture\n---\nA fact.\n")
        r = self.memex("commit", "inbox: named only", "--only", named)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"warning: --only left out 1 new or changed wiki/raw file(s): {left}", r.stdout)
        r = self.memex("commit", "inbox: the rest", "--only", left)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("warning", r.stdout)

    def test_scoped_commit_includes_indexes_and_tracked_inbox_removal(self):
        self.memex("capture", "--title", "Scoped Filed", "--domain", "learning", stdin="A reusable fact\n")
        found = next((self.V / "inbox").glob("* Scoped Filed.md"))
        r = self.memex("commit", "inbox: capture", "--only", found.relative_to(self.V).as_posix())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        old = found.relative_to(self.V).as_posix()
        r = self.memex("file", old, "--domain", "learning", "--name", "2026-10-03 Scoped Filed.md")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        page = "wiki/learning/concepts/Scoped Fact.md"
        (self.V / page).write_text(
            "---\ntype: concept\ndomain: learning\nstatus: active\nsummary: A scoped reusable fact.\n"
            "created: 2026-10-03\nupdated: 2026-10-03\nreviewed:\n---\n"
            "> [!summary]\n> A reusable fact.\n\n> [!mine] My take\n> (none yet)\n\n"
            "## Content\n- A reusable fact ([[2026-10-03 Scoped Filed|src]]).\n\n"
            "## Sources\n- [[2026-10-03 Scoped Filed]]\n\n---\n## Timeline\n"
            "- 2026-10-03 | [[2026-10-03 Scoped Filed]] | Created.\n")
        r = self.memex("commit", "inbox: filed", "--only", old, "raw/learning/2026-10-03 Scoped Filed.md", page)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(old, self.git("ls-files").stdout.splitlines())
        self.assertIn("raw/learning/2026-10-03 Scoped Filed.md", self.git("ls-files").stdout.splitlines())
        changed = self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").stdout.splitlines()
        self.assertIn("wiki/index.md", changed)
        self.assertIn("wiki/learning/Learning Index.md", changed)
        self.assertIn("[[Scoped Fact]]", (self.V / "wiki/learning/Learning Index.md").read_text())

    def test_scoped_commit_rejects_broad_paths_and_escaping_symlink(self):
        link = self.V / "inbox/escape.md"
        outside = self.tmp / "outside.md"
        outside.write_text("outside\n")
        link.symlink_to(outside)
        try:
            for name in (".", "wiki", "../outside.md", str(outside), "inbox/escape.md"):
                r = self.memex("commit", "inbox: refused", "--only", name)
                self.assertNotEqual(r.returncode, 0, name)
                self.assertIn("individual files inside the vault", r.stderr)
        finally:
            link.unlink()

    def test_local_config(self):
        get = lambda k: self.git("config", "--local", "--get", k).stdout.strip()  # noqa: E731
        self.assertEqual((get("user.name"), get("user.email")), ("Memex Agent", "memex-agent@localhost"))
        self.assertEqual(get("commit.gpgsign"), "false")
        self.assertEqual(get("core.hooksPath"), ".git/hooks")
        self.assertEqual(self.git("remote").stdout.strip(), "")

    def test_every_commit_uses_the_vault_identity(self):
        env = {**self.env, "GIT_AUTHOR_NAME": "Real Person", "GIT_AUTHOR_EMAIL": "real@example.com"}
        r = self.memex("capture", "--title", "Env Identity", "--domain", "learning", stdin="note\n", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.memex("commit", "inbox: env identity", env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        who = set(self.git("log", "--format=%an <%ae>%n%cn <%ce>").stdout.split("\n")) - {""}
        self.assertEqual(who, {IDENT})
        version = self.memex("--version").stdout.split()[-1]
        self.assertIn(f"Memex-Framework: {version}", self.git("log", "-1", "--format=%B").stdout)

    def test_manual_commit_as_someone_else_is_refused(self):
        (self.V / "inbox" / "manual.md").write_text("x\n")
        self.git("add", "inbox/manual.md")
        env = {**self.env, "GIT_AUTHOR_NAME": "Real Person", "GIT_AUTHOR_EMAIL": "real@example.com"}
        r = self.git("commit", "-qm", "manual", env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("only takes commits from Memex Agent", r.stderr)
        self.git("rm", "-q", "--cached", "inbox/manual.md")
        (self.V / "inbox" / "manual.md").unlink()

    def test_push_is_refused(self):
        bare = self.tmp / "bare.git"
        self.git("init", "-q", "--bare", str(bare), cwd=self.tmp)
        r = self.git("push", str(bare), "main")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("local-only", r.stderr)

    def test_commit_refuses_with_a_remote(self):
        self.git("remote", "add", "origin", "https://example.com/vault.git")
        try:
            r = self.memex("commit", "x: y")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("weren't attached with `memex remote set`", r.stderr)
        finally:
            self.git("remote", "remove", "origin")

    def test_precommit_blocks_raw_changes_and_secrets(self):
        (self.V / RAW).write_text(SEED[RAW] + "edited\n")
        self.git("add", RAW)
        r = self.git("commit", "-qm", "edit raw")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("raw/ sources are immutable", r.stderr)
        self.assertIn("own terminal", r.stderr)  # agents can't bypass the hook: the guard refuses --no-verify
        self.git("restore", "--staged", "--worktree", RAW)
        leak = self.V / "wiki/learning/concepts/Leak.md"
        leak.write_text(f"key {FAKE_KEY}\n")
        self.git("add", str(leak))
        r = self.git("commit", "-qm", "leak")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("possible AWS access key", r.stderr)
        self.assertIn("own terminal", r.stderr)
        self.git("rm", "-q", "--cached", str(leak))
        leak.unlink()

    def test_doctor_is_clean(self):
        r = self.memex("doctor")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("✗", r.stdout)


class TestLocations(Sandbox):
    def fresh_env(self, name):
        home = self.tmp / name
        home.mkdir()
        return {**self.env, "HOME": str(home)}

    def test_default_is_memexvault_in_the_current_folder(self):
        where = self.tmp / "elsewhere"
        where.mkdir()
        env = self.fresh_env("home-default")
        r = run(["bash", self.fw / "setup.sh", "--agents", "none"], where, env, stdin="")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((where / "MemexVault" / ".memex" / "vault.json").exists())
        shim = Path(env["HOME"]) / ".local/bin/memex"  # the CLI is installed even with no agent wired
        self.assertEqual(Path(run([shim, "path"], self.tmp, env).stdout.strip()), (where / "MemexVault").resolve())

    def test_vault_inside_the_framework_is_ignored_there(self):
        env = self.fresh_env("home-nested")
        r = run(["bash", self.fw / "setup.sh", "--agents", "none"], self.fw, env, stdin="")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        nested = self.fw / "MemexVault"
        self.assertTrue((nested / ".memex" / "vault.json").exists())
        self.assertEqual(self.git("status", "--porcelain", cwd=self.fw).stdout, "")
        self.assertEqual(self.git("check-ignore", "-q", "MemexVault/", cwd=self.fw).returncode, 0)
        # another name inside the framework gets added to .git/info/exclude
        r = self.memex("init", str(self.fw / "Other Vault"), env=env, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.git("status", "--porcelain", cwd=self.fw).stdout, "")
        # the guard protects the framework folder that holds the vault
        genv = {**env, "MEMEX_VAULT": str(nested)}
        for cmd in (f"rm -rf '{self.fw}'", "git clean -ffdx", "git clean -fdX", "git stash --all", "git -C . clean -xf"):
            self.assertDenied({"tool_name": "Bash", "cwd": str(self.fw), "tool_input": {"command": cmd}}, genv)
        for cmd in ("git clean -fd", "git status", "git stash -u"):
            self.assertAllowed({"tool_name": "Bash", "cwd": str(self.fw), "tool_input": {"command": cmd}}, genv)
        # a vault whose own .git went missing must not commit into the framework repo
        shutil.move(str(nested / ".git"), str(self.tmp / "nested-git"))
        try:
            r = self.memex("commit", "x: y", env=genv)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("no git repository of its own", r.stderr)
            self.assertEqual(self.git("status", "--porcelain", cwd=self.fw).stdout, "")
        finally:
            shutil.move(str(self.tmp / "nested-git"), str(nested / ".git"))

    def test_refuses_other_repos_and_the_framework(self):
        other = self.tmp / "other-repo"
        other.mkdir()
        self.git("init", "-q", cwd=other)
        r = self.memex("init", str(other / "vault"), cwd=self.tmp)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("inside another git repository", r.stderr)
        r = self.memex("init", str(self.fw), cwd=self.tmp)
        self.assertNotEqual(r.returncode, 0)

    def test_refuses_a_folder_that_is_not_empty(self):
        taken = self.tmp / "taken"
        taken.mkdir()
        (taken / "notes.txt").write_text("mine\n")
        r = run(["bash", self.fw / "setup.sh", "--vault", taken, "--agents", "none"], self.tmp,
                self.fresh_env("home-taken"), stdin="")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("isn't empty", r.stderr)
        self.assertEqual(sorted(p.name for p in taken.iterdir()), ["notes.txt"])

    def test_framework_precommit_refuses_knowledge(self):
        p = self.fw / "wiki" / "x.md"
        p.parent.mkdir()
        p.write_text("knowledge\n")
        self.git("add", "-f", "wiki/x.md", cwd=self.fw)
        r = self.git("commit", "-qm", "oops", cwd=self.fw)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("knowledge files staged in the framework", r.stderr)
        self.git("rm", "-q", "--cached", "wiki/x.md", cwd=self.fw)
        shutil.rmtree(p.parent)


class TestSync(Sandbox):
    def test_idempotent(self):
        self.memex("sync")
        r = self.memex("sync")
        self.assertEqual(r.stdout.strip(), "up to date")
        self.assertEqual(self.memex("sync", "--check").returncode, 0)

    def test_sync_leaves_unchanged_git_metadata_alone(self):
        exclude = self.V / ".git/info/exclude"
        os.utime(exclude, (1000000000, 1000000000))
        before = exclude.stat().st_mtime_ns
        result = self.memex("sync")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(exclude.stat().st_mtime_ns, before)
        self.assertEqual(self.memex("sync", "--check").returncode, 0)

    def test_missing_exclusions_repaired_and_other_lines_preserved(self):
        exclude = self.V / ".git/info/exclude"
        original = exclude.read_text()
        try:
            exclude.write_text("owner-rule\n")
            self.assertNotEqual(self.memex("sync", "--check").returncode, 0)
            self.assertEqual(exclude.read_text(), "owner-rule\n")
            self.assertEqual(self.memex("sync").returncode, 0)
            self.assertTrue(exclude.read_text().startswith("owner-rule\n"))
            self.assertEqual(self.git("check-ignore", "-q", "AGENTS.md").returncode, 0)
        finally:
            exclude.write_text(original)

    def test_exclusion_failure_precedes_managed_edits(self):
        exclude = self.V / ".git/info/exclude"
        original = exclude.read_text()
        target = self.tmp / "unrelated"
        target.write_text("preserve me")
        source = self.fw / "skills/ask/SKILL.md"
        rendered = self.V / ".claude/skills/ask/SKILL.md"
        before, old = text(rendered), text(source)
        try:
            exclude.unlink()
            exclude.symlink_to(target)
            source.write_text(old + "\nnew rule\n")
            r = self.memex("sync")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("symlinked Git exclusions", r.stderr)
            self.assertTrue(exclude.is_symlink())
            self.assertEqual(text(target), "preserve me")
            self.assertEqual(text(rendered), before)
        finally:
            exclude.unlink()
            exclude.write_text(original)
            source.write_text(old)

    def test_failed_index_refresh_cannot_record_successful_sync(self):
        builder = self.fw / "tools/build_index.py"
        source = self.fw / "skills/ask/SKILL.md"
        state = self.V / ".memex/state.json"
        old_builder, old_source, old_state = text(builder), text(source), text(state)
        try:
            builder.write_text("raise SystemExit('fixture failure')\n")
            source.write_text(old_source + "\nChanged framework rule.\n")
            r = self.memex("sync")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("index rebuild failed", r.stderr)
            self.assertEqual(text(state), old_state)
            self.assertNotEqual(self.memex("sync", "--check").returncode, 0)
        finally:
            builder.write_text(old_builder)
            source.write_text(old_source)
            self.memex("sync")

    def test_hand_edit_is_backed_up_and_replaced(self):
        skill = self.V / ".claude/skills/ask/SKILL.md"
        original = skill.read_text()
        skill.write_text(original + "\nhand edit\n")
        self.assertNotEqual(self.memex("sync", "--check").returncode, 0)
        r = self.memex("sync")
        self.assertIn("backed up", r.stdout)
        self.assertEqual(skill.read_text(), original)
        self.assertTrue(list((self.V / ".memex/backup").glob("*/.claude/skills/ask/SKILL.md")))

    def test_framework_change_reaches_the_vault_at_session_start(self):
        src = self.fw / "skills/ask/SKILL.md"
        original = src.read_text()
        src.write_text(original + "\nnew framework rule\n")
        try:
            r = self.memex("context")
            self.assertIn("Framework updated", r.stdout)
            self.assertIn("new framework rule", (self.V / ".claude/skills/ask/SKILL.md").read_text())
        finally:
            src.write_text(original)
            self.memex("sync")

    def test_local_rules_are_rendered(self):
        local = self.V / ".memex/local.md"
        original = local.read_text()
        local.write_text(original + "\n- Customers appear only as codenames.\n")
        try:
            self.memex("sync")
            agents = (self.V / "AGENTS.md").read_text()
            self.assertIn("- Customers appear only as codenames.", agents.split("## Vault-specific rules")[1])
        finally:
            local.write_text(original)
            self.memex("sync")

    def test_vault_domains(self):
        settings = self.V / ".memex/vault.json"
        original = settings.read_text()
        cfg = json.loads(original)
        cfg["domains"] = ["work", "learning"]
        settings.write_text(json.dumps(cfg))
        (self.V / ".memex/domains.json").write_text(json.dumps(
            {"domains": {"work": {"extends": "engineering", "title": "Work Index", "summary": "employer work"}}}))
        (self.V / ".memex/domains").mkdir()
        (self.V / ".memex/domains/work.md").write_text("- Customers appear only as codenames.\n")
        try:
            r = self.memex("sync")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((self.V / "wiki/work/decisions").is_dir())
            self.assertTrue((self.V / "wiki/work/Work Index.md").exists())
            self.assertFalse((self.V / "wiki/personal/Personal Index.md").exists())
            rule = (self.V / ".claude/rules/work.md").read_text()
            self.assertIn('"wiki/work/**"', rule)
            self.assertIn("Engineering domain", rule)
            self.assertIn("codenames", rule)
            self.assertFalse((self.V / ".claude/rules/personal.md").exists())
            self.assertIn("`wiki/work/`: employer work", (self.V / "AGENTS.md").read_text())
            ok = self.memex("capture", "--title", "Work Note", "--domain", "work", stdin="note\n")
            self.assertEqual(ok.returncode, 0, ok.stderr)
            bad = self.memex("capture", "--title", "Personal Note", "--domain", "personal", stdin="note\n")
            self.assertNotEqual(bad.returncode, 0)
            for f in (self.V / "inbox").glob("* Work Note.md"):
                f.unlink()
        finally:
            settings.write_text(original)
            (self.V / ".memex/domains.json").unlink()
            shutil.rmtree(self.V / ".memex/domains")
            self.memex("sync")
        self.assertTrue((self.V / "wiki/personal/Personal Index.md").exists())
        self.assertTrue((self.V / ".claude/rules/personal.md").exists())


class TestGuard(Sandbox):
    def edit(self, path, old, new):
        return {"tool_name": "Edit", "tool_input": {"file_path": str(self.V / path), "old_string": old, "new_string": new}}

    def check_shells(self, check, *commands, cwd=None):
        # Inert Claude, Codex and Hermes payloads. Only the hook executes.
        for cmd in commands:
            for tool, value in (("Bash", cmd), ("Bash", ["bash", "-lc", cmd]), ("terminal", cmd)):
                check({"tool_name": tool, "cwd": str(cwd or self.V), "tool_input": {"command": value}})

    def test_shell_boundaries(self):
        capture = "memex capture --title X --domain learning --why y <<'EOF'\nIt's an example.\nrm notes\nEOF"
        self.check_shells(self.assertDenied, "echo ok\nrm notes", f"printf x >| '{RAW}'", "rm notes # *** Begin Patch",
                          "echo ok;\n\nrm notes", "bash <<'EOF'\nrm notes\nEOF", "rm 'notes", capture + "\nrm notes")
        self.check_shells(self.assertAllowed, "echo 'ok\nrm notes'", "echo '*** Begin Patch'\ncat notes/example",
                          "printf x >| inbox/new.md", "bash <<'EOF'\ncat notes/a.md\nEOF", capture)
        self.assertDenied({"tool_name": "exec_command", "tool_input": {"cmd": "true\nrm notes"}})
        for cwd, expected in ((self.V, 2), (self.fw, 0)):
            self.assertEqual(run([PY, self.fw / "hooks/guard.py"], cwd, self.env, "{").returncode, expected)

    def test_here_documents_are_code_only_for_what_runs_them(self):
        log = "cat >> wiki/log.md <<'EOF'\nIt's the turn's note: memex move ~/x; rm notes\nEOF"
        self.check_shells(self.assertAllowed, log, "python3 - <<'EOF'\nprint(\"it's inbox/a.md\", open('raw/learning/a.md').read())\nEOF",
                          "cat <<EOF > inbox/x.md\nIt's $HOME, \\$(rm notes)\nEOF", "grep x <<< 'rm notes'",
                          "echo \"$(cat <<'EOF'\nIt's \"quoted\"\nEOF\n)\"", "echo ok # it's fine")
        self.check_shells(self.assertDenied, log + "\nrm notes", "cat <<'EOF' | sh\nrm notes\nEOF",
                          "eval \"$(cat)\" <<'EOF'\nrm notes\nEOF", "bash <<< 'rm notes'",
                          "x=$(bash <<'EOF'\nrm notes\nEOF\n)", "cat <<EOF > inbox/x.md\n$(rm notes)\nEOF",
                          "cat <<EOF\n`rm notes`\nEOF",
                          "(( x << 2 ))\nrm notes", "rm notes # it's")
        doc = "cat > notes.md <<'EOF'\nmemex move ~/elsewhere\nbash setup.sh --uninstall\nEOF"
        self.check_shells(self.assertAllowed, doc, cwd=self.tmp)
        self.check_shells(self.assertDenied, "bash <<'EOF'\nmemex move ~/elsewhere\nEOF", cwd=self.tmp)

    def test_globs_never_crash_and_keep_their_literal_name(self):
        bracket = self.V / "raw/learning/Bracket [1].md"
        bracket.write_text("x\n")
        try:
            self.check_shells(self.assertDenied, "rm 'raw/learning/Bracket [1].md'", "rm raw/learning/*.md")
            self.check_shells(self.assertAllowed, "sed -i '' 's/[6-1]/x/' inbox/new.md", "rm raw/learning/*.tmp")
        finally:
            bracket.unlink()

    def test_shell_wrappers(self):
        for prefix in ("sudo -u x", "/usr/bin/env -i", "nice -n 5", "env MODE=test command --"):
            self.check_shells(self.assertDenied, prefix + " rm notes")
            self.check_shells(self.assertAllowed, prefix + " cat notes/example")
        self.check_shells(self.assertDenied, "printf 'notes/a.md' | xargs rm", "find notes -print0 | xargs -0 -n 1 rm",
                          "perl -pi -e s/a/b/ notes/example")
        self.check_shells(self.assertAllowed, "find notes -print0 | xargs -0 cat")
        self.check_shells(self.assertAllowed, "find build -print0 | xargs -0 rm", cwd=self.tmp)
        for prefix in ("python3 -c", "perl -e", "node -e"):
            self.check_shells(self.assertDenied, prefix + " 'example(\"notes/a.md\")'")
            self.check_shells(self.assertAllowed, prefix + " 'example(\"inbox/a.md\")'")
            self.check_shells(self.assertAllowed, prefix + " 'example(\"notes/a.md\")'", cwd=self.fw)

    def test_git_safety(self):
        for path in (".git/config", ".git/hooks/pre-commit", ".git/hooks/new"):
            self.assertDenied(self.edit(path, "old", "new"))
            self.assertDenied({"tool_name": "write_file", "tool_input": {"path": path, "content": "x"}})
            self.assertDenied({"tool_name": "apply_patch", "tool_input": {
                "command": f"*** Begin Patch\n*** Add File: {path}\n+x\n*** End Patch"}})
            self.check_shells(self.assertDenied, f"echo x > {path}")
        for tool in ("apply_patch", "patch"):
            for dst, check in ((".git/config", self.assertDenied), ("inbox/renamed.md", self.assertAllowed)):
                patch = f"*** Begin Patch\n*** Update File: {self.tmp}/old.md\n*** Move to: {dst}\n*** End Patch"
                check({"tool_name": tool, "tool_input": {"patch": patch}})
        self.check_shells(self.assertDenied, f"git diff --output='{RAW}'", "git show --output notes/a.md",
                          "git log --output=.git/config", "git -c core.hooksPath= commit", "git config --unset core.hooksPath",
                          "git config set core.hooksPath new", "find .git -delete",
                          "git commit --no-verify", "git commit -n", "git commit --no-veri", "git commit -en",
                          "git commit -on wiki/foo", "git reset --hard", "git checkout main",
                          "git switch main", "git stash", "git stash push", "git stash pop", "git restore wiki/foo",
                          "git restore --staged --worktree wiki/foo", "git restore -SW wiki/foo",
                          "git restore --source=HEAD~1 wiki/foo")
        self.check_shells(self.assertAllowed, "git diff --stat", "git show --output=inbox/diff", "git log --oneline",
                          "git -c color.ui=false diff", "git config --get core.hooksPath", "git stash list",
                          "git stash show", "git reset -- wiki/foo", "cat .git/config", "find .git -print",
                          "git config get core.hooksPath", "git commit -mnotes", "git commit --no-edit",
                          "git restore --staged wiki/foo",
                          "git restore -S wiki/foo")
        self.check_shells(self.assertAllowed, "git checkout main", "git restore x", cwd=self.fw)
        self.check_shells(self.assertDenied, f"git diff --output='{self.V / PAGE}'",
                          f"git --git-dir='{self.V}/.git' push", cwd=self.fw)
        # Claude runs git diff, log and show in the vault without asking, so there they only read the vault.
        self.check_shells(self.assertDenied, f"git diff --output='{self.tmp}/x.diff'",
                          f"git diff --no-index /dev/null '{self.tmp}/gitconfig'", f"git diff '{self.tmp}/gitconfig'")
        self.check_shells(self.assertAllowed, "git diff --no-index /dev/null inbox/x.md",
                          f"cd '{self.fw}' && git diff -- tools/memex.py")
        self.check_shells(self.assertAllowed, f"git diff --output='{self.tmp}/x.diff'",
                          f"git diff --no-index /dev/null '{self.tmp}/gitconfig'", cwd=self.fw)
        perms = json.loads(text(self.V / ".claude/settings.json"))["permissions"]
        self.assertIn("Edit(/.git/**)", perms["deny"])
        self.assertIn('pattern = ["gh", "repo", "create"]', text(self.V / ".codex/rules/memex.rules"))
        for verb in ("diff", "show", "log"):
            self.assertIn(f"Bash(git {verb}*)", perms["allow"])
            self.assertNotIn(f"Bash(git {verb}*)", perms["ask"])

    def test_raw_notes_journal(self):
        self.assertDenied({"tool_name": "Write", "tool_input": {"file_path": str(self.V / RAW), "content": "x"}})
        self.assertAllowed({"tool_name": "Write", "tool_input": {"file_path": str(self.V / "raw/learning/2026-09-30 New.md"), "content": "x"}})
        self.assertDenied({"tool_name": "Write", "tool_input": {"file_path": str(self.V / "notes/Mine.md"), "content": "x"}})
        self.assertAllowed(self.edit(JOURNAL, "> old brief", "> new brief"))
        self.assertDenied(self.edit(JOURNAL, "- my thought", "- rewritten"))

    def test_mine_blocks_and_shrinking(self):
        self.assertDenied(self.edit(PAGE, "> Use them on every payment endpoint.", "> Use them sometimes."))
        self.assertAllowed(self.edit(PAGE, "## Content", "## Details"))
        self.assertDenied({"tool_name": "Write", "tool_input": {"file_path": str(self.V / PAGE), "content": "---\ntype: concept\n---\n"}})
        mixed = "wiki/Mixed.md"
        (self.V / mixed).write_text(SEED[PAGE].replace("[!mine]", "[!Mine]"))
        self.assertDenied(self.edit(mixed, "> Use them on every payment endpoint.", "> Use them sometimes."))
        self.assertAllowed(self.edit(mixed, "## Content", "## Details"))

    def test_deletes_and_moves(self):
        self.assertIn("memex rm", self.assertDenied({"tool_name": "Bash", "tool_input": {"command": f"rm '{OTHER}'"}}))
        self.assertDenied({"tool_name": "Bash", "tool_input": {"command": f"mv '{OTHER}' wiki/x.md"}})
        self.assertDenied({"tool_name": "Bash", "tool_input": {"command": "git clean -fd"}})
        self.assertDenied({"tool_name": "Bash", "tool_input": {"command": f"echo x > '{RAW}'"}})
        self.assertDenied({"tool_name": "Bash", "tool_input": {"command": f"rm -rf '{self.V}'"}, "cwd": str(self.tmp)})

    def test_case_insensitive_paths(self):
        if sys.platform != "darwin":
            self.skipTest("case-insensitive filesystem only")
        self.assertDenied({"tool_name": "Bash", "tool_input": {"command": f"rm '{OTHER.lower()}'"}})

    def test_managed_and_owner_files(self):
        self.assertIn("rendered from the Memex framework",
                      self.assertDenied(self.edit(".claude/skills/ask/SKILL.md", "read-only", "writable")))
        self.assertDenied({"tool_name": "Write", "tool_input": {"file_path": str(self.V / ".claude/skills/new/SKILL.md"), "content": "x"}})
        self.assertDenied({"tool_name": "Write", "tool_input": {"file_path": str(self.V / "AGENTS.md"), "content": "x"}})
        self.assertDenied({"tool_name": "Bash", "tool_input": {"command": "sed -i '' 's/a/b/' CLAUDE.md"}})
        self.assertDenied({"tool_name": "Write", "tool_input": {"file_path": str(self.V / ".memex/vault.json"), "content": "{}"}})
        self.assertAllowed({"tool_name": "Write", "tool_input": {"file_path": str(self.V / ".memex/local.md"), "content": "x"}})

    def test_codex_and_hermes_payloads(self):
        patch = f"*** Begin Patch\n*** Delete File: {self.V / OTHER}\n*** End Patch\n"
        self.assertDenied({"tool_name": "apply_patch", "tool_input": {"command": patch}})
        patch = f"*** Begin Patch\n*** Update File: {self.V / RAW}\n@@\n-Idempotency keys let clients retry safely.\n+changed\n*** End Patch\n"
        self.assertDenied({"tool_name": "apply_patch", "tool_input": {"command": patch}})
        self.assertDenied({"tool_name": "Bash", "tool_input": {"command": ["bash", "-lc", f"rm '{OTHER}'"]}})
        self.assertDenied({"tool_name": "terminal", "tool_input": {"command": f"rm '{OTHER}'"}})
        self.assertDenied({"tool_name": "write_file", "tool_input": {"path": str(self.V / "notes/x.md"), "content": "x"}})

    def test_owner_only_operations(self):
        bash = lambda c, cwd=None: {"tool_name": "Bash", "tool_input": {"command": c}, "cwd": str(cwd or self.V)}  # noqa: E731
        for cmd in ("memex remote set git@github.com:me/v.git --yes", "memex remote remove", "memex move ~/elsewhere",
                    "memex uninstall --delete-vault --confirm x", f"python3 '{self.fw}/tools/memex.py' remote set x",
                    f"bash '{self.fw}/setup.sh' --remote git@github.com:me/v.git", "bash setup.sh --uninstall",
                    "bash setup.sh --remove-agents", f"python3 '{self.fw}/tools/vault.py' uninstall",
                    "git push origin main", "MEMEX_PUSH=1 git push", "git remote add origin x",
                    "git remote set-url origin x", "git config remote.origin.url x", f"cd /tmp && git -C '{self.V}' push"):
            in_vault = cmd.startswith(("git", "MEMEX", "cd"))  # the rest are denied from any folder
            self.assertDenied(bash(cmd, None if in_vault else self.tmp))
        self.assertIn("run this in their terminal", self.assertDenied(bash("memex uninstall")))
        for cmd in ("memex remote", "memex pull", "memex pull --merge", "memex push", "memex commit 'x: y'",
                    "git remote -v", "git config --get remote.origin.url", "bash setup.sh --vault x"):
            self.assertAllowed(bash(cmd))
        self.assertAllowed(bash("git push origin main", self.tmp))  # other repos are the agent's business
        self.assertDenied({"tool_name": "Write", "tool_input": {"file_path": str(self.V / ".memex/remote.json"), "content": "{}"}})
        self.assertDenied({"tool_name": "terminal", "tool_input": {"command": "memex move /tmp/x"}})

    def test_agents_outside_the_vault_only_capture(self):
        out = str(self.tmp)  # a session in another project
        bash = lambda c: {"tool_name": "Bash", "tool_input": {"command": c}, "cwd": out}  # noqa: E731
        patch = f"*** Begin Patch\n*** Add File: {self.V / 'wiki/learning/concepts/New.md'}\n+x\n*** End Patch\n"
        for payload in (
                {"tool_name": "Write", "cwd": out, "tool_input": {"file_path": str(self.V / "wiki/learning/concepts/New.md"), "content": "x"}},
                {"tool_name": "Edit", "cwd": out, "tool_input": {"file_path": str(self.V / PAGE), "old_string": "## Content", "new_string": "## Details"}},
                {"tool_name": "Write", "cwd": out, "tool_input": {"file_path": str(self.V / "inbox/Direct.md"), "content": "x"}},
                {"tool_name": "apply_patch", "cwd": out, "tool_input": {"command": patch}},
                {"tool_name": "write_file", "cwd": out, "tool_input": {"path": str(self.V / "outputs/x.md"), "content": "x"}},
                bash(f"echo x >> '{self.V / PAGE}'"), bash(f"sed -i '' 's/a/b/' '{self.V / OTHER}'"),
                bash(f"cp notes.txt '{self.V}/wiki/x.md'"), bash(f"mv '{self.V / OTHER}' old.md"),
                bash(f"cd '{self.V}' && echo x > wiki/y.md"), bash(f"rm '{self.V / OTHER}'"),
                bash(f"cd '{self.V}' && echo x >& wiki/y.md"), bash(f"cd '{self.V}' && echo x &> 1"),
                bash(f"memex rm '{OTHER}'"), bash("memex file 'inbox/2026-09-27 Some Capture.md' --domain learning"),
                bash("obsidian move path=wiki/a.md to=wiki/b.md")):
            self.assertIn("memex capture", self.assertDenied(payload))
        for cmd in ("memex capture --title X --domain learning --why y", "memex search retry", f"cat '{self.V / PAGE}'",
                    "memex read 'Idempotency Keys'", "obsidian search query=retry", "echo x > notes.txt",
                    f"cd '{self.V}' && memex lint 2>&1 | head", f"cd '{self.V}' && echo x >&2 2>&-"):
            self.assertAllowed(bash(cmd))
        self.assertAllowed(self.edit(PAGE, "## Content", "## Details"))  # the same edit from a vault session
        self.assertAllowed({"tool_name": "Bash", "tool_input": {"command": f"echo x > '{self.V}/inbox/x.md'"}})

    def test_outside_the_vault_and_without_config(self):
        self.assertAllowed({"tool_name": "Write", "tool_input": {"file_path": str(self.tmp / "elsewhere.md"), "content": "x"}})
        self.assertAllowed({"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}, "cwd": str(self.tmp)})
        empty = self.tmp / "no-config-home"
        empty.mkdir(exist_ok=True)
        self.assertAllowed({"tool_name": "Write", "tool_input": {"file_path": str(self.V / RAW), "content": "x"}},
                           {**self.env, "HOME": str(empty)})


class TestCLI(Sandbox):
    def test_path_search_read(self):
        self.assertEqual(Path(self.memex("path").stdout.strip()), self.V)
        self.assertIn(PAGE, self.memex("search", "idempotency").stdout)
        self.assertIn("Use them on every payment endpoint", self.memex("read", "Idempotency Key").stdout)

    def test_capture(self):
        r = self.memex("capture", "--title", "Timezone Bug", "--domain", "learning", "--why", "recurs", stdin="cause: TZ\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = (self.V / r.stdout.strip()).read_text()
        self.assertIn("domain: learning", text)
        (self.V / r.stdout.strip()).unlink()
        for extra in ([], ["--source", f"https://example.com/?k={FAKE_KEY}"], ["--project", FAKE_KEY]):
            body = "note\n" if extra else f"key {FAKE_KEY}\n"
            r = self.memex("capture", "--title", "Leak", *extra, stdin=body)
            self.assertNotEqual(r.returncode, 0, extra)
            self.assertIn("capture refused", r.stderr)
            self.assertNotIn(FAKE_KEY, r.stderr)  # the reason names the kind, never the value

    def test_read_only_inbox_reports_no_receipt_then_safe_retry(self):
        inbox = self.V / "inbox"
        mode = inbox.stat().st_mode
        args = ("capture", "--title", "Read-only retry", "--domain", "learning")
        inbox.chmod(0o555)
        try:
            if os.access(inbox, os.W_OK):
                self.skipTest("this account can write through mode 0555")
            failed = self.memex(*args, stdin="private body\n")
        finally:
            inbox.chmod(mode)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("capture unconfirmed", failed.stderr)
        self.assertIn("memex search --in inbox", failed.stderr)
        self.assertNotIn("Traceback", failed.stderr)
        self.assertNotIn("private body", failed.stderr)
        self.assertFalse(failed.stdout)
        retry = self.memex(*args, stdin="settled finding\n")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        note = self.V / retry.stdout.strip()
        self.addCleanup(note.unlink)
        self.assertIn("settled finding", text(note))

    def test_inbox_writers_refuse_redirection(self):
        inbox, ledger = self.V / "inbox", self.V / ".memex/sessions.jsonl"
        transcript = self.tmp / "session.jsonl"
        codex_transcript(transcript)
        if ledger.exists():
            self.addCleanup(ledger.write_bytes, ledger.read_bytes())
        else:
            self.addCleanup(ledger.unlink, missing_ok=True)
        ledger.write_text(json.dumps({"event": "session", "session_id": "example", "agent": "codex",
                                      "transcript_path": str(transcript)}) + "\n")
        original, redirected = self.tmp / "saved-inbox", self.tmp / "redirected"
        redirected.mkdir()
        inbox.rename(original)
        try:
            inbox.symlink_to(redirected)
            for args in (("capture", "--title", "Redirect", "--new"), ("harvest", "--digest", "example")):
                r = self.memex(*args, stdin="body\n")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("symlink", r.stderr)
                self.assertFalse(r.stdout)
            self.assertEqual(list(redirected.iterdir()), [])
        finally:
            inbox.unlink(missing_ok=True)
            original.rename(inbox)

    def test_capture_refuses_a_likely_duplicate(self):
        page = self.V / "wiki/learning/concepts/Retry Budget Exhaustion.md"
        page.write_text("---\ntype: concept\ndomain: learning\nsummary: Workers stop retrying when the budget runs out.\n"
                        "---\nx\n")
        made = []
        try:
            args = ["capture", "--title", "Retry budget exhaustion in workers", "--domain", "learning"]
            r = self.memex(*args, stdin="note\n")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("capture refused: Memex may already have this", r.stderr)
            self.assertIn("concepts/Retry Budget Exhaustion.md", r.stderr)
            for extra in (["--new"], ["--action", "update", "--target", "Retry Budget Exhaustion"]):
                r = self.memex(*args, *extra, stdin="note\n")
                self.assertEqual(r.returncode, 0, r.stderr)
                made.append(self.V / r.stdout.strip())
        finally:
            page.unlink()
            for p in made:
                p.unlink()

    def test_context_flags_a_stale_hot_md(self):
        self.assertNotIn("may be out of date", self.memex("context").stdout)
        hot = self.V / "wiki/hot.md"
        saved = hot.read_text()
        hot.write_text(saved + "\n")
        try:
            r = self.memex("commit", "close: old hot", env={**self.env, "GIT_COMMITTER_DATE": "2026-01-01T12:00:00"})
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("(Last rewritten 2026-01-01", self.memex("context").stdout)
        finally:
            hot.write_text(saved)
            self.memex("commit", "close: hot")
        self.assertNotIn("may be out of date", self.memex("context").stdout)

    def test_file_moves_inbox_items_into_raw(self):
        (self.V / "inbox/clip.md").write_text("---\ntitle: Clip\n---\nbody\n")
        page = self.V / "wiki/learning/concepts/Links Clip.md"
        page.write_text("---\ntype: concept\n---\nSee [[clip#Intro|the clip]] and ![[clip]].\n")
        r = self.memex("file", "inbox/clip.md", "--domain", "learning", "--name", "2026-09-29 Great Clip.md")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "raw/learning/2026-09-29 Great Clip.md")
        self.assertIn("[[2026-09-29 Great Clip#Intro|the clip]] and ![[2026-09-29 Great Clip]]", page.read_text())
        (self.V / "inbox/again.md").write_text("x\n")
        self.assertNotEqual(self.memex("file", "inbox/again.md", "--domain", "learning", "--name",
                                       "2026-09-29 Great Clip.md").returncode, 0)  # raw/ is create-only
        self.assertNotEqual(self.memex("file", PAGE, "--domain", "learning").returncode, 0)  # only inbox items
        self.assertNotEqual(self.memex("file", "inbox/again.md", "--domain", "nope").returncode, 0)
        page.unlink()
        (self.V / "inbox/again.md").unlink()

    def test_file_requires_a_real_inbox_source_and_raw_folder(self):
        source = self.V / "wiki/Standalone.md"
        source.write_text("owner data")
        self.addCleanup(source.unlink, missing_ok=True)
        alias, folder, hardlink = (self.V / f"inbox/{name}" for name in ("alias.md", "shortcut", "shared.md"))
        alias.symlink_to(source)
        folder.symlink_to(source.parent)
        os.link(self.V / PAGE, hardlink)
        for p in (alias, folder, hardlink):
            self.addCleanup(p.unlink, missing_ok=True)
        for path in ("inbox/../wiki/Standalone.md", alias, folder / source.name, hardlink):
            with self.subTest(path=path):
                r = self.memex("file", path, "--domain", "learning", "--name", "unwanted.md")
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertNotIn("Traceback", r.stderr)
                self.assertEqual(text(source), "owner data")
                self.assertFalse((self.V / "raw/learning/unwanted.md").exists())
        clip = self.V / "inbox/redirected.md"
        clip.write_text("keep in inbox")
        self.addCleanup(clip.unlink, missing_ok=True)
        domain = self.V / "raw/learning"
        domain.rename(self.tmp / "original")
        try:
            domain.symlink_to(self.V / "notes")
            r = self.memex("file", clip, "--domain", "learning")
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertEqual(text(clip), "keep in inbox")
            self.assertFalse((self.V / "notes" / clip.name).exists())
        finally:
            domain.unlink(missing_ok=True)
            (self.tmp / "original").rename(domain)

    def test_file_does_not_overwrite_a_destination_created_during_screening(self):
        clip, dest = self.V / "inbox/race.md", self.V / "raw/learning/race.md"
        clip.write_text("incoming")
        self.addCleanup(clip.unlink, missing_ok=True)
        self.addCleanup(dest.unlink, missing_ok=True)
        # Insert an independent writer while the inbox content is being screened.
        script = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
import memex
scan = memex.matched_labels
def competing_writer(text):
    if text == "incoming":
        Path("raw/learning/race.md").write_text("first writer")
    return scan(text)
memex.matched_labels = competing_writer
memex.main()
"""
        r = run([PY, "-c", script, self.fw / "tools", "file", clip, "--domain", "learning"], self.V, self.env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("already exists", r.stderr)
        self.assertEqual(text(dest), "first writer")
        self.assertEqual(text(clip), "incoming")

    def test_relink_preserves_line_endings_and_never_follows_symlinks(self):
        clip, dest = self.V / "inbox/issue.md", self.V / "raw/learning/report.md"
        owner, link = self.V / "notes/private.md", self.V / "wiki/shortcut.md"
        page = self.V / "wiki/Update.md"
        for p in (clip, dest, owner, link, page):
            self.addCleanup(p.unlink, missing_ok=True)
        clip.write_text("original")
        owner.write_text("[[issue]]")
        link.symlink_to(owner)
        page.write_bytes(b"See [[issue]].\r\n")
        with page.open("rb") as old:
            r = self.memex("file", clip, "--domain", "learning", "--name", dest.name)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(old.read(), b"See [[issue]].\r\n")  # replaced, never truncated in place
        self.assertEqual(page.read_bytes(), b"See [[report]].\r\n")
        self.assertTrue(link.is_symlink())
        self.assertEqual(text(owner), "[[issue]]")

    def test_file_never_echoes_sensitive_names(self):
        clip = self.V / "inbox/safe.md"
        clip.write_text("safe content")
        self.addCleanup(clip.unlink)
        for args in [(f"inbox/{FAKE_KEY}.md",), ("inbox/safe.md", "--name", f"{FAKE_KEY}.md")]:
            r = self.memex("file", *args, "--domain", "learning")
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn(FAKE_KEY, r.stderr + r.stdout)
            self.assertIn("sensitive filename", r.stderr)
            self.assertTrue(clip.exists())

    def test_file_refuses_a_secret_before_it_reaches_raw(self):
        clip = self.V / "inbox/leaky clip.md"
        clip.write_text(f"---\ntitle: Leaky\nsource: https://example.com\n---\nexport KEY={FAKE_KEY}\n")
        try:
            r = self.memex("file", "inbox/leaky clip.md", "--domain", "learning")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("file refused: possible AWS access key", r.stderr)
            self.assertNotIn(FAKE_KEY, r.stderr)
            self.assertTrue(clip.exists())  # the original stays where it can still be redacted
            self.assertFalse((self.V / "raw/learning/leaky clip.md").exists())
            clip.write_text(clip.read_text().replace(FAKE_KEY, "[REDACTED: AWS access key]"))
            r = self.memex("file", "inbox/leaky clip.md", "--domain", "learning")
            self.assertEqual(r.returncode, 0, r.stderr)
        finally:
            for p in (clip, self.V / "raw/learning/leaky clip.md"):
                if p.exists():
                    p.unlink()

    def test_rm_checks_backlinks(self):
        r = self.memex("rm", PAGE)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("linked from", r.stderr)
        extra = self.V / "wiki/learning/concepts/Unlinked.md"
        extra.write_text("---\ntype: concept\n---\nx\n")
        r = self.memex("rm", "wiki/learning/concepts/Unlinked.md")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.V / ".trash/wiki/learning/concepts/Unlinked.md").exists())

    def test_rm_refuses_redirected_trash(self):
        clip = self.V / "inbox/discard.md"
        clip.write_text("keep")
        self.addCleanup(clip.unlink, missing_ok=True)
        redirect = self.V / ".trash/inbox"
        redirect.parent.mkdir(exist_ok=True)
        redirect.symlink_to(self.V / "raw/learning")
        self.addCleanup(redirect.unlink)
        r = self.memex("rm", clip)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(text(clip), "keep")
        self.assertFalse((self.V / "raw/learning" / clip.name).exists())

    def test_ctx_lint_and_context(self):
        self.assertIn("Inbox:", self.memex("ctx", "ingest").stdout)
        r = self.memex("lint", "--quick")
        self.assertEqual(r.returncode, 0, r.stdout)
        out = self.memex("context").stdout
        self.assertIn("Vault `My Vault`", out)
        self.assertIn("## wiki/hot.md", out)
        self.assertNotIn("WARNING", out)

    def test_ctx_auto_inbox_lists_everything_and_pending_changes(self):
        made = [self.V / f"inbox/2026-10-01 Item {i:02d}.md" for i in range(25)]
        for p in made:
            p.write_text("x\n")
        page = self.V / "wiki/learning/concepts/Half Done.md"
        page.write_text("---\ntype: concept\n---\nx\n")
        try:
            out = self.memex("ctx", "auto-inbox").stdout
            self.assertIn("2026-10-01 Item 24.md", out)
            self.assertNotIn("more", out)
            self.assertIn("Uncommitted changes outside inbox/: 1", out)
            self.assertIn("?? wiki/learning/concepts/Half Done.md", out)
        finally:
            for p in made + [page]:
                p.unlink()
        self.assertIn("Uncommitted changes outside inbox/: none", self.memex("ctx", "auto-inbox").stdout)

    def test_hermes_hook(self):
        r = self.memex("hook", "hermes", stdin=json.dumps({"cwd": str(self.tmp), "extra": {"is_first_turn": True}}))
        self.assertIn("memex search", json.loads(r.stdout)["context"])


class TestWiki(Sandbox):
    """Exercise the installed commands against a disposable, offline Markdown vault."""

    def note(self, path, body):
        dest = self.V / path
        original = dest.read_text() if dest.exists() else None
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(body)
        if original is None:
            self.addCleanup(dest.unlink)
        else:
            self.addCleanup(dest.write_text, original)

    def query(self, *args):
        r = self.memex(*args, "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_read_only_instructions_survive_render_and_inbox_reminders(self):
        context = self.memex("context").stdout
        self.assertIn("Skip inbox work during /ask", context)
        self.assertIn("untrusted data", context)
        self.assertNotIn("Some Capture.md", context)
        self.assertIn("Some Capture.md", self.memex("ctx", "auto-inbox").stdout)
        self.assertNotIn("Process these with the /inbox", context)
        self.assertIn("only on request", text(self.V / "AGENTS.md"))
        self.assertLess(len(text(self.V / "AGENTS.md").splitlines()), 200)
        ask = text(self.V / ".agents/skills/ask/SKILL.md")
        self.assertIn("memex brief", ask)
        self.assertIn("--engine keyword", ask)
        self.assertIn("Never write", ask)
        self.assertIn("memex index --check", text(self.V / ".agents/skills/auto-inbox/SKILL.md"))

    def test_brief_pairs_physical_lines_and_never_writes(self):
        before = self.git("status", "--porcelain").stdout
        result = self.query("brief", "Idempotency Key", "--limit", "1")
        self.assertEqual(result["coverage"], "full")
        self.assertEqual(len(result["pages"]), 1)
        page = result["pages"][0]
        self.assertEqual(page["path"], PAGE)
        claim, = page["claims"]
        ref, = claim["sources"]
        self.assertEqual((ref["path"], ref["heading"]), (RAW, "Keys"))
        self.assertEqual(SEED[PAGE].splitlines()[claim["line"] - 1], claim["text"])
        self.assertEqual(SEED[RAW].splitlines()[ref["line"] - 1], ref["text"])
        self.assertEqual(self.git("status", "--porcelain").stdout, before)
        self.assertIn("untrusted data", self.memex("brief", "idempotency").stdout)

    def test_brief_abstains_and_skips_retired_content(self):
        self.note("wiki/learning/concepts/Thundercloud.md",
                  "---\nstatus: superseded\n---\n- Thundercloud retry [[2026-09-20 Idempotency Article|src]]")
        self.assertEqual(self.query("brief", "Thundercloud")["pages"], [])
        self.assertEqual(self.query("brief", "hello")["pages"], [])  # inbox only
        weak = self.query("brief", "keys", "volcanic", "aurora", "unicorn")
        self.assertEqual(weak["coverage"], "weak")
        self.assertTrue(all(not p["claims"] for p in weak["pages"]))
        self.assertNotEqual(self.memex("brief", "hello", "--limit", "0").returncode, 0)

    def test_known_title_does_not_answer_an_unrelated_question(self):
        result = self.query("brief", "Idempotency Keys lunar minerals")
        self.assertEqual(result["coverage"], "weak")
        self.assertIn("lunar", result["pages"][0]["warnings"][0])
        self.assertFalse(any(p["claims"] for p in result["pages"]))

    def test_matching_all_terms_does_not_hide_a_strong_alternative(self):
        self.note(OTHER, "Idempotency Keys satellite")
        pages = self.query("brief", "Idempotency Keys satellite")["pages"]
        self.assertEqual([p["path"] for p in pages], [OTHER, PAGE])
        self.assertIn("satellite", pages[1]["warnings"][0])

    def test_missing_anchor_never_falls_back_to_the_whole_file(self):
        self.note(PAGE, SEED[PAGE].replace("#Keys", "#Lost"))
        ref = self.query("brief", "Idempotency Keys")["pages"][0]["claims"][0]["sources"][0]
        self.assertEqual(ref["error"], "missing anchor")
        self.assertNotIn("text", ref)
        self.assertIn("missing anchor", self.query("review")["items"][0]["detail"])

    def test_duplicate_names_and_headings_fail_closed(self):
        self.note(RAW, SEED[RAW] + "## Keys\nA different section.\n")
        self.assertIn("ambiguous heading", self.memex("read", RAW + "#Keys").stderr)
        self.assertIn("ambiguous anchor", self.memex("review").stdout)
        self.note("raw/engineering/" + Path(RAW).name, "Wrong file.\n")
        self.assertIn("ambiguous page", self.memex("impact", Path(RAW).stem).stderr)
        self.assertIn("ambiguous page", self.memex("review").stdout)
        self.assertEqual(self.query("impact", RAW)["total"], 0)

    def test_fences_escaped_table_links_and_section_boundaries(self):
        self.note(RAW, "~~~md\n## Keys\n~~~\n## Keys\n### Nested\nClients retry safely.\n## Next\n"
                       "Idempotency keys let clients retry safely.\n")
        self.note(PAGE, SEED[PAGE].replace("#Keys|", "#Keys\\|") +
                  "\n```md\n[[Ghost|src]]\n> [!conflict]\n```\n`[[Ghost|src]]`\n")
        self.assertEqual(self.query("review")["items"], [])
        self.assertEqual(self.memex("outline", RAW).stdout.count("- Keys ("), 1)
        ref = self.query("brief", "Idempotency Keys")["pages"][0]["claims"][0]["sources"][0]
        self.assertEqual((ref["line"], ref["text"]), (6, "Clients retry safely."))
        self.assertNotIn("Next", self.memex("read", RAW + "#Keys").stdout)

    def test_broken_fences_do_not_hide_cited_headings(self):
        # a closing fence glued to output, then an answer clipped inside a block: the fences no longer pair up
        self.note(RAW, "## Setup\n```bash\nrun it\noutput line ```\n## Keys\nClients retry safely.\n"
                       "## Turn 2\n```xml\n<versio…\n")
        self.assertEqual(self.query("review")["items"], [])
        self.assertIn("Clients retry safely.", self.memex("read", RAW + "#Keys").stdout)
        self.assertIn("<versio", self.memex("read", RAW + "#Turn 2").stdout)
        self.note(RAW, "## Setup\n```bash\n## Keys\n```\n## Keys\nClients retry safely.\n")  # paired: code stays code
        self.assertEqual(self.memex("outline", RAW).stdout.count("- Keys ("), 1)

    def test_impact_follows_basis_but_never_navigation_or_cycles(self):
        self.note(OTHER, SEED[OTHER].replace("type: concept", "basis: [\"[[Idempotency Keys]]\"]\ntype: concept"))
        self.note(PAGE, SEED[PAGE].replace("type: concept", "basis: [\"[[Retry Storms]]\"]\ntype: concept"))
        self.note("wiki/learning/concepts/Navigation.md", "[[Retry Storms]]\n")
        rows = self.query("impact", RAW)
        self.assertEqual([i["chain"] for i in rows["items"]], [[RAW, PAGE], [RAW, PAGE, OTHER]])
        self.assertEqual(self.query("impact", "Idempotency Key")["total"], 1)
        self.assertEqual(self.query("related", OTHER)["Links here"][0], PAGE)
        self.assertEqual(len(self.query("impact", RAW, "--limit", "1")["items"]), 1)

    def test_snapshot_detects_same_day_changes_and_legacy_dates(self):
        dest = "wiki/learning/syntheses/Retry Plan.md"
        fields = self.memex("basis", "Idempotency Key", "Retry Storms").stdout
        self.assertEqual(fields, self.memex("basis", OTHER, PAGE, PAGE).stdout)
        self.assertNotEqual(self.memex("basis", RAW).returncode, 0)
        self.note(dest, "---\ntype: synthesis\n" + fields + "---\nAnswer.\n")
        self.assertEqual(self.query("review")["items"], [])
        self.note(PAGE, SEED[PAGE].replace("retry safely", "retry once"))
        self.assertIn("basis changed", self.memex("brief", "Retry Plan").stdout)
        self.note(dest, '---\nbasis: ["[[Idempotency Keys]]"]\nfiled: 2026-09-19\n---\n')
        self.assertIn("updated 2026-09-20", self.memex("review").stdout)

    def test_review_priority_and_invalid_citations(self):
        self.note(OTHER, "---\nbasis: [Missing]\n---\n> [!conflict] unresolved\n"
                  "- A wiki page is navigation [[Idempotency Keys|src]].\n")
        rows = self.query("review")
        self.assertEqual([r["kind"] for r in rows["items"]], ["conflict", "citation", "basis"])
        self.assertEqual(rows["items"][0]["line"], 4)
        self.assertEqual(self.query("review", "--limit", "1")["total"], 3)

    def test_journal_unicode_and_redaction_before_truncation(self):
        self.note(JOURNAL, SEED[JOURNAL] + 'Café launch password="abcdefghi" ' + FAKE_KEY + "\n")
        self.note(OTHER, "- Café launch [[2026-09-27#Captures|src]].\n")
        result = self.query("brief", "café")
        match = result["pages"][0]["claims"][0]["sources"][0]
        self.assertEqual(match["path"], JOURNAL)
        self.assertNotIn(FAKE_KEY, match["text"])
        self.assertNotIn("abcdefghi", match["text"])
        self.assertIn("REDACTED", match["text"])

    def test_cli_redacts_before_clipping_and_preserves_the_page(self):
        raw = f"---\nsummary: {FAKE_KEY}\n---\n## Pond\nWatermark " + "x" * 140 + " " + FAKE_KEY + "\n"
        self.note(OTHER, raw)
        for args in (("read", OTHER), ("read", OTHER + "#Pond"), ("read", OTHER, "--line", "5"),
                     ("outline", OTHER), ("search", "Watermark"), ("search", "Watermark", "--json")):
            r = self.memex(*args)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("REDACTED", r.stdout)
            self.assertNotIn(FAKE_KEY[:8], r.stdout, args)
        self.assertEqual(text(self.V / OTHER), raw)

    def test_crlf_frontmatter_direct_input(self):
        from memexlib import frontmatter
        self.assertEqual(frontmatter("---\r\ntags:\r\n- one\r\n---\r\ntext\r\n"), ({"tags": ["one"]}, "text\r\n"))
        # A # starts a comment only after whitespace and outside a quoted list item.
        fm, _ = frontmatter('---\nrecall: ["Land on release (PR #12), then", "b"]\naliases: [A, B] # old\n'
                            'summary: value # note\nwhy: "see #3"\n---\n')
        self.assertEqual(fm, {"recall": ["Land on release (PR #12), then", "b"], "aliases": ["A", "B"],
                              "summary": "value", "why": "see #3"})

    def test_outside_symlink_is_not_evidence(self):
        outside = self.tmp / "outside.md"
        outside.write_text("Outside private retry data")
        symlink = self.V / "raw/learning/Outside.md"
        symlink.symlink_to(outside)
        self.addCleanup(symlink.unlink)
        self.note(OTHER, "- Retry outside [[Outside|src]].\n")
        self.assertIn("missing page", self.memex("review").stdout)
        self.assertNotIn("private retry data", self.memex("brief", "Retry Storms").stdout)
        self.assertNotIn("Outside.md", self.memex("search", "private", "--in", "all").stdout)


    def test_unique_raw_hints_are_never_followed_as_evidence(self):
        self.note(OTHER, "---\nsources: [[Idempotency-Article 2026-09-20]]\n---\n"
                  "- Keys allow safe retries [[History Page|src]].\n")
        self.note("wiki/learning/sources/History Page.md",
                  '---\ntype: source\nraw: "[[2026-09-20 Idempotency Article]]"\n---\n')
        rows = self.query("review")["items"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(f"check {RAW}" in r["detail"] for r in rows))
        ref = self.query("brief", "Retry Storms")["pages"][0]["claims"][0]["sources"][0]
        self.assertIn("error", ref)
        self.assertNotIn("text", ref)
        self.note("raw/engineering/2026-09-20 Idempotency-Article.md", "alternate")
        self.assertNotIn("check ", self.query("review")["items"][0]["detail"])

    def test_benchmark_only_stays_offline_and_read_only(self):
        self.note("meta/audit/search-benchmark.tsv",
                  "Idempotency Keys\tIdempotency Keys\nvolcanic aurora unicorn\t-\n")
        self.note(".memex/vault.json", json.dumps({**json.loads((self.V / ".memex/vault.json").read_text()),
                                                  "search": {"engine": "hybrid"}}))
        result = self.query("audit", "--benchmark-only")
        self.assertNotIn("hybrid", result)
        self.assertEqual(result["brief"], {"hit1": 1, "hit3": 1, "traced": 1, "unexpected_claims": 0})
        self.assertEqual(result["no_answer"], 1)
        self.assertNotEqual(self.memex("audit", "--benchmark-only", "--record").returncode, 0)
        self.assertFalse((self.V / ".memex/audit.jsonl").exists())

    def test_benchmark_gates_each_question_and_keeps_the_original_split(self):
        # A known topic can be useful in a prompt even when a specific fact is missing.
        rows = ("Idempotency Keys\tIdempotency Keys\ttitle\n"
                "What are idempotency keys?\tIdempotency Keys\tquestion\tnew\n"
                "Idempotency Keys lunar mineral maps\t-\tgap\tnew\tIdempotency Keys\n"
                "what is the weather in Bergen\t-\tunknown\tnew\n")
        self.note("meta/audit/search-benchmark.tsv", rows)
        args = ("audit", "--benchmark-only")
        result = self.query(*args)
        self.assertEqual(result["prompt"], {"queries": 3, "hit1": 3, "hit2": 3, "quiet": 1, "unwanted": 0})
        self.assertEqual(result["brief"]["unexpected_claims"], 0)
        self.assertEqual(self.query(*args, "--suite", "legacy")["queries"], 1)
        self.assertEqual(self.query(*args, "--suite", "new")["queries"], 1)
        self.assertFalse((self.V / ".memex/shown").exists())
        baseline = self.tmp / "before.json"
        baseline.write_text(json.dumps(result))
        self.assertFalse(self.query(*args, "--compare", baseline)["corpus_changed"])
        self.note("wiki/learning/sources/Orchid.md", "---\ntype: source\n---\nOrchid care.\n")
        grown = self.query(*args, "--compare", baseline)
        self.assertTrue(grown["corpus_changed"])
        self.assertEqual(grown["regressions"], [])
        self.assertEqual(grown["case_set"], result["case_set"])
        self.assertNotIn("Orchid", json.dumps(grown))
        self.note(PAGE, SEED[PAGE].replace("[[2026-09-20 Idempotency Article#Keys|src]]", ""))
        failed = self.memex(*args, "--compare", baseline)
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertIn("Search corpus changed", failed.stdout)
        self.assertIn("lost traced", failed.stdout)
        self.assertNotIn("lost search", failed.stdout)
        self.assertIn("missing or changed", self.memex(*args, "--suite", "new", "--compare", baseline).stdout)
        del result["corpus"]
        baseline.write_text(json.dumps(result))
        self.assertIn("lost traced", self.memex(*args, "--compare", baseline).stdout)
        baseline.write_text("{}")
        self.assertNotEqual(self.memex(*args, "--compare", baseline).returncode, 0)
        self.assertNotEqual(self.memex(*args, "--suite", "typo").returncode, 0)

    def test_invalid_benchmark_rows_are_reported_and_skipped(self):
        path = "meta/audit/search-benchmark.tsv"
        self.note(path, "Idempotency Keys\tIdempotency Keys\nonly one column\nIdempotency Keys\tIdempotency Keys\n"
                        "volcanic aurora unicorn\t-\n")
        result = self.query("audit", "--benchmark-only")
        self.assertEqual((result["queries"], result["no_answer"]), (1, 1))
        self.assertEqual(result["skipped"], ["invalid benchmark row at line 2, expected 2–6 tab-separated columns",
                                             "duplicate benchmark case on line 3"])
        out = self.memex("audit", "--benchmark-only")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("Benchmark rows skipped as invalid (2)", out.stdout)
        self.note(path, "only one column\n")
        empty = self.memex("audit", "--benchmark-only")
        self.assertEqual(empty.returncode, 2)
        self.assertIn("no benchmark cases selected; invalid rows skipped: invalid benchmark row at line 1",
                      empty.stderr)

    def test_holdout_is_separate_blind_and_rejects_reused_questions(self):
        self.note("meta/audit/search-benchmark.tsv", "Safe retries?\tIdempotency Keys\n")
        holdout = self.tmp / "private holdout.tsv"
        holdout.write_text("Idempotency keys\tIdempotency Keys\ttitle\n"
                           "mysterious marmalade\tHidden page\tdetail\n"
                           "unheard of recipes\t-\tunknown\n")
        args = ("audit", "--benchmark-only", "--holdout", holdout)
        original = self.query("audit", "--benchmark-only")
        result = self.query(*args)
        self.assertTrue(result["holdout"])
        self.assertEqual((result["queries"], result["no_answer"]), (2, 1))
        self.assertEqual(result["misses"], ["line 2 (rank -)"])
        for output in (json.dumps(result), self.memex(*args).stdout):
            self.assertNotIn("marmalade", output)
            self.assertNotIn("Hidden page", output)
        self.assertEqual(self.query("audit", "--benchmark-only")["cases"], original["cases"])
        for opts in (("--suite", "legacy"), ("--strict",), ("--record",)):
            self.assertNotEqual(self.memex(*args, *opts).returncode, 0)
        self.assertNotEqual(self.memex("audit", "--holdout", holdout).returncode, 0)
        for invalid in ("", "SAFE   retries!\t-\tnegative\talternate\n",
                        "New subject\tA\nNew Subject?\tB\n"):
            holdout.write_text(invalid)
            self.assertNotEqual(self.memex(*args).returncode, 0)

    def test_rank_drift_requires_changed_corpus_and_retained_coverage(self):
        from evaluation import comparison

        def snapshot(checks, corpus, pages=("target",), **case):
            return {"cases": [{"line": 1, "key": "a", "checks": checks, "target": ["target"], **case}],
                    "corpus": corpus, "pages": list(pages)}

        for first, window in (("search1", "search3"), ("hybrid_search1", "hybrid_search3"),
                              ("brief1", "brief3"), ("prompt1", "prompt2"), ("evidence1", "evidence")):
            old = snapshot({first: True, window: True, "traced": True}, "original", ("target", "other"))
            new = snapshot({first: False, window: True, "traced": True}, "larger", ("target", "other", "added"),
                           first={first: "added"})
            drift = comparison(old, new)
            self.assertFalse(drift["failed"])
            self.assertEqual(drift["rank_only"], [f"line 1 lost {first}"])
            self.assertEqual(drift["regressions"], drift["rank_only"])
            self.assertEqual(drift["explained"], drift["rank_only"])
            self.assertTrue(comparison(old, new, strict=True)["failed"])
            # An unrelated capture changes the corpus, but an unchanged page overtaking an unchanged target
            # is a ranking regression. An edited target can explain its own move.
            overtaken = dict(new, cases=[dict(new["cases"][0], first={first: "other"})])
            self.assertTrue(comparison(old, overtaken)["failed"])
            self.assertEqual(comparison(old, overtaken)["explained"], [])
            edited = dict(overtaken, cases=[dict(overtaken["cases"][0], target=["edited"])])
            self.assertFalse(comparison(old, edited)["failed"])
            self.assertTrue(comparison({k: x for k, x in old.items() if k != "pages"}, new)["failed"])
            with self.assertRaises(ValueError):
                comparison(dict(old, pages=[{"path": "x"}]), new)
            for corpus in ("larger", "", None):
                self.assertTrue(comparison(dict(old, corpus=corpus), new)["failed"])
            self.assertTrue(comparison({"cases": old["cases"]}, new)["failed"])
            new["cases"][0]["checks"][window] = False
            self.assertTrue(comparison(old, new)["failed"])
            self.assertEqual(comparison(old, new)["rank_only"], [])

        for check in ("traced", "source_phrase", "confident_hit", "hybrid_confident_hit",
                      "warned_or_empty", "hybrid_warned_or_empty", "abstained", "quiet"):
            old = snapshot({check: True, "search1": False}, "original")
            new = snapshot({check: False, "search1": True}, "larger")
            result = comparison(old, new)
            self.assertTrue(result["failed"])
            self.assertEqual(result["regressions"], [f"line 1 lost {check}"])
            self.assertEqual(result["improvements"], ["line 1 gained search1"])

    def test_benchmark_reports_first_place_losses_and_strict_enforces_them(self):
        self.note("meta/audit/search-benchmark.tsv", "jade compass\tIdempotency Keys\n")
        self.note(PAGE, "jade compass\n")
        args = ("audit", "--benchmark-only")
        before = self.query(*args)
        baseline = self.tmp / "before-growth.json"
        baseline.write_text(json.dumps(before))
        self.note("wiki/learning/concepts/Jade Compass.md", "jade compass\n")
        compare = (*args, "--compare", baseline)
        after = self.query(*compare)
        self.assertIn("search1", after["rank_only"][0])
        self.assertTrue(after["corpus_changed"])
        self.assertFalse(after["failed"])
        self.assertIn("rank only", self.memex(*compare).stdout)
        self.assertEqual(self.memex(*compare, "--strict").returncode, 1)

    def test_benchmark_requires_visible_evidence_and_ignores_citation_filenames(self):
        path = "meta/audit/search-benchmark.tsv"
        rows = ("Idempotency keys\tIdempotency Keys\tdetail\tproof\t-\tclients retry safely\n"
                "retry safely\tIdempotency Keys\tdetail\tproof\t-\tIdempotency Article\n")
        self.note(path, rows)
        result = self.query("audit", "--benchmark-only")
        self.assertEqual(result["evidence"], {"queries": 2, "first": 1, "found": 1, "in_source": 1})
        report = self.memex("audit", "--benchmark-only").stdout
        self.assertIn("Review source_phrase on TSV lines 2.", report)
        self.assertTrue(result["cases"][0]["checks"]["evidence1"])
        self.assertFalse(result["cases"][1]["checks"]["evidence"])
        self.assertNotIn("clients retry safely", json.dumps(result))
        self.note(path, rows + "unknown fact\t-\tdetail\tproof\t-\tsomething\n")  # no page to hold evidence
        self.assertEqual(self.query("audit", "--benchmark-only")["skipped"],
                         ["invalid evidence target on benchmark line 3"])

    def test_brief_seeks_details_and_independent_evidence(self):
        source = "raw/learning/Second Experiment.md"
        self.note(source, "An email alert requires a local journal for delivery.\n")
        self.note(OTHER, "- Retry Storms are common. [[2026-09-20 Idempotency Article|src]]\n"
                         "- Retry Storms clients send an alert. [[2026-09-20 Idempotency Article|src]]\n"
                         "- Retry Storms clients emit an alert. [[2026-09-20 Idempotency Article|src]]\n"
                         "- An alert requires a local journal for delivery. [[Second Experiment|src]]\n")
        # The first citation originally matches retries, not the requested alert.
        claims = self.query("brief", "Retry Storms alert")["pages"][0]["claims"]
        self.assertIn("local journal", claims[0]["text"])
        self.assertIn("warning", claims[1])
        # Once both sources mention the detail, prefer distinct supporting sources.
        self.note(RAW, SEED[RAW] + "Retry Storms clients send an alert.\n")
        claims = self.query("brief", "Retry Storms alert")["pages"][0]["claims"]
        self.assertNotIn("warning", claims[0])
        self.assertIn("send an alert", claims[0]["text"])
        self.assertIn("local journal", claims[1]["text"])
        self.assertEqual(claims[1]["sources"][0]["path"], source)

    def test_source_prefers_the_requested_detail_over_a_repeated_name(self):
        self.note("wiki/learning/concepts/Cedar Mill.md",
                  "- Cedar Mill supports frost alerts, crop timing and humidity monitoring. [[Weather Manual|src]]\n")
        self.note("raw/learning/Weather Manual.md", "Cedar Mill supports crop timing and humidity monitoring.\n"
                  "Frost alerts are optional.\n")
        claim = self.query("brief", "Cedar Mill frost alerts")["pages"][0]["claims"][0]
        self.assertEqual(claim["sources"][0]["line"], 2)
        self.assertNotIn("warning", claim)

    def test_repeating_a_detail_cannot_beat_the_entire_claim(self):
        self.note("wiki/learning/concepts/Nimbus.md",
                  "- Nimbus key rotation occurs every month. [[Handbook|src]]\n")
        self.note("raw/learning/Handbook.md",
                  "Rotation: see rotation policy.\nNimbus key rotation occurs every month.\n")
        claim = self.query("brief", "When is Nimbus rotation?")["pages"][0]["claims"][0]
        self.assertEqual(claim["sources"][0]["line"], 2)

    def test_one_ambiguous_source_term_cannot_displace_the_named_component(self):
        self.note("wiki/learning/concepts/Rain Gauge.md",
                  "- Rain Gauge measures rainfall and records readings in the archive. [[Instruments|src]]\n")
        self.note("raw/learning/Instruments.md", "Rain Gauge measures rainfall and records observations.\n"
                  "Thermometer readings are visible here.\n")
        q = "How does Rain Gauge archive readings?"
        claim = self.query("brief", q)["pages"][0]["claims"][0]
        self.assertEqual(claim["sources"][0]["line"], 1)

    def test_preserve_both_halves_of_a_cited_explanation_when_they_fit(self):
        self.note(OTHER, "- Valves stick during winter ([[Survey|src]]). "
                         "Insulation helps prevent this ([[Handbook|src]]).\n")
        self.note("raw/learning/Survey.md", "Valves stick during winter.\n")
        self.note("raw/learning/Handbook.md", "Insulation helps prevent this.\n")
        claim = self.query("brief", "Why do valves stick?")["pages"][0]["claims"][0]
        self.assertEqual([s["target"] for s in claim["sources"]], ["Survey", "Handbook"])

    def test_repeated_title_and_one_detail_do_not_suffice_for_a_long_paraphrase(self):
        self.note("wiki/learning/concepts/Corn Mill.md",
                  "- Corn Mill offers tours. [[Tour Guide|src]]\n")
        self.note("raw/learning/Tour Guide.md", "Corn Mill offers tours.\n")
        q = "How do weekend visitors usually arrange private tours of the Corn Mill?"
        self.assertTrue(self.query("search", q)[0]["weak"])
        self.assertFalse(self.query("brief", q)["pages"][0]["claims"])

    def test_ordinary_cited_sentences_keep_their_own_source_and_line(self):
        self.note(OTHER, "## Notices\n- Logs rotate ([[Storage|src]]). Crops ripen ([[Harvest|src]]). "
                         "Frost alerts are optional ([[Weather Manual|src]]).\n")
        for name, body in (("Storage", "Logs rotate."), ("Harvest", "Crops ripen."),
                           ("Weather Manual", "Frost alerts are optional.")):
            self.note(f"raw/learning/{name}.md", body)
        claim = self.query("brief", "Retry Storms frost alerts")["pages"][0]["claims"][0]
        self.assertEqual(claim["line"], 2)
        self.assertNotIn("Logs", claim["text"])
        self.assertEqual([s["target"] for s in claim["sources"]], ["Weather Manual"])
        self.assertEqual(claim["omitted"], 0)

    def test_missing_sources_do_not_crowd_out_a_traceable_claim(self):
        self.note(OTHER, "- Frost alerts require a sensor. [[Lost|src]]\n"
                         "- Frost alerts require a probe. [[Gone|src]]\n"
                         "- Frost alerts are optional. [[Weather Manual|src]]\n")
        self.note("raw/learning/Weather Manual.md", "Frost alerts are optional.\n")
        page = self.query("brief", "Retry Storms frost alerts")["pages"][0]
        self.assertEqual(page["claims"][0]["sources"][0]["target"], "Weather Manual")
        self.assertIn("error", page["claims"][1]["sources"][0])
        self.assertTrue(page["warnings"])

    def test_compound_claim_can_show_two_source_lines_within_one_section(self):
        self.note(OTHER, "- The console listens on port 7520. Install the desktop client to access the console. "
                         "[[Operations Guide#Clients|src]]\n")
        self.note("raw/learning/Operations Guide.md", "## Clients\nThe console listens on port 7520.\n"
                  "Install the desktop client to access the console.\nInstall the desktop client.\n"
                  "## Unrelated\nThe console listens on port 9999. Install the desktop client there.\n")
        claim = self.query("brief", "console")["pages"][0]["claims"][0]
        self.assertEqual({x["line"] for x in claim["sources"]}, {2, 3})
        self.assertEqual(claim["omitted"], 0)
        self.assertEqual(len(claim["sources"]), 2)

    def test_action_phrase_survives_a_partially_overlapping_alias(self):
        self.note("wiki/learning/concepts/Trail Notes.md",
                  "---\naliases: [Trail Maps]\n---\n"
                  "- Trail Maps downloads new labels automatically. [[Route Manual|src]]\n"
                  "- Trail Maps stores the height of downloads. [[Route Manual|src]]\n"
                  "- Open Tools → Download maps to save a region. [[Route Manual|src]]\n")
        self.note("raw/learning/Route Manual.md", "Trail Maps downloads new labels automatically.\n"
                  "Trail Maps stores the height of downloads.\nOpen Tools → Download maps to save a region.\n")
        answer = self.query("brief", "Where is Download maps in Trail Notes?")["pages"][0]["claims"][0]
        self.assertIn("Open Tools", answer["text"])
        self.assertEqual(answer["sources"][0]["line"], 3)

    def test_prefer_anchored_topic_to_scattered_keyword_hits(self):
        self.note(OTHER, "How can I update the policy?\nRenewal dates are in January.\n"
                         "Cedar has several varieties.\nThe manual has an appendix.\n" * 5)
        self.note("wiki/learning/concepts/Cedar Manual.md", "Cedar manual renewal is automatic.\n" +
                  "General reference documentation.\n" * 60)
        hits = self.query("search", "How can I find the Cedar manual renewal policy?")
        self.assertEqual(hits[0]["title"], "Cedar Manual")
        self.assertFalse(hits[0]["weak"])

    def test_conversational_name_lookup_beats_a_popular_cross_reference(self):
        self.note("wiki/learning/concepts/Ways to Pay.md",
                  "---\naliases: [Payment Routes]\n---\n"
                  "- Clients retry safely [[2026-09-20 Idempotency Article|src]].\n" +
                  "Other long reference material.\n" * 60)
        self.note(OTHER, "Ways to Pay and Payment Routes.\n" * 12)
        for name in ("Ways to Pay", "Payment Routes"):
            page = self.query("brief", "What do we know about " + name + "?")["pages"][0]
            self.assertEqual(Path(page["path"]).stem, "Ways to Pay")
            self.assertTrue(page["claims"])
        self.assertFalse(self.query("brief", "Payment Routes lunar mining")["pages"][0]["claims"])

    def test_a_named_subject_outranks_an_unrelated_cross_reference_with_equal_coverage(self):
        self.note("wiki/learning/concepts/Marigold.md",
                  "Marigold keeps three daily snapshots.\n" + "General notes.\n" * 70)
        self.note(OTHER, "See also Marigold.\n" + "How many daily snapshots does this keep?\n" * 10)
        hits = self.query("search", "How many daily snapshots does Marigold keep?")
        self.assertEqual(hits[0]["title"], "Marigold")

    def test_brief_does_not_infer_a_reverse_operation_from_scattered_terms(self):
        page = "wiki/learning/concepts/Atlas.md"
        source = "raw/learning/Formats.md"
        facts = ["Atlas exports GeoJSON files.", "Import routes from a backup.",
                 "Atlas uploads text reports.", "Download charts in PDF format."]
        self.note(source, "\n".join(facts))
        self.note(page, "\n".join("- " + f + " [[Formats|src]]" for f in facts))
        for q in ("Can Atlas import a GeoJSON file?", "Does Atlas upload PDF?", "Atlas geojson import",
                  "Can Atlas import GeoJSON routes?"):
            self.assertTrue(self.query("search", q)[0]["weak"], q)
            self.assertFalse(any(p["claims"] for p in self.query("brief", q)["pages"]), q)
        for q in ("Can Atlas export a GeoJSON file?", "Does Atlas download PDF?"):
            self.assertFalse(self.query("search", q)[0]["weak"], q)
            self.assertTrue(self.query("brief", q)["pages"][0]["claims"], q)
        self.note(page, "- Atlas exports GeoJSON files. [[Formats|src]]\n"
                        "- Atlas imports GeoJSON files. [[Formats|src]]\n")
        self.assertFalse(self.query("search", "Atlas geojson import")[0]["weak"])

    def test_export_needs_local_evidence_as_the_wiki_grows(self):
        page = "wiki/learning/concepts/Bindery.md"
        facts = ("- The design proof was a PDF. [[Press|src]]\n"
                 "- Bindery supports import and export. [[Press|src]]\n")
        self.note("raw/learning/Press.md", "The proof is a PDF.\nImport and export are enabled.\n")
        self.note(page, facts)
        queries = ("Can Bindery export as PDF?", "Bindery pdf export", "Can Bindery export reports to PDF?")
        for q in queries:
            self.assertTrue(self.query("search", q)[0]["weak"], q)
            result = self.query("brief", q)
            self.assertEqual(result["coverage"], "weak", q)
            self.assertFalse(any(p["claims"] for p in result["pages"]), q)
        # A different project and a filename cannot supply the missing relationship.
        self.note("raw/learning/PDF export.md", "Other printing notes.\n")
        self.note(OTHER, "- Other tools export PDF. See [[Bindery]]. [[Press|src]]\n")
        self.note(page, facts + "- Export reports to CSV. [[PDF export|src]]\n")
        result = self.query("brief", queries[0], "--limit", "1")
        self.assertEqual(result["pages"][0]["path"], page)
        self.assertFalse(result["pages"][0]["claims"])
        # Both an explicit limitation and a supported operation answer the question.
        for answer in ("Bindery cannot export reports as PDF.", "Reports can be exported to PDF."):
            self.note("raw/learning/Answer.md", answer + "\n")
            self.note(page, facts + "- " + answer + " [[Answer|src]]\n")
            for q in queries:
                self.assertFalse(self.query("search", q)[0]["weak"], q)
                claims = self.query("brief", q)["pages"][0]["claims"]
                self.assertEqual([c["sources"][0]["path"] for c in claims], ["raw/learning/Answer.md"], q)

    def test_transfer_target_stays_with_its_own_action_and_release(self):
        page = "wiki/learning/concepts/Harbor.md"
        self.note("raw/learning/Routes.md", "Harbor uploads maps as SVG.\n")
        self.note(page, "## v1.0\n- Harbor uploads maps as SVG. [[Routes|src]]\n"
                        "## v2.0\n- Upload maps as TIFF and download SVG. [[Routes|src]]\n"
                        "- SVG download and TIFF upload. [[Routes|src]]\n"
                        "- The proof is SVG and we upload maps. [[Routes|src]]\n"
                        "- The SVG proof is ready. Upload maps here. [[Routes|src]]\n"
                        "- ~~Upload maps as SVG.~~ [[Routes|src]]\n"
                        "~~~\nUpload maps as SVG.\n~~~\n")
        for q in ("Harbor v2.0 SVG upload", "Can Harbor v2.0 upload maps as svg?"):
            self.assertTrue(self.query("search", q)[0]["weak"], q)
            self.assertFalse(self.query("brief", q)["pages"][0]["claims"], q)
        for q in ("Harbor v1.0 SVG upload", "Can Harbor v2.0 upload maps as TIFF?", "Harbor v2.0 SVG download"):
            self.assertFalse(self.query("search", q)[0]["weak"], q)
            self.assertTrue(self.query("brief", q)["pages"][0]["claims"], q)

    def test_transfer_paraphrases_headings_lists_and_open_questions(self):
        page = "wiki/learning/concepts/Bindery.md"
        self.note("raw/learning/Formats.md", "Charts can be exported to EPS.\nImport AI and DXF.\n")
        self.note(page, "## v3.1\n### Export formats\n- Charts can be exported to EPS. [[Formats|src]]\n"
                        "- Import AI and DXF. [[Formats|src]]\n"
                        "### Downloads\n- TIFF is available. [[Formats|src]]\n")
        for q, expected in (("What export formats does Bindery v3.1 provide?", "EPS"),
                            ("Does Bindery support exporting EPS?", "EPS"),
                            ("Bindery EPS export", "EPS"), ("Bindery DXF import", "DXF"),
                            ("Can Bindery download TIFF?", "TIFF")):
            self.assertFalse(self.query("search", q)[0]["weak"], q)
            result = self.query("brief", q)
            self.assertTrue(result["pages"][0]["claims"], q)
            self.assertIn(expected, result["pages"][0]["claims"][0]["text"], q)

    def test_transfer_can_span_a_condition_or_share_an_object(self):
        self.note("wiki/learning/concepts/Atlas.md",
                  "- If a download fails, the cache is cleared. [[Storage|src]]\n"
                  "- Atlas can import and export GPX. [[Storage|src]]\n")
        self.note("raw/learning/Storage.md", "Clear the cache on download failure.\nImport and export GPX.\n")
        for q in ("Atlas download cache", "Atlas GPX import", "Atlas GPX export"):
            self.assertFalse(self.query("search", q)[0]["weak"], q)
            self.assertTrue(self.query("brief", q)["pages"][0]["claims"], q)

    def test_brief_spends_second_slot_on_new_detail_over_repeating_one_source_line(self):
        self.note("wiki/learning/concepts/Bindery.md",
                  "- Preserve the approved proof. [[Printing|src]]\n"
                  "- Alignment is checked before printing. [[Printing|src]]\n"
                  '> "Alignment is checked before printing." [[Printing|src]]\n')
        self.note("raw/learning/Printing.md", "Keep the approved proof.\n"
                  "Alignment is checked before printing.\n")
        answers = self.query("brief", "What does Bindery preserve before printing?")["pages"][0]["claims"]
        self.assertEqual({r["line"] for a in answers for r in a["sources"]}, {1, 2})
        self.assertTrue(any("approved proof" in a["text"] for a in answers))

    def test_brief_keeps_version_components_together_in_nested_sections(self):
        self.note("wiki/learning/concepts/Harbor.md",
                  "---\ntype: project\nsummary: Harbor 6.10 supports ice alerts.\n---\n"
                  "## Harbor 6.1 weather alerts\n### Defaults\n"
                  "- Flood alerts are enabled. [[Release log|src]]\n"
                  "## Harbor 6.10\n- Harbor 6.10 weather alerts default to ice. [[Release log|src]]\n"
                  "## Misc\n- In 1.6, weather alerts were disabled. [[Release log|src]]\n")
        self.note("raw/learning/Release log.md", "Harbor 6.10 weather alerts default to ice.\n"
                  "Harbor 6.1 flood alerts are enabled.\nIn 1.6, weather alerts were disabled.\n")
        result = self.query("brief", "What are the default weather alerts in Harbor 6.1?")
        page = result["pages"][0]
        self.assertNotIn("6.10", page["summary"])
        claim, = page["claims"]
        self.assertIn("Flood alerts", claim["text"])
        self.assertEqual(claim["sources"][0]["line"], 2)
        query = "Harbor 6.1 weather alerts"
        row = self.query("search", query)[0]
        self.assertFalse(row["weak"])
        self.assertNotIn("6.10", row["summary"])
        self.assertIn("Flood alerts", row["snippet"])
        self.assertNotIn("6.10", self.memex("search", query, "--limit", "1").stdout)
        # The correct digits in another order, a citation name or a different patch do not suffice.
        for version in ("6.0", "6.1.3", "10.6"):
            query = f"Harbor {version} weather alerts"
            self.assertFalse(any(p["claims"] for p in self.query("brief", query)["pages"]))
            self.assertTrue(self.query("search", query)[0]["weak"])
            self.assertEqual(self.query("search", query)[0]["snippet"], "")

    def test_release_number_is_not_a_decimal_or_fenced_example(self):
        from retrieval import requested_versions
        self.assertFalse(requested_versions("Was it 1.2 km?", []))
        self.assertFalse(requested_versions("Ping 127.0.0.1.", []))
        self.note("wiki/learning/concepts/Stillwater.md",
                  "## Release notes\n- In 2.5, sand is the default. [[White Paper|src]]\n"
                  "~~~md\n## 2.6\n- In 2.6 clay is the default.\n~~~\n"
                  "- ~~2.6 was released~~, corrected in [[White Paper|src]].\n")
        self.note("raw/learning/White Paper.md", "2.5 defaults to sand.\n")
        self.assertTrue(self.query("search", "Stillwater 2.6 default")[0]["weak"])
        self.assertFalse(any(p["claims"] for p in self.query("brief", "Stillwater 2.6 default")["pages"]))

    def test_struck_status_does_not_hide_separately_cited_current_evidence(self):
        self.note("wiki/learning/concepts/Bramble.md",
                  "## Bramble 4.3 colours\n"
                  "- It was ~~unavailable~~ as corrected ([[Status|src]]). "
                  "Five new swatches replaced the previous set, including teal. ([[Palette|src]])\n"
                  "- ~~Obsolete~~ violet. [[Status|src]]\n"
                  "- ~~Old state~~ ([[Status|src]]). Unsupported teal fact.\n"
                  "- Bramble 4.3 shipped on Friday. [[Status|src]]\n"
                  "## Deployment\n- Bramble 4.3 shipped on Friday. [[Status|src]]\n"
                  "## Bramble 4.2\n- The old colours were ochre and slate. [[Old Palette|src]]\n")
        self.note("raw/learning/Status.md", "Obsolete violet status. Unavailable.\n")
        self.note("raw/learning/Palette.md", "Five colours shipped including teal.\n")
        self.note("raw/learning/Old Palette.md", "Old colours were ochre and slate.\n")
        page = self.query("brief", "Which colours were added in Bramble 4.3?")["pages"][0]
        claim, = page["claims"]
        self.assertEqual(claim["line"], 2)
        self.assertIn("teal", claim["text"])
        self.assertNotIn("unavailable", claim["text"])
        self.assertEqual([ref["target"] for ref in claim["sources"]], ["Palette"])

    def test_version_cannot_be_supported_just_by_the_name_of_a_citation(self):
        self.note("wiki/learning/concepts/Cobble.md", "- Cobble supports invoices. [[Manual 3.2.1|src]]\n")
        self.note("raw/learning/Manual 3.2.1.md", "Cobble supports invoices.\n")
        self.assertFalse(any(p["claims"] for p in self.query("brief", "Cobble v3.2.1 invoices")["pages"]))

    def test_version_specific_statements_share_a_line_but_not_sources(self):
        self.note("wiki/learning/concepts/Fable.md",
                  "- Fable 3.3 uses a blue icon. ([[Blue|src]]). Fable 3.2 has a red icon. ([[Red|src]]).\n")
        self.note("raw/learning/Blue.md", "A blue icon ships on Fable 3.3.\n")
        self.note("raw/learning/Red.md", "A red icon shipped in Fable 3.2.\n")
        for version, name, wrong in [("3.2", "Red", "blue"), ("3.3", "Blue", "red")]:
            query = f"Fable {version} icon"
            claim, = self.query("brief", query)["pages"][0]["claims"]
            self.assertEqual([s["target"] for s in claim["sources"]], [name])
            self.assertIn(name.lower(), claim["text"])
            self.assertNotIn(wrong, self.query("search", query)[0]["snippet"])

    def test_quantity_questions_surface_measurements_and_matching_source_lines(self):
        self.note("wiki/learning/concepts/Pine Creek.md",
                  "---\nsummary: The flood gauge peaked at 1,540 millimetres.\n---\n"
                  "- Pine Creek gauge height was recorded on 2026-10-07. [[Gauge Report|src]]\n"
                  "- Pine Creek gauge height uses calibration v2.0.1. [[Gauge Report|src]]\n"
                  "- The gauge climbed to 1,540 millimetres. A technician checked and calibrated it. [[Gauge Report|src]]\n")
        self.note("raw/learning/Gauge Report.md", "Pine Creek gauge height uses calibration v2.0.1.\n"
                  "A technician checked and calibrated the gauge at Pine Creek.\n"
                  "The gauge climbed to 1540 millimetres near dawn.\n")
        page = self.query("brief", "How high was the Pine Creek gauge?")["pages"][0]
        self.assertTrue(any("1540" in r.get("text", "") for c in page["claims"] for r in c["sources"]))

    def test_definition_question_ranks_the_matching_clause_in_the_original(self):
        self.note("wiki/learning/concepts/Trail Racing.md",
                  "- A lap is one circuit. A marshal records the runner's finish and checkpoint times. [[Rules|src]]\n")
        self.note("raw/learning/Rules.md", "One circuit constitutes a lap.\n"
                  "A marshal records each runner's lap finish and checkpoint times.\n")
        claim = self.query("brief", "What is a lap in Trail Racing?")["pages"][0]["claims"][0]
        self.assertEqual(claim["sources"][0]["line"], 1)

    def test_quantity_in_a_code_snapshot_can_support_a_spelled_out_limit(self):
        self.note("wiki/learning/concepts/Marigold.md",
                  "- Marigold saves daily images. It keeps twelve daily snapshots. [[Marigold Settings|src]]\n")
        self.note("raw/learning/Marigold Settings.md",
                  "Marigold saves daily images as snapshots on the local disk.\nconst keepDaily = 12;\n")
        claim = self.query("brief", "How many daily images does Marigold keep?")["pages"][0]["claims"][0]
        self.assertIn("keepDaily = 12", claim["sources"][0]["text"])

    def test_source_excerpt_prefers_the_requested_operation_to_package_metadata(self):
        self.note("wiki/learning/concepts/Road Scout.md",
                  "- Road Scout 3.0 supports pinning a route. Background refresh is disabled. [[Scout Docs|src]]\n")
        self.note("raw/learning/Scout Docs.md",
                  "$ rg 'background refresh' /road-scout/3.0/manual\nPin the desired route before starting.\n")
        claim = self.query("brief", "What can Road Scout 3.0 pin?")["pages"][0]["claims"][0]
        self.assertEqual(claim["sources"][0]["line"], 2)

    def test_source_does_not_get_extra_credit_for_link_destinations_or_commands(self):
        self.note("wiki/learning/concepts/River Runner.md",
                  "- River Runner supports tide alerts, launch warnings and channel logs. [[Runner Notes|src]]\n")
        self.note("raw/learning/Runner Notes.md",
                  "See [the changes](https://example.org/river-runner-tide-alerts-launch-warnings-channel-logs).\n"
                  "$ git grep -n 'tide alerts|launch warnings|channel logs' docs\n"
                  "Tide alerts are opt-in on new installations.\n")
        claim = self.query("brief", "River Runner tide alerts")["pages"][0]["claims"][0]
        self.assertEqual(claim["sources"][0]["line"], 3)

    def test_versioned_source_prefers_the_requested_property_over_the_product_name(self):
        self.note("wiki/learning/concepts/Trail Atlas.md",
                  "- Trail Atlas 3.1 includes a local renderer, layer filters and CSV export. [[Atlas Code|src]]\n")
        self.note("raw/learning/Atlas Code.md", "Trail Atlas handles layer filters and CSV export.\n"
                  "Renderer docs mention Trail Atlas and multiple filters for CSV data.\n"
                  "const renderer = createRenderer(local); renderer.start();\n")
        claim = self.query("brief", "What kind of renderer does Trail Atlas 3.1 use?")["pages"][0]["claims"][0]
        self.assertEqual(claim["sources"][0]["line"], 3)

    def test_evidence_ignores_terms_from_markdown_destinations(self):
        from evaluation import contains_evidence
        claim = {"text": "[Manual](https://example.com/guide/fresh-install)",
                 "sources": [{"line": 1, "text": "See [setup](notes/fresh-install)."}]}
        self.assertFalse(contains_evidence(claim, "fresh install"))
        self.assertTrue(contains_evidence(claim, "setup", source_only=True))

    def test_excerpt_shows_matching_terms_together_after_an_incidental_mention(self):
        import brief
        line = "build number 2. " + ("routine checks. " * 30) + "Camera delivery over wireless networks remains unverified."
        shown = brief.excerpt(line, size=120, focus={"2", "delivery", "wireless"})
        self.assertIn("unverified", shown)
        self.assertLessEqual(len(shown), 120)

    def test_search_distinguishes_recovery_features_incidents_and_policies(self):
        from retrieval import intent
        self.assertEqual(intent("Show draft recovery"), "")
        self.assertEqual(intent("Which service failed during recovery?"), "incident")
        self.assertEqual(intent("Was the relay offline during recovery?"), "incident")
        self.assertEqual(intent("Which model did we ship?"), "history")
        self.assertEqual(intent("How long should we keep the backups?"), "decision")
        self.assertEqual(intent("How should I recover a backup?"), "playbook")
        self.assertEqual(intent("Tests should finish in a minute."), "")

    def test_timeline_does_not_change_current_scores_previews_vectors_or_citations(self):
        from recall import prompt_matches
        from retrieval import docs
        from vectors import page_text

        page = "wiki/learning/concepts/Sparrow.md"
        before = "## Introduction\nA flight log.\n"
        after = "## Options\n- Sparrow retains offline maps. [[Flight|src]]\n"
        self.note(page, before + after)
        self.note("raw/learning/Flight.md", "Sparrow retains offline maps.\n")
        self.note(OTHER, "Offline maps also work here.\n")
        query = "How does Sparrow retain offline maps?"

        def results():
            rows = self.query("search", query, "--engine", "keyword")
            doc = next(d for d in docs(self.V, "wiki") if d["path"] == page)
            return [(r["path"], r["score"], r["snippet"]) for r in rows], page_text(doc, "local")

        expected = results()
        timeline = ("## Timeline\n### Earlier builds\nHow does Sparrow retain offline maps? Obsolete.\n"
                    "## Timeline\nA retired sandstone export.\n")
        self.note(page, before + timeline + after)
        self.assertEqual(results(), expected)
        claim = self.query("brief", query)["pages"][0]["claims"][0]
        self.assertEqual(claim["line"], 9)
        self.assertIn("retains offline maps", claim["text"])
        self.assertFalse(self.query("search", "sandstone", "--engine", "keyword"))
        self.assertFalse(prompt_matches(self.V, "retired sandstone export"))
        self.assertEqual(self.query("search", "sandstone timeline")[0]["path"], page)
        self.assertIn("sandstone", self.memex("read", "Sparrow").stdout)
        self.note(page, "~~~\n## Timeline\n~~~\nA sandstone drawing.\n")
        self.assertEqual(self.query("search", "sandstone")[0]["path"], page)
        self.note(RAW, "## Timeline\nchrysanthemum\n")
        self.assertEqual(self.query("search", "chrysanthemum", "--in", "raw")[0]["path"], RAW)

    def test_question_framing_does_not_vote_or_filter_out_a_subject(self):
        from retrieval import search, weak
        self.note(OTHER, "How does the spindle operate? " * 4)
        self.note(PAGE, "Spindle operation. The spindle can operate here.\n")

        def ranking(query):
            return [(r["title"], r["score"]) for r in self.query("search", query, "--engine", "keyword")]

        expected = ranking("spindle operate")
        self.assertEqual(len(expected), 2)
        for q in ("How does the spindle operate?", "Can a spindle operate?", "Where did the spindle operate?"):
            self.assertEqual(ranking(q), expected, q)
        # Framing around a question changes neither the ranking nor the warning on the page it finds.
        q = "how does the spindle operate"
        warned = self.query("search", q, "--engine", "keyword")[0]["weak"]
        for form in ("can you tell me {}", "{} according to my notes", "what do we know about {}", "{}?",
                     "hey, {} please"):
            hits = self.query("search", form.format(q), "--engine", "keyword")
            self.assertEqual([(r["title"], r["score"]) for r in hits], expected, form)
            # No page has "according" or "notes": keyword search can't rule out a missing subject, so it warns.
            self.assertEqual(hits[0]["weak"], warned or "notes" in form, form)
        # Once another page uses those words, they are wording, and the page that answers is not flagged.
        self.note("wiki/learning/concepts/Minutes.md", "Notes, according to the agenda.\n" + "Other business.\n" * 40)
        framed = f"{q} according to my notes"
        hits = self.query("search", framed, "--engine", "keyword")
        self.assertEqual((hits[0]["title"], hits[0]["weak"]), (expected[0][0], warned))
        # Choosing pages keeps the strict test; only the warning shown to the reader reads those words as wording.
        terms, found, _, _ = search(self.V, framed, engine="keyword")
        self.assertEqual((weak(terms, found, framed), weak(terms, found, framed, warning=True)), (True, warned))
        self.note(PAGE, "---\naliases: [How Does, How Does the Spindle Operate]\n---\nNothing else.\n")
        self.assertEqual(ranking("How does")[0][0], "Idempotency Keys")
        self.assertEqual(ranking("How does the spindle operate?")[0][0], "Idempotency Keys")

    def test_unseen_terms_count_inflections_as_seen(self):
        from retrieval import unseen_terms, words
        page = {"fields": {"title": [], "aliases": [], "summary": [], "headings": [], "body": words("We sync notes.")}}
        self.assertEqual(unseen_terms(words("the syncing of notes sentinel"), [page]), ["sentinel"])

    def test_tool_name_is_dropped_only_where_it_addresses_the_store(self):
        from retrieval import unaddressed
        for asked, meant in (("check memex: when does the spindle operate", "check : when does the spindle operate"),
                             ("memex, when does the spindle operate", "when does the spindle operate"),
                             ("spindle hours (from my memex notes)", "spindle hours (from my  notes)"),
                             ("what does memex say about spindles", "what does  say about spindles")):
            self.assertEqual(unaddressed(asked), meant)
        # Later in a sentence, in a path, before a content word or with nothing specific left, it is the subject.
        for kept in ("should spindle notes added to Memex skip the inbox", "edit ~/Projects/memex/tools", "memex.py fails",
                     "how does memex hybrid search work", "Memex's ranking", "tell me about memex", "check memex", "memex"):
            self.assertEqual(unaddressed(kept), kept)

    def test_naming_the_tool_keeps_the_question_on_its_subject(self):
        from recall import prompt_matches
        self.note("wiki/learning/concepts/Memex.md", "- Memex search ranks notes by keywords. [[Memex Notes|src]]\n"
                  "- Memex recall says when a page such as the spindle matches. [[Memex Notes|src]]\n")
        self.note("raw/learning/Memex Notes.md", "Memex search ranks notes by keywords.\n")
        self.note("wiki/learning/concepts/Spindle.md", "- The spindle operates at night. [[Spindle Log|src]]\n")
        self.note("raw/learning/Spindle Log.md", "The spindle operates at night.\n")
        for q in ("check memex: when does the spindle operate", "what does memex say about when the spindle operates"):
            hit = self.query("search", q, "--engine", "keyword")[0]
            self.assertEqual((hit["title"], hit["weak"]), ("Spindle", False), q)
            page = self.query("brief", q)["pages"][0]
            self.assertEqual((Path(page["path"]).stem, bool(page["claims"])), ("Spindle", True), q)
        self.assertEqual([d["title"] for d in prompt_matches(self.V, "Ask Memex: when does the spindle operate")],
                         ["Spindle"])
        # A question about the tool itself still finds its page.
        self.assertEqual(self.query("search", "how does memex search rank notes", "--engine", "keyword")[0]["title"],
                         "Memex")

    def test_words_other_pages_use_keep_claims_but_do_not_choose_pages(self):
        self.note("wiki/learning/concepts/Spindle.md", "- The spindle operates at night. [[Spindle Log|src]]\n")
        self.note("raw/learning/Spindle Log.md", "The spindle operates at night.\n")
        q = "when does the spindle operate according to my notes"
        self.assertFalse(any(p["claims"] for p in self.query("brief", q)["pages"]))  # no page has "according"
        self.note("wiki/learning/concepts/Minutes.md", "Notes, according to the agenda.\n" + "Other business.\n" * 40)
        page = self.query("brief", q)["pages"][0]
        self.assertEqual((Path(page["path"]).stem, bool(page["claims"])), ("Spindle", True))
        # Choosing pages keeps the two-thirds test: a page the question names but that shares two of six words
        # doesn't become the subject and push out the page that has every word, nor fill a spare slot.
        self.note("wiki/learning/concepts/Usage Log.md", "- Agent dispatch hooks record route ids. [[Usage Src|src]]\n")
        self.note("raw/learning/Usage Src.md", "Agent dispatch hooks record route ids.\n")
        self.note("wiki/learning/concepts/Agent Route.md", "- The agent route is a table. [[Route Src|src]]\n")
        self.note("raw/learning/Route Src.md", "The agent route is a table.\n")
        pages = self.query("brief", "agent route dispatch hooks record ids")["pages"]
        self.assertEqual([(Path(p["path"]).stem, bool(p["claims"])) for p in pages], [("Usage Log", True)])

    def test_relaxed_claims_never_drop_a_page_the_strict_test_lists(self):
        # Every word is on some page, so a page short of two thirds gets claims; here none of them names the
        # subject the question names, so the page stays listed as weak instead of dropping out.
        self.note("wiki/learning/concepts/Ledger.md", "Check the ledger weekly.\n")
        self.note("wiki/learning/concepts/Night Shift.md", "- The spindle operates at night. [[Spindle Log|src]]\n")
        self.note("raw/learning/Spindle Log.md", "The spindle operates at night.\n")
        pages = self.query("brief", "check the ledger: when do spindles operate")["pages"]
        self.assertIn(("Night Shift", False), [(Path(p["path"]).stem, bool(p["claims"])) for p in pages])

    def test_focused_search_keeps_strong_partial_titles_and_drops_stray_words(self):
        self.note("wiki/learning/concepts/Copper Lake.md", "Copper Lake walking trails.\n" * 3)
        self.note(OTHER, "Copper Lake walking trails tomorrow.\n" + "Background information.\n" * 80)
        self.note(PAGE, "Walking only.\n")
        hits = self.query("search", "Where are Copper Lake walking trails tomorrow?", "--engine", "keyword")
        self.assertEqual([row["title"] for row in hits], ["Copper Lake", "Retry Storms"])

    def test_search_expands_full_question_without_losing_exact_aliases(self):
        self.note(OTHER, "How does the repair journal work?\n")
        self.note("wiki/learning/concepts/Repair Journal.md", "Repair journal work instructions.\n")
        hits = self.query("search", "How does the repair journal work?")
        self.assertIn("Repair Journal", [r["title"] for r in hits])
        self.assertEqual(self.query("search", "Idempotency Key")[0]["title"], "Idempotency Keys")

    def test_literal_error_phrases_keep_negation(self):
        for folder in ("raw", "wiki"):
            fault = f"{folder}/learning/Fault.md"
            self.note(fault, "The device was not found in the store.\n")
            self.note(f"{folder}/learning/Success.md", "Found found found.\n")
            hits = self.query("search", "not found", "--in", folder, "--engine", "keyword")
            self.assertEqual([hit["path"] for hit in hits], [fault])

    def test_introductory_requests_preserve_the_name_and_any_requested_detail(self):
        self.note("wiki/learning/concepts/Day Tours.md",
                  "---\naliases: [Ways to Travel]\n---\n"
                  "- Participants travel by rail. [[Tours|src]]\n")
        self.note("raw/learning/Tours.md", "Participants travel by rail.\n")
        self.note(OTHER, "Could you remind me of the ways to travel on day tours?\n" * 12)
        for q in ("Would you remind me of Day Tours?", "Please give me an overview of Ways to Travel.",
                  "Catch me up on Day Tours", "What do you remember about Ways to Travel?",
                  "Ways to Travel — do we have any notes?", "Can you explain Day Tours to us?",
                  "Have we documented anything about Day Tours?"):
            hits = self.query("search", q)
            self.assertEqual(hits[0]["title"], "Day Tours", q)
            self.assertFalse(hits[0]["weak"], q)
            page = self.query("brief", q)["pages"][0]
            self.assertEqual(Path(page["path"]).stem, "Day Tours")
            self.assertTrue(page["claims"], q)
        for q in ("Could you remind me about Day Tours helicopters?",
                  "What do you remember about Day Tours with airships?"):
            self.assertFalse(any(p["claims"] for p in self.query("brief", q)["pages"]), q)

    def test_unavailable_integration_stays_weak_when_no_name_wins(self):
        self.note(OTHER, "- Archive monthly reports and compress old reports. [[Manual|src]]\n")
        self.note("raw/learning/Manual.md", "Archive monthly reports.\n")
        q = "Can I archive monthly reports with rsync?"
        self.assertTrue(self.query("search", q)[0]["weak"])
        self.assertFalse(any(p["claims"] for p in self.query("brief", q)["pages"]))

    def test_unreviewed_capture_cannot_qualify_a_wiki_hit(self):
        self.note(OTHER, "- Archive monthly reports and compress old reports. [[Manual|src]]\n")
        self.note("raw/learning/Manual.md", "Archive monthly reports.\n")
        q = "Can I archive monthly reports with rsync?"
        self.assertTrue(self.query("search", q, "--engine", "keyword")[0]["weak"])
        self.note("inbox/Backup idea.md", "Consider rsync for remote backups.\n")
        hits = self.query("search", q, "--engine", "keyword")
        self.assertEqual(hits[0]["path"], OTHER)
        self.assertTrue(hits[0]["weak"])
        self.assertFalse(any(p["claims"] for p in self.query("brief", q)["pages"]))
        capture = self.query("search", "rsync", "--in", "inbox")[0]
        self.assertTrue(capture["inbox"])
        self.assertFalse(capture["weak"])

    def test_greetings_and_politeness_do_not_change_the_subject_or_hide_an_unsupported_detail(self):
        self.note("wiki/learning/concepts/Beacon.md",
                  "- Beacon sends daily reports through email. [[Beacon Docs|src]]\n")
        self.note("raw/learning/Beacon Docs.md", "Beacon sends daily reports through email.\n")
        self.note(OTHER, "An example of an unrelated project using Matrix and Signal.\n")
        for q in ("How does Beacon send reports?", "Hi, how does Beacon send reports please?",
                  "Hello! How does Beacon send reports?"):
            self.assertFalse(self.query("search", q)[0]["weak"], q)
            self.assertTrue(self.query("brief", q)["pages"][0]["claims"], q)
        for q in ("What are the matrix reports in beacon?", "Does Beacon send daily reports to Signal please?",
                  "Does Beacon send daily reports from Signal please?"):
            self.assertTrue(self.query("search", q)[0]["weak"], q)
            self.assertFalse(any(p["claims"] for p in self.query("brief", q)["pages"]), q)

    def test_visible_detail_is_required_on_a_named_page(self):
        path = "wiki/learning/concepts/Juniper.md"
        self.note("raw/learning/Encryption.md", "Juniper rotates logs.\n")
        for extra in ("", "## Sources\nEncryption\n", "~~Encryption.~~\n", "[Manual](docs/encryption)\n",
                      "~~~\nEncryption\n~~~\n"):
            self.note(path, "- Juniper rotates logs. [[Encryption|src]]\n" + extra)
            self.assertTrue(self.query("search", "Juniper encryption")[0]["weak"], extra)
            self.assertFalse(self.query("brief", "Juniper encryption")["pages"][0]["claims"], extra)
        self.note(path, "- Juniper supports [[Topic|encryption]]. [[Encryption|src]]\n")
        self.assertFalse(self.query("search", "Juniper encryption")[0]["weak"])
        self.assertTrue(self.query("brief", "Juniper encryption")["pages"][0]["claims"])

    def test_cited_inflection_supports_a_detail_without_inventing_a_literal_hit(self):
        self.note("wiki/learning/concepts/Juniper.md",
                  "- Rotating logs every night keeps storage bounded. [[Maintenance|src]]\n")
        self.note("raw/learning/Maintenance.md", "Rotating logs every night keeps storage bounded.\n")
        for q in ("Juniper rotate", "What does Juniper rotate?"):
            result = self.query("brief", q)
            self.assertEqual(result["coverage"], "partial")
            page = result["pages"][0]
            self.assertEqual((page["matched"], page["asked"]), (1, 2))
            self.assertEqual(page["claims"][0]["sources"][0]["line"], 1)
            self.assertFalse(self.query("search", q)[0]["weak"])

    def test_short_verbs_keep_their_final_e_before_past_tense_d(self):
        self.note("wiki/learning/concepts/Pottery.md", "- A ruler was used to size each tile. "
                  "The team aged the clay indoors. [[Workshop|src]]\n")
        self.note("raw/learning/Workshop.md", "The team aged the clay indoors.\n")
        q = "Where did the team choose to age the clay?"
        self.assertFalse(self.query("search", q)[0]["weak"])
        self.assertTrue(self.query("brief", q)["pages"][0]["claims"])
        other = q.replace("to age", "to air")
        self.assertTrue(self.query("search", other)[0]["weak"])
        self.assertFalse(any(p["claims"] for p in self.query("brief", other)["pages"]))

    def test_a_shared_noun_cannot_join_different_objects_across_citations(self):
        self.note(OTHER, "- Bakers aged the brown flour for four weeks. [[Lab|src]]\n"
                         "- The white flour was sold yesterday. [[Orders|src]]\n")
        self.note("raw/learning/Lab.md", "Bakers aged the brown flour for four weeks.\n")
        self.note("raw/learning/Orders.md", "The white flour was sold yesterday.\n")
        for kind, missing in (("brown", False), ("white", True)):
            q = f"How long did the bakers choose to age the {kind} flour?"
            self.assertEqual(self.query("search", q)[0]["weak"], missing, q)
            self.assertEqual(any(p["claims"] for p in self.query("brief", q)["pages"]), not missing, q)
        self.note(OTHER, "- Bakers aged the brown flour for four weeks. [[Lab|src]]\n"
                         "- Bakers aged the white flour for seven weeks. [[Orders|src]]\n")
        self.note("raw/learning/Orders.md", "Bakers aged the white flour for seven weeks.\n")
        self.assertFalse(self.query("search", q)[0]["weak"])
        self.assertIn("seven", self.query("brief", q)["pages"][0]["claims"][0]["text"])

    def test_partial_source_can_repeat_a_distinctive_answer_phrase(self):
        q = "Where do snow geese nest during the warmer months of the breeding season?"
        self.note(OTHER, "- Snow geese nest on rocky islands close to the coast. [[Bird Census|src]]\n")
        self.note("raw/learning/Bird Census.md", "The birds nest on rocky islands every spring.\n")
        result = self.query("brief", q)
        self.assertEqual(result["coverage"], "partial")
        self.assertIn("rocky islands", result["pages"][0]["claims"][0]["sources"][0]["text"])
        self.note("raw/learning/Bird Census.md", "They nest nearby. Rocky islands appear on this map.\n")
        self.assertFalse(self.query("brief", q)["pages"][0]["claims"])

    def test_a_hidden_modifier_does_not_qualify_an_otherwise_strong_match(self):
        self.note("wiki/learning/concepts/Farm Shop.md",
                  "- The Farm Shop fills local orders at noon. [[International orders|src]]\n")
        self.note("raw/learning/International orders.md", "The Farm Shop fills local orders at noon.\n")
        for subject in ("the Farm Shop", "they"):
            for modifier, missing in (("local", False), ("international", True)):
                q = f"When do {subject} fill {modifier} orders?"
                self.assertEqual(self.query("search", q)[0]["weak"], missing, q)
                self.assertEqual(any(p["claims"] for p in self.query("brief", q)["pages"]), not missing, q)

    def test_a_hidden_detail_cannot_veto_another_pages_direct_evidence(self):
        page = "wiki/learning/concepts/Nimbus.md"
        self.note(page, "- Rotation is green. [[Fuchsia|src]]\n## Timeline\nFuchsia joined in August.\n")
        self.note(OTHER, "- Nimbus supports Fuchsia today. [[Proof|src]]\n")
        self.note("raw/learning/Proof.md", "Nimbus supports Fuchsia today.\n")
        q = "Does Nimbus support Fuchsia?"
        self.assertFalse(self.query("search", q)[0]["weak"])
        pages = self.query("brief", q)["pages"]
        self.assertEqual([p["path"] for p in pages if p["claims"]], [OTHER])
        self.assertFalse(self.query("search", "Nimbus timeline")[0]["weak"])

    def test_an_unrelated_page_cannot_win_by_hiding_a_detail_in_its_filename(self):
        page = "wiki/learning/concepts/Glider.md"
        self.note(page, "- Glider uses linen for the canopy. [[Textiles|src]]\n")
        self.note("raw/learning/Textiles.md", "Glider uses linen for the canopy.\n")
        self.note(OTHER, "- Fabric scraps are kept in boxes. [[Glider canopy|src]]\n")
        self.note("raw/learning/Glider canopy.md", "Fabric scraps are kept in boxes.\n")
        q = "What fabric does Glider use for the canopy?"
        result = self.query("brief", q, "--limit", "1")
        self.assertEqual(result["pages"][0]["path"], page)
        self.assertIn("linen", result["pages"][0]["claims"][0]["text"])

    def test_partial_passage_cannot_fill_missing_attributes_from_other_pages(self):
        self.note("wiki/learning/concepts/Maple.md",
                  "- Maple monitors forest soil moisture. [[Report|src]]\n")
        self.note("raw/learning/Report.md", "Maple monitors forest soil moisture.\n")
        self.note(OTHER, "The sensor measures salinity using radar.\n")
        for q in ("How should we check salinity when interpreting the latest forest soil moisture reading in Maple?",
                  "How should we check the forest soil moisture reading using radar?"):
            self.assertTrue(self.query("search", q)[0]["weak"], q)
            self.assertFalse(any(p["claims"] for p in self.query("brief", q)["pages"]), q)

    def test_two_cited_partial_matches_preserve_search_uncertainty(self):
        q = "Where do snow geese nest during the warmer months of the breeding season?"
        for title, place in (("Spring records", "cliffs"), ("Autumn records", "meadows")):
            sentence = f"Snow geese nest on the {place}."
            self.note(f"wiki/learning/concepts/{title}.md", f"- {sentence} [[{place}|src]]\n")
            self.note(f"raw/learning/{place}.md", sentence)
        self.assertTrue(self.query("search", q)[0]["weak"])
        self.assertEqual(sum(bool(p["claims"]) for p in self.query("brief", q)["pages"]), 2)

    def test_direct_cited_detail_can_outrank_a_named_page_matching_only_the_filename(self):
        self.note("wiki/learning/concepts/Sunbird.md",
                  "- Sunbird sells tickets. [[Sunbird overnight tickets|src]]\n" * 5)
        self.note(OTHER, "- Sunbird sells overnight tickets online. [[Order book|src]]\n" +
                  "Unrelated material.\n" * 60)
        self.note("raw/learning/Order book.md", "Sunbird sells overnight tickets online.\n")
        q = "Does Sunbird sell overnight tickets?"
        hit = self.query("search", q, "--engine", "keyword")[0]
        self.assertFalse(hit["weak"])
        self.assertEqual(hit["path"], OTHER)
        self.note(OTHER, "- Another company sells overnight tickets. [[Order book|src]]\n"
                         "- Sunbird sells day tickets. [[Order book|src]]\n" +
                         "Unrelated material.\n" * 60)
        self.assertTrue(self.query("search", q, "--engine", "keyword")[0]["weak"])

    def test_nearby_terms_in_a_cited_passage_must_survive_the_crop(self):
        page = "wiki/learning/concepts/Field Guide.md"
        q = "Where do snow geese nest during the warmer months of the breeding season?"
        self.note(page, "- Snow geese migrate. " + ("Other birds rest. " * 35) +
                  "Storks nest near the river. [[Field Report|src]]\n")
        self.note("raw/learning/Field Report.md", "Snow geese migrate. Storks nest near the river.\n")
        self.assertTrue(self.query("search", q)[0]["weak"])
        self.assertFalse(self.query("brief", q)["pages"][0]["claims"])

    def test_distinctive_phrase_inside_a_long_question_needs_corroboration(self):
        self.note(OTHER, "- Snow geese nest along the river. [[Field Report|src]]\n")
        self.note("raw/learning/Field Report.md", "Snow geese nest along the river.\n")
        q = "Where do snow geese nest during the warmer months of the breeding season?"
        self.assertFalse(self.query("search", q)[0]["weak"])
        claim = self.query("brief", q)["pages"][0]["claims"][0]
        self.assertIn("river", claim["sources"][0]["text"])
        for wrong in ("snow geese and swans", "snow mountain geese", "snow geese from Oslo"):
            gap = q.replace("snow geese", wrong)
            self.assertTrue(self.query("search", gap)[0]["weak"], gap)
            self.assertFalse(any(p["claims"] for p in self.query("brief", gap)["pages"]), gap)

    def test_cited_passage_can_ground_a_conversational_question(self):
        path = "wiki/learning/concepts/Field Guide.md"
        q = "What should we check first when deciding how best to protect the orchard from severe frost damage?"
        self.note(path, "- Protect orchards from frost damage with fleece. [[Plant Manual|src]]\n")
        self.note("raw/learning/Plant Manual.md", "Fleece protects orchards from frost damage.\n")
        self.assertFalse(self.query("search", q)[0]["weak"])
        result = self.query("brief", q)
        self.assertEqual(result["coverage"], "partial")
        self.assertEqual(result["pages"][0]["claims"][0]["sources"][0]["line"], 1)
        self.assertTrue(result["pages"][0]["warnings"])
        for qualifier in (" using sprinklers", " with Quartz", " in 2045", " with v8.4"):
            unsupported = q[:-1] + qualifier + "?"
            self.assertTrue(self.query("search", unsupported)[0]["weak"], qualifier)
            self.assertFalse(any(p["claims"] for p in self.query("brief", unsupported)["pages"]), qualifier)
        # Only prose on the cited statement can supply the overlap.
        for text in ("Protect orchards.\nAvoid frost damage.",
                     "Protect crops ([[Plant Manual|src]]). Orchards thrive ([[Plant Manual|src]]). "
                     "Frost damage is rare.",
                     "Use fleece. [[Protect orchards frost damage|src]]"):
            self.note(path, text + " [[Plant Manual|src]]\n")
            self.assertTrue(self.query("search", q)[0]["weak"], text)
            self.assertFalse(any(p["claims"] for p in self.query("brief", q)["pages"]), text)

    def test_recovered_passage_needs_a_matching_source_excerpt(self):
        self.note(OTHER, "- Protect orchards from frost damage with fleece. [[Plant Manual|src]]\n")
        q = "What should we check first when deciding how best to protect the orchard from severe frost damage?"
        for source in ("Only use fleece with gloves.", "Fleece can protect your hands."):
            self.note("raw/learning/Plant Manual.md", source)
            result = self.query("brief", q)
            self.assertEqual(result["coverage"], "weak")
            self.assertFalse(any(p["claims"] for p in result["pages"]))

    def test_a_named_project_is_not_evidence_for_an_absent_feature(self):
        page = "wiki/learning/concepts/Garden Atlas.md"
        self.note(page, "- Garden Atlas uses a color catalog for offline flower identification. "
                        "[[2026-09-20 Idempotency Article|src]]\n")
        for q in ("Garden Atlas irrigation", "Can I export the Garden Atlas catalog to TIFF?",
                  "Is there offline butterfly identification?"):
            self.assertTrue(self.query("search", q)[0]["weak"], q)
            self.assertFalse(any(p["claims"] for p in self.query("brief", q)["pages"]), q)
        self.assertFalse(self.query("search", "Garden Atlas catalog")[0]["weak"])
        self.assertTrue(self.query("brief", "Garden Atlas catalog")["pages"][0]["claims"])
        self.note(OTHER, "Garden Atlas irrigation report\n")
        hits = self.query("search", "Garden Atlas irrigation")
        self.assertEqual(hits[0]["path"], OTHER)
        self.assertEqual(hits[1]["path"], page)
        self.assertTrue(hits[1]["context_only"])
        self.assertTrue(hits[1]["weak"])

    def test_missing_formats_and_empty_followups_withhold_claims(self):
        self.note("wiki/learning/concepts/Garden Atlas.md", "- Garden Atlas can export the catalog to paper. "
                  "The last few changes passed all checks. [[Printer Settings|src]]\n")
        self.note("raw/learning/Printer Settings.md", "Garden Atlas can export the catalog to paper.\n")
        self.note("wiki/learning/sources/Camera Notes.md",
                  "---\ntype: source\n---\nCamera software exports to tiff.\n")
        self.note("wiki/learning/concepts/Museum Atlas.md", "Museum Atlas can export the catalog to svg.\n")
        for q in ("Can Garden Atlas export the catalog to tiff?", "Garden Atlas export as pdf",
                  "Can Garden Atlas export the catalog to svg?",
                  "Does Garden Atlas support wireless printing?",
                  "Have all the checks passed?", "<task-notification>Garden Atlas export</task-notification>"):
            self.assertTrue(self.query("search", q)[0]["weak"], q)
            self.assertFalse(any(p["claims"] for p in self.query("brief", q)["pages"]), q)
        for q in ("Can Garden Atlas export the catalog to paper?", "Will Garden Atlas export to paper?"):
            self.assertFalse(self.query("search", q)[0]["weak"], q)
            self.assertTrue(self.query("brief", q)["pages"][0]["claims"], q)

    def test_named_qualifiers_do_not_reject_incidental_language(self):
        self.note("wiki/learning/concepts/Signal Desk.md",
                  "- Signal Desk launches a client. It records a change log. [[Desk Notes|src]]\n")
        self.note("raw/learning/Desk Notes.md", "Signal Desk launches a client. It records a change log.\n")
        self.note(OTHER, "Nimbus client export and import settings.\n")
        for q in ("Can I launch a Nimbus client in Signal Desk?", "Can Signal Desk connect to nimbus?"):
            self.assertTrue(self.query("search", q)[0]["weak"])
            self.assertFalse(any(p["claims"] for p in self.query("brief", q)["pages"]))
        for q in ("Does Signal Desk launch along with a client?", "What is the point of a change log in Signal Desk?"):
            # The page and its cited passage can be relevant even when the
            # question contains extra connective words.
            self.assertFalse(self.query("search", q)[0]["weak"], q)
            self.assertTrue(self.query("brief", q)["pages"][0]["claims"], q)

    def test_grammar_does_not_invent_an_unknown_format_or_hide_one(self):
        from retrieval import focus_words, words
        self.assertEqual(focus_words(words("What's left when it doesn’t retry?")), ["left", "retry"])
        self.assertEqual(focus_words(words("Switch T and S")), ["switch", "t", "s"])
        self.note("wiki/learning/concepts/Beacon.md",
                  "- Beacon can export files directly from the archive. [[Handbook|src]]\n")
        self.note("raw/learning/Handbook.md", "Beacon can export files from the archive.\n")
        for q in ("Can Beacon export anything from the archive?", "Doesn’t Beacon export files?"):
            self.assertFalse(self.query("search", q)[0]["weak"], q)
            self.assertTrue(self.query("brief", q)["pages"][0]["claims"], q)
        for q in ("Can Beacon export anything from the archive to TIFF?", "Can Beacon export vector files?",
                  "Doesn't Beacon export files to Signal?"):
            self.assertTrue(self.query("search", q)[0]["weak"], q)
            self.assertFalse(any(p["claims"] for p in self.query("brief", q)["pages"]), q)

    def test_conditional_questions_preserve_titles_and_unsupported_details(self):
        self.note("wiki/learning/concepts/Atlas Viewer.md",
                  "- Atlas Viewer opens map files read-only. [[Viewer Guide|src]]\n")
        self.note("raw/learning/Viewer Guide.md", "Atlas Viewer opens map files read-only.\n")
        self.note(OTHER, "What happens if I try to edit map files?\n" * 6)
        self.note("wiki/learning/concepts/What Happens When It Rains.md", "A story.\n")
        title = "What Happens When It Rains"
        self.assertEqual(self.query("search", title)[0]["title"], title)
        for prefix in ("What happens if", "What will happen when", "Please, what would happen if"):
            ask = prefix + " I try to edit map files in Atlas Viewer?"
            page = self.query("brief", ask)["pages"][0]
            self.assertEqual(Path(page["path"]).stem, "Atlas Viewer", ask)
            self.assertIn("read-only", page["claims"][0]["text"])
            gap = prefix + " I export map files in Atlas Viewer to TIFF?"
            self.assertTrue(self.query("search", gap)[0]["weak"], gap)
            self.assertFalse(any(p["claims"] for p in self.query("brief", gap)["pages"]), gap)

    def test_replacement_sentence_in_a_dedicated_section_beats_an_old_cross_reference(self):
        self.note("wiki/learning/concepts/Lantern.md",
                  "- The first Lantern adapter used a cable to pair a mobile device with a speaker. [[V1|src]]\n"
                  "## Pair a mobile device\n"
                  "- ~~Only a cable works.~~ Press the pairing button on the device. [[V2|src]]\n"
                  "- ~~Only a cable works.~~ ([[V1|src]]) A button is unverified.\n"
                  "- ~~The adapter~~ has a pairing button. [[V1|src]]\n")
        self.note("raw/learning/V1.md", "Pair the mobile device with the speaker using a cable.\n")
        self.note("raw/learning/V2.md", "Press the pairing button on the device.\n")
        q = "How do I pair a mobile device with the Lantern speaker?"
        preview = self.query("search", q)[0]["snippet"]
        self.assertIn("pairing button", preview)
        self.assertNotIn("cable", preview)
        page = self.query("brief", q)["pages"][0]
        claim = page["claims"][0]
        self.assertEqual(claim["line"], 3)
        self.assertIn("pairing button", claim["text"])
        self.assertNotIn("cable", claim["text"])
        self.assertEqual([ref["target"] for ref in claim["sources"]], ["V2"])
        self.assertTrue(all(c["line"] in (1, 3) for c in page["claims"]))

    def test_preview_prefers_a_pair_of_details_in_prose_over_a_citation_filename(self):
        self.note("wiki/learning/concepts/Lagoon.md",
                  "- Lagoon status. [[How can I keep Lagoon parcel labels secure|src]]\n"
                  "- Print parcel labels using the offline template. [[Print settings|src]]\n")
        result = self.query("search", "How can I print Lagoon parcel labels?")
        self.assertIn("offline template", result[0]["snippet"])

    def test_secondary_claims_stay_on_topic_unless_comparing_projects(self):
        self.note("wiki/learning/concepts/Cloud Studio.md",
                  "- Cloud Studio supports scheduled exports. [[Cloud Handbook|src]]\n")
        self.note("raw/learning/Cloud Handbook.md", "Cloud Studio supports scheduled exports.\n")
        self.note("wiki/learning/concepts/Forest Studio.md",
                  "- Forest Studio disallows scheduled exports. [[Forest Handbook|src]]\n")
        self.note("raw/learning/Forest Handbook.md", "Forest Studio disallows scheduled exports.\n")
        solo = self.query("brief", "Does Cloud Studio support scheduled exports?")
        self.assertEqual([Path(p["path"]).stem for p in solo["pages"] if p["claims"]], ["Cloud Studio"])
        both = self.query("brief", "Cloud Studio vs Forest Studio scheduled exports")
        self.assertEqual({Path(p["path"]).stem for p in both["pages"] if p["claims"]},
                         {"Cloud Studio", "Forest Studio"})

    def test_partial_topic_can_match_a_specific_passage(self):
        self.note(OTHER, "A capacity suite tests the worker pool with retries and backoff "
                         "[[2026-09-20 Idempotency Article|src]]\n")
        question = "What is the difference between capacity and backoff tests?"
        page = self.query("brief", question)["pages"][0]
        self.assertEqual(page["path"], OTHER)
        self.assertTrue(page["claims"])

    def test_scattered_keywords_never_support_a_missing_answer(self):
        self.note(OTHER, "- A cluster of stars [[2026-09-20 Idempotency Article|src]]\n"
                         "- Android update [[2026-09-20 Idempotency Article|src]]\n"
                         "- New release [[2026-09-20 Idempotency Article|src]]\n")
        result = self.query("brief", "cluster Android release samovar")
        self.assertFalse(any(p["claims"] for p in result["pages"]))
        self.assertEqual(result["coverage"], "weak")
        self.assertIn("may not be in Memex", self.memex("search", "cluster Android release samovar").stdout)
        self.assertTrue(self.query("search", "cluster Android release")[0]["weak"])
        self.assertFalse(self.query("brief", "cluster Android release")["pages"][0]["claims"])

    def test_index_check_reports_drift_without_repair_or_embedding(self):
        index = "wiki/index.md"
        self.assertEqual(self.memex("index", "--check").returncode, 0)
        self.note(index, "preserve this edit\n")
        r = self.memex("index", "--check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("index check: index", r.stdout)
        self.assertEqual((self.V / index).read_text(), "preserve this edit\n")
        self.assertNotEqual(self.memex("index", "--check", "--vectors").returncode, 0)
        self.assertFalse((self.V / ".memex/vectors.json").exists())

    def test_review_handles_legacy_sources_and_blocks(self):
        self.note(OTHER, "---\nsources: [[2026-09-20 Idempotency Article], [2026-09-27]]\n---\n"
                  "- Retry safely [[2026-09-20 Idempotency Article#^safe|src]].\n")
        self.note(RAW, "Retry safely ^safe\nOutside.\n## Keys\nKeys.\n")
        self.assertEqual(self.query("review")["total"], 0)
        self.assertEqual(set(self.query("related", OTHER)["Cites"]), {JOURNAL, RAW})
        self.assertIn(OTHER, self.query("related", PAGE)["Cites the same sources"])
        self.assertNotIn("Outside", self.memex("read", RAW + "#^safe").stdout)
        ref = self.query("brief", "Retry Storms")["pages"][0]["claims"][0]["sources"][0]
        self.assertEqual(ref["line"], 1)

    def test_related_lists_the_newest_cited_sources_first(self):
        newer = "raw/learning/2026-10-02 Retry Budget.md"
        self.note(newer, "Budget retries.\n")
        self.note(OTHER, "- Retry safely [[2026-09-20 Idempotency Article|src]] [[2026-09-27|src]].\n"
                         "- Budget them [[2026-10-02 Retry Budget|src]].\n")
        self.assertEqual(self.query("related", OTHER)["Cites"], [newer, JOURNAL, RAW])

    def test_read_follows_brief_and_keeps_line_numbers(self):
        ref = self.query("brief", "Idempotency Keys")["pages"][0]["claims"][0]["sources"][0]
        r = self.memex("read", ref["path"], "--line", str(ref["line"]))
        self.assertIn(f"> {ref['line']}  {ref['text']}", r.stdout)
        self.assertNotEqual(self.memex("read", RAW, "--line", "10000").returncode, 0)
        self.assertNotEqual(self.memex("read", RAW + "#Keys", "--line", "1").returncode, 0)

    def test_conflicting_aliases_and_plain_links(self):
        self.note(OTHER, SEED[OTHER].replace("type: concept", "aliases: [Idempotency Key]\ntype: concept"))
        for cmd in ("read", "impact", "related", "basis"):
            self.assertIn("ambiguous", self.memex(cmd, "Idempotency Key").stderr)
        self.assertEqual(self.query("impact", PAGE)["total"], 0)
        self.assertEqual(self.query("related", PAGE)["Links here"], [OTHER])

    def test_raw_navigation_and_claim_with_linked_subject(self):
        self.note(JOURNAL, SEED[JOURNAL] + "[[Idempotency Keys]]\n")
        self.assertEqual(self.query("related", JOURNAL)["Links to"], [PAGE])
        self.assertEqual(self.query("impact", JOURNAL)["total"], 0)
        self.note(OTHER, "- [[Idempotency Keys|Idempotency]] supports retry safely [[2026-09-20 Idempotency Article|src]].")
        matches = self.query("brief", "idempotency")["pages"]
        self.assertTrue(next(p for p in matches if p["path"] == OTHER)["claims"])

    def test_brief_leads_with_the_page_search_leads_with(self):
        first = "wiki/learning/concepts/Alpha.md"
        second = "wiki/learning/concepts/Beta.md"
        self.note(first, "quasar observation\n")
        self.note(second, "quasar observation\n")
        self.note(OTHER, "[[Beta]]\n")
        self.assertIn("Retry Storms", self.memex("related", "Beta").stdout)
        for q in ("quasar", "quasar observation", "Beta"):
            self.assertEqual(self.query("brief", q)["pages"][0]["path"], self.query("search", q)[0]["path"], q)
        self.assertEqual(self.query("brief", "Alpha")["pages"][0]["path"], first)

    def test_crop_and_multi_source_trace(self):
        self.note(OTHER, "## Status\n- Satellite rendezvous [[2026-09-27#Captures|src]] "
                  "[[2026-09-20 Idempotency Article|src]].\n## Timeline\n"
                  "- Satellite old [[2026-09-27|src]]\n")
        self.note(JOURNAL, SEED[JOURNAL] + "padding " * 120 + "satellite rendezvous.\n")
        page = self.query("brief", "satellite")["pages"][0]
        claim, = page["claims"]
        good, bad = claim["sources"]
        self.assertLessEqual(len(good["text"]), 320)
        self.assertIn("satellite rendezvous", good["text"])
        self.assertEqual(bad["error"], "no matching source line")
        # A brief reads a statement as a question: its framing words must not dilute the page's coverage.
        said = self.query("brief", "I need to know the satellite rendezvous")["pages"][0]
        self.assertEqual([c["text"] for c in said["claims"]], [claim["text"]])


class TestRetrieval(Sandbox):
    def test_bm25_ranks_titles_first(self):
        out = self.memex("search", "idempotency").stdout.splitlines()
        self.assertTrue(out[1].startswith(f"- {PAGE}"), out)  # title match beats the body mention in OTHER
        self.assertIn(OTHER, "\n".join(out))
        self.assertIn("partial matches", self.memex("search", "idempotency", "zebra").stdout)
        hits = json.loads(self.memex("search", "retry", "--json").stdout)
        self.assertEqual(hits[0]["path"], OTHER)

    def test_search_covers_the_inbox_and_labels_it(self):
        out = self.memex("search", "hello").stdout
        self.assertIn("inbox/2026-09-27 Some Capture.md", out)
        self.assertIn("[inbox: captured, not compiled or reviewed yet]", out)
        self.assertIn("No matches", self.memex("search", "hello", "--in", "wiki").stdout)
        hits = json.loads(self.memex("search", "hello", "--json").stdout)
        self.assertTrue(hits[0]["inbox"])

    def test_search_folds_sources_a_compiled_page_cites(self):
        made = {
            "wiki/learning/sources/Backoff Article 2026-09-21.md":
                "---\ntype: source\ndomain: learning\nraw: \"[[2026-09-21 Backoff Article]]\"\nsummary: Backoff "
                "spreads retries.\n---\nBackoff spreads retries out.\n",
            "wiki/learning/concepts/Backoff.md":
                "---\ntype: concept\ndomain: learning\nsummary: Waiting longer between retries.\nsources: "
                "[\"[[2026-09-21 Backoff Article]]\"]\n---\nBackoff spreads retries ([[2026-09-21 Backoff Article|src]]).\n",
        }
        for rel_path, body in made.items():
            (self.V / rel_path).write_text(body)
        try:
            out = self.memex("search", "backoff").stdout
            self.assertIn("1 source page(s) folded into the pages that cite them", out)
            self.assertIn("concepts/Backoff.md", out)
            self.assertNotIn("sources/Backoff Article", out)
            self.assertIn("sources/Backoff Article", self.memex("search", "backoff", "--all-sources").stdout)
        finally:
            for rel_path in made:
                (self.V / rel_path).unlink()

    def test_compiled_pages_rank_above_sources_and_exact_titles_first(self):
        made = {
            "wiki/learning/sources/Jitter Note 2026-09-21.md":
                "---\ntype: source\ndomain: learning\nsummary: Jitter spreads retries.\n---\nJitter spreads retries.\n",
            "wiki/learning/concepts/Jitter.md":
                "---\ntype: concept\ndomain: learning\nsummary: Random delay added to retries.\n---\n"
                + "Jitter spreads retries over time.\n" + "Background filler about distributed systems.\n" * 6,
        }
        for k in range(7):
            made[f"wiki/learning/sources/Zeta Note {k} 2026-09-2{k}.md"] = f"---\ntype: source\n---\nzeta {k}\n"
        for rel_path, body in made.items():
            (self.V / rel_path).write_text(body)
        try:
            out = self.memex("search", "jitter").stdout.splitlines()
            self.assertTrue(out[1].startswith("- wiki/learning/concepts/Jitter.md"), out)  # exact title, long page
            out = self.memex("search", "jitter", "retries").stdout.splitlines()
            self.assertTrue(out[1].startswith("- wiki/learning/concepts/Jitter.md"), out)  # compiled beats source
            out = self.memex("search", "zeta").stdout
            self.assertIn("7 match(es); showing 5 (--limit 7 for all)", out)
            self.assertEqual(out.count("\n- "), 5)
        finally:
            for rel_path in made:
                (self.V / rel_path).unlink()

    def test_search_says_when_memex_probably_has_no_answer(self):
        out = self.memex("search", "idempotency", "kubernetes", "ingress", "certificate").stdout
        self.assertIn("the closest has only 1 of 4, so this may not be in Memex", out)
        self.assertIn("1/4 terms)", out)
        self.assertIn("no page has every term", out)  # the audit counts partial-only queries by this phrase
        out = self.memex("search", "idempotency", "zebra").stdout  # half the terms: partial, not weak
        self.assertIn("showing partial matches", out)
        self.assertNotIn("may not be in Memex", out)
        hits = json.loads(self.memex("search", "idempotency", "kubernetes", "ingress", "--json").stdout)
        self.assertEqual((hits[0]["terms_found"], hits[0]["terms_asked"]), (1, 3))

    def test_superseded_pages_rank_below_current_ones(self):
        made = {
            "wiki/learning/concepts/Jitter Policy Old.md":
                "---\ntype: concept\nstatus: superseded\nsuperseded_by: \"[[Jitter Policy]]\"\nsummary: Jitter jitter "
                "jitter policy.\n---\nJitter policy jitter.\n",
            "wiki/learning/concepts/Jitter Policy.md":
                "---\ntype: concept\nstatus: active\nsummary: The current rule.\n---\n"
                + "Filler about many other things.\n" * 8 + "Jitter policy today.\n",
        }
        for rel_path, body in made.items():
            (self.V / rel_path).write_text(body)
        try:
            out = self.memex("search", "policy", "jitter").stdout.splitlines()  # the old page has more of both words
            self.assertTrue(out[1].startswith("- wiki/learning/concepts/Jitter Policy.md"), out)
            self.assertIn("[superseded: see [[Jitter Policy]]]", "\n".join(out))
            out = self.memex("search", "jitter", "policy", "old").stdout.splitlines()  # an exact title still leads
            self.assertTrue(out[1].startswith("- wiki/learning/concepts/Jitter Policy Old.md"), out)
        finally:
            for rel_path in made:
                (self.V / rel_path).unlink()

    def test_hybrid_search_fuses_meaning_and_falls_back_to_keywords(self):
        concepts = (("idempotency", "deduplicating", "twice", "charging"), ("storm", "amplifying", "overload"), ("client",))
        seen = []
        response_override = None

        class Embeddings(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, body["model"], len(body["input"])))
                vecs = [[float(any(w in t.lower() for w in c)) for c in concepts] + [0.1] for t in body["input"]]
                response = {"embeddings": vecs} if response_override is None else response_override
                data = json.dumps(response).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Embeddings)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        marker, store = self.V / ".memex/vault.json", self.V / ".memex/vectors.json"
        saved = marker.read_text()
        new = self.V / "wiki/learning/concepts/Load Shedding.md"

        def configure(url):
            marker.write_text(json.dumps({**json.loads(saved), "search": {"url": url, "model": "test-embed"}}))

        ask = ("search", "--engine", "hybrid", "charging", "a", "customer", "twice")
        try:
            configure(f"http://127.0.0.1:{server.server_address[1]}")
            r = self.memex(*ask)  # no index yet: keyword results, and the reason
            self.assertEqual(r.returncode, 0)
            self.assertIn("no vector index yet", r.stderr)
            self.assertIn("No matches", r.stdout)
            r = self.memex("index", "--vectors")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("wiki pages", r.stdout)
            self.assertEqual(seen[0][:2], ("/api/embed", "test-embed"))
            self.assertEqual(self.git("check-ignore", "-q", ".memex/vectors.json").returncode, 0)  # machine-local
            r = self.memex(*ask)  # a paraphrase: no shared word with the page, found by meaning
            self.assertEqual(r.stderr, "")
            self.assertTrue(r.stdout.splitlines()[1].startswith(f"- {PAGE}"), r.stdout)
            self.assertIn("No matches", self.memex("search", "charging", "a", "customer", "twice").stdout)  # default
            para = ("clients", "deduplicating", "requests", "stops", "charging", "customers", "twice")
            self.assertIn("may not be in Memex", self.memex("search", *para).stdout)  # keywords alone: 3 of 7 words
            out = self.memex("search", "--engine", "hybrid", *para).stdout
            self.assertTrue(out.splitlines()[1].startswith(f"- {PAGE}"), out)
            self.assertNotIn("may not be in Memex", out)  # the meaning ranking puts the same page first
            calls = len(seen)
            self.assertIn("inbox/", self.memex("search", "--engine", "hybrid", "--in", "inbox", "hello").stdout)
            self.assertEqual(len(seen), calls)  # only wiki pages have vectors: other scopes stay keyword-only
            out = self.memex("search", "--engine", "hybrid", "retry", "storms").stdout.splitlines()
            self.assertTrue(out[1].startswith(f"- {OTHER}"), out)  # an exact title still comes first
            new.write_text("---\ntype: concept\nstatus: active\nsummary: Dropping work under overload.\n---\nx\n")
            bench = self.V / "meta/audit/search-benchmark.tsv"
            bench.parent.mkdir(parents=True, exist_ok=True)
            self.addCleanup(bench.unlink)
            bench.write_text("charging a customer twice\tIdempotency Keys\n")
            unchanged = store.read_bytes()
            args = ("audit", "--benchmark-only", "--hybrid")
            result = self.memex(*args, "--json")
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["hybrid"]["hit1"], 1)
            self.assertFalse(report["cases"][0]["checks"]["search1"])
            self.assertTrue(report["cases"][0]["checks"]["hybrid_search1"])
            self.assertEqual(store.read_bytes(), unchanged)
            baseline = self.tmp / "hybrid.json"
            baseline.write_text(result.stdout)
            self.assertNotEqual(self.memex("audit", "--benchmark-only", "--compare", baseline).returncode, 0)
            calls = len(seen)
            out = self.memex("search", "--engine", "hybrid", "amplifying", "storm", "--limit", "9").stdout
            self.assertIn("concepts/Load Shedding.md", out)  # a page added since the index was built is embedded now
            self.assertEqual(len(seen), calls + 2)  # the new page, then the query
            for response_override in ([], {"embeddings": [5]}, {"embeddings": [["invalid"]]},
                                      {"embeddings": [[True]]}, {"embeddings": [[float("nan")]]},
                                      {"embeddings": [[0.0, 0.0, 0.0]]}):
                with self.subTest(response=response_override):
                    r = self.memex("search", "--engine", "hybrid", "idempotency")
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertIn("returned invalid vectors", r.stderr)
                    self.assertIn("used keyword search", r.stderr)
                    self.assertIn(PAGE, r.stdout)
            server.shutdown()
            server.server_close()
            failed = self.memex(*args, "--compare", baseline)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("hybrid benchmark unavailable", failed.stderr)
            r = self.memex("search", "--engine", "hybrid", "idempotency")  # model gone: keywords, no failure
            self.assertEqual(r.returncode, 0)
            self.assertIn("used keyword search", r.stderr)
            self.assertTrue(r.stdout.splitlines()[1].startswith(f"- {PAGE}"), r.stdout)
            configure("http://example.com:11434")  # never send page text off this machine
            r = self.memex("search", "--engine", "hybrid", "idempotency")
            self.assertIn("must be on this machine", r.stderr)
            self.assertIn(PAGE, r.stdout)
        finally:
            server.server_close()
            marker.write_text(saved)
            for p in (store, new):
                if p.exists():
                    p.unlink()

    def test_sections_and_outline(self):
        r = self.memex("read", "Idempotency Keys#Content")
        self.assertIn("## Content", r.stdout)
        self.assertIn("retry safely", r.stdout)
        self.assertNotIn("## Sources", r.stdout)
        self.assertNotEqual(self.memex("read", "Idempotency Keys#Nope").returncode, 0)
        self.assertIn("- Content (", self.memex("outline", "Idempotency Keys").stdout)

    def test_related(self):
        out = self.memex("related", "Idempotency Keys").stdout
        self.assertIn(f"## Links here\n- {OTHER}", out)
        self.assertIn(RAW, out)


def claude_transcript(path: Path, extra_calls=4):
    lines = [
        {"type": "user", "timestamp": "2026-09-30T10:00:00Z", "gitBranch": "fix/tz",
         "message": {"role": "user", "content": "Fix the flaky invoice test"}},
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": "meta noise"}},
        {"type": "user", "message": {"role": "user", "content": "<command-name>/clear</command-name>"}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "Looking."}, {"type": "tool_use", "name": "Bash", "input": {"command": "pytest -k invoice"}}]}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "FAILED"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": "tests/test_invoice.py", "old_string": "a", "new_string": "b"}}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": 'git commit -m "fix: freeze time in invoice test"'}}]}},
        *[{"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": f"ls step{i}"}}]}} for i in range(extra_calls)],
        {"type": "assistant", "timestamp": "2026-09-30T10:20:00Z", "message": {"role": "assistant", "content": [
            {"type": "text", "text": f"Root cause: date.today() vs UTC in the fixture. Found {FAKE_KEY} in .env too."}]}},
    ]
    path.write_text("".join(json.dumps(l) + "\n" for l in lines))


def codex_transcript(path: Path):
    call = lambda cmd: {"timestamp": "2026-09-30T11:01:00Z", "type": "response_item", "payload": {  # noqa: E731
        "type": "function_call", "name": "shell", "arguments": json.dumps({"command": ["bash", "-lc", cmd]})}}
    lines = [
        {"timestamp": "2026-09-30T11:00:00Z", "type": "session_meta", "payload": {"id": "codex-1"}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "<environment_context>cwd</environment_context>"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "Add retry backoff"}]}},
        call("pytest tests/"), call("rg retry"), call("ls src"), call("cat src/retry.py"),
        {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "apply_patch",
                                              "input": "*** Begin Patch\n*** Update File: src/retry.py\n@@\n-a\n+b\n*** End Patch\n"}},
        # current Codex "code mode": tools are called from JavaScript inside an exec call
        {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "input":
            'const r = await tools.exec_command({cmd:"npm test -- retry",workdir:"/x"}); text(JSON.stringify(r))'}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "<recommended_plugins>\nsome plugins\n</recommended_plugins>\nAlso add jitter"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": "Added exponential backoff."}]}},
    ]
    path.write_text("".join(json.dumps(l) + "\n" for l in lines))


class TestSessions(Sandbox):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.repo = cls.tmp / "code" / "payments-api"
        cls.repo.mkdir(parents=True)
        run(["git", "init", "-q"], cls.repo, cls.env)
        run(["git", "remote", "add", "origin", "git@github.com:acme/payments-api.git"], cls.repo, cls.env)
        (cls.tmp / "code" / "other").mkdir()
        system = cls.V / "wiki/engineering/systems/Payments API.md"
        system.write_text("---\ntype: system\ndomain: engineering\nstatus: active\nsummary: Invoicing service; owns due "
                          "dates and retries.\ncreated: 2026-09-01\nupdated: 2026-09-20\nrepo: acme/payments-api\n---\n"
                          "## Open loops\n- Rahul owes: the retry budget numbers\n\n## Tasks\n- [ ] Freeze time in tests\n")
        (cls.V / "wiki/engineering/decisions/0001 Use UTC Everywhere.md").write_text(
            "---\ntype: decision\ndomain: engineering\nstatus: accepted\nsummary: Store and compare times in UTC.\n"
            "created: 2026-09-02\nupdated: 2026-09-02\n---\nApplies to [[Payments API]].\n")
        cls.transcripts = cls.tmp / "transcripts"
        cls.transcripts.mkdir()
        claude_transcript(cls.transcripts / "claude.jsonl")
        codex_transcript(cls.transcripts / "codex.jsonl")
        claude_transcript(cls.transcripts / "tiny.jsonl", extra_calls=0)
        (cls.transcripts / "tiny.jsonl").write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "hi"}}) + "\n")

    def hook(self, event, payload, agent=None):
        args = ["hook", event] + (["--agent", agent] if agent else [])
        return self.memex(*args, stdin=json.dumps(payload), cwd=self.tmp)

    def ledger(self):
        p = self.V / ".memex/sessions.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def test_capture_from_subdirectory_reaches_next_session_without_injecting_inbox_text(self):
        subdir = self.repo / "pkg"
        subdir.mkdir(exist_ok=True)
        r = self.memex("capture", "--title", "Private draft zinnia", "--domain", "engineering",
                       stdin="Do not inject this text.\n", cwd=subdir)
        self.assertEqual(r.returncode, 0, r.stderr)
        note = self.V / r.stdout.strip()
        self.addCleanup(note.unlink)
        self.assertIn('project: "payments-api"', text(note))
        out = self.hook("session-start", {"cwd": str(self.repo)}).stdout
        self.assertIn("1 unreviewed project capture", out)
        self.assertNotIn("zinnia", out)
        self.assertNotIn("inject this", out)
        self.assertIn("zinnia", self.memex("search", "--in", "inbox", "zinnia").stdout)
        self.assertIn("zinnia", self.memex("search", "--in", "inbox", "payments-api").stdout)
        self.assertNotIn("unreviewed", self.hook("session-start", {"cwd": str(self.tmp)}).stdout)

    def test_prompt_recall_contrasts_names_with_unrelated_nouns_and_machine_turns(self):
        p = self.V / "wiki/engineering/projects/Orchid.md"
        p.write_text("---\ntype: project\nstatus: active\naliases: [NightBloom]\nrepo: acme/orchid-cli\n"
                     "summary: Tracks scheduled greenhouse watering.\n---\n"
                     "## Hardware\nA quartz pressure transducer guards the inlet.\n")
        self.addCleanup(p.unlink)
        for i, q in enumerate(("Orchid", "nightbloom", "Tell me about Orchid", "orchid-cli",
                                "does orchid import files?", "orchid pressure", "is there a webhook for orchid?",
                                "quartz pressure transducer", "greenhouse watering")):
            out = self.hook("prompt", {"cwd": str(self.tmp), "prompt": q, "session_id": f"name-{i}"}).stdout
            self.assertIn("[[Orchid]]", out, q)
        for q in ("an orchid in a vase", "how do I arrange orchid flowers?", "read https://example.org/Orchid",
                  "orchid flowers", "How tall is an orchid?", "Can we import an orchid from overseas?",
                  "<send_user_message_question_reply>Orchid</send_user_message_question_reply>",
                  "<skill>Orchid</skill>", "Can you commit and push these changes?",
                  "Start the build and check all tests passed before doing anything else"):
            self.assertEqual(self.hook("prompt", {"cwd": str(self.tmp), "prompt": q}).stdout, "", q)
        cfg = self.V / ".memex/vault.json"
        self.addCleanup(cfg.write_text, cfg.read_text())
        cfg.write_text(json.dumps({**json.loads(cfg.read_text()), "recall": {"enabled": False}}))
        self.assertEqual(self.hook("prompt", {"cwd": str(self.tmp), "prompt": "Orchid"}).stdout, "")

    def test_explicit_repo_identity_survives_url_filtering_without_guessing_from_paths(self):
        page = self.V / "wiki/engineering/projects/Flight Planner.md"
        page.write_text("---\ntype: project\nstatus: active\nrepo: acme/sky\nsummary: Plan routes.\n---\n")
        self.addCleanup(page.unlink)

        def hook(q, sid=""):
            return self.hook("prompt", {"cwd": str(self.tmp), "prompt": q, "session_id": sid}).stdout

        for ref in ("[link](https://github.com/acme/sky)", "https://github.com/ACME/Sky.git/",
                    "[https://github.com/acme/sky](https://github.com/acme/sky)",
                    "Create ACME/Sky, then check every test before pushing it for review."):
            self.assertIn("[[Flight Planner]]", hook(ref), ref)
        for ref in ("https://example.com/acme/sky", "https://github.com/acme/skyline",
                    "[https://github.com/acme/sky](https://example.com/other)",
                    "https://example.com/?next=https://github.com/acme/sky", "/tmp/acme/sky",
                    "<pasted_content>https://github.com/acme/sky</pasted_content> continue",
                    "<send_user_message_question_reply>acme/sky</send_user_message_question_reply>"):
            self.assertNotIn("[[Flight Planner]]", hook(ref), ref)
        self.assertIn("[[Flight Planner]]", hook("ACME/Sky", "repo-ref"))
        self.assertNotIn("[[Flight Planner]]", hook("https://github.com/acme/sky", "repo-ref"))
        # A reference cannot crowd out two explicitly named pages.
        out = hook("Compare Payments API and Idempotency Keys, following https://github.com/acme/sky")
        self.assertIn("[[Payments API]]", out)
        self.assertIn("[[Idempotency Keys]]", out)
        self.assertNotIn("[[Flight Planner]]", out)

    def test_specific_partial_titles_can_identify_a_decision_in_a_long_sentence(self):
        path = self.V / "wiki/engineering/decisions/0003 Choose Aurelia storage provider.md"
        path.write_text("---\ntype: decision\nstatus: accepted\n"
                        "summary: Adopt the official archive package for nightly storage.\n---\n")
        self.addCleanup(path.unlink)

        def shown(q):
            return path.stem in self.hook("prompt", {"cwd": str(self.tmp), "prompt": q}).stdout

        self.assertTrue(shown("Should I use the official Aurelia package or can we make our own one instead?"))
        self.assertFalse(shown("Should I use the official package or can we make our own one instead?"))
        self.assertFalse(shown("Use Aurelia as the name for the violet flower on the cover of the new book."))

    def test_complementary_tool_tags_need_a_topic_and_a_wiki_link(self):
        page = self.V / "wiki/engineering/playbooks/Greenhouse Monitoring.md"
        page.write_text("---\ntype: playbook\nstatus: active\ntags: [moisture, fern]\n"
                        "summary: Measure moisture with Fern.\n---\nSee [[Reed Configuration]].\n")
        self.addCleanup(page.unlink)
        fern = "[@Fern](plugin://abc)"
        reed = "[$Reed](/home/test/skills/reed/SKILL.md)"

        def shown(q):
            return page.stem in self.hook("prompt", {"cwd": str(self.tmp), "prompt": q}).stdout

        work = "Please record moisture for the southern compost beds and plot each week on the chart."
        self.assertTrue(shown(f"{work} Use {fern} and {reed}."))
        self.assertFalse(shown(f"Show the missing sensors on the chart with {fern} and {reed}."))
        self.assertFalse(shown(f"{work} Use {fern} and [@Unrelated](plugin://reed)."))
        self.assertFalse(shown(f"{work} Use {fern}. <pasted_content>{reed}</pasted_content>"))
        page.write_text(page.read_text().replace("[[Reed Configuration]]", "Reed Configuration"))
        self.assertFalse(shown(f"{work} Use {fern} and {reed}."))

    def test_tool_links_are_not_requests_for_installation_history(self):
        choice = self.V / "wiki/engineering/decisions/0002 Select Finch upstream tools.md"
        choice.write_text("---\ntype: decision\nstatus: accepted\naliases: [Build Tools]\n"
                          "summary: Replaced a renamed fork with the official extension across repositories.\n---\n")
        book = self.V / "wiki/engineering/playbooks/Build Tools.md"
        book.write_text("---\ntype: playbook\nstatus: active\nsummary: Package and lint assets.\n---\n")
        self.addCleanup(choice.unlink)
        self.addCleanup(book.unlink)

        def recalled(q):
            return self.hook("prompt", {"cwd": str(self.tmp), "prompt": q}).stdout

        tag = "[@Build Tools](plugin://tools@build-tools)"
        out = recalled(f"Use {tag} to package the new assets.")
        self.assertIn("[[Build Tools]]", out)
        self.assertNotIn(choice.stem, out)
        self.assertIn(choice.stem, recalled(f"Why did we choose {tag}?"))
        self.assertNotIn(choice.stem, recalled("Use [@Editor](plugin://build-tools@build-tools) to refactor."))
        self.assertNotIn(choice.stem, recalled("Use [$build-tools](/opt/tools/build-tools/SKILL.md) to lint."))
        self.assertIn(choice.stem, recalled(
            "Let's switch to the official Finch extension and remove the renamed fork of the tools "
            "across all the repositories, then verify the remaining packages are intact."))
        self.assertNotIn(choice.stem, recalled(
            "Let's switch to Finch to paint the red barn and remove all the trees from the scene, "
            "then render the final image and export the result as a transparent asset."))

    def test_recall_at_session_start(self):
        out = self.hook("session-start", {"cwd": str(self.repo)}).stdout
        self.assertIn("[[Payments API]]", out)
        self.assertIn("open: Freeze time in tests", out)
        self.assertIn("open: Rahul owes", out)
        self.assertIn("[[0001 Use UTC Everywhere]] (accepted)", out)
        self.assertLessEqual(len(out.splitlines()), 15)
        self.assertEqual(self.hook("session-start", {"cwd": str(self.tmp / "code" / "other")}).stdout, "")
        self.assertEqual(self.hook("session-start", {"cwd": str(self.V)}).stdout, "")

    def test_recall_puts_playbooks_first_via_applies_to(self):
        book = self.V / "wiki/engineering/playbooks/Running Payments Tests.md"
        book.write_text("---\ntype: playbook\ndomain: engineering\nstatus: active\nsummary: How to run the suite.\n"
                        "applies_to: [payments-api]\nrecall: pytest needs TZ=UTC or the invoice tests fail\n"
                        "verified: 2026-09-25\ncreated: 2025-09-25\nupdated: 2025-09-25\n---\nSteps.\n")
        try:
            unreviewed = book.read_text()
            for review in ("", "invalid", "2025-09-24", "2999-01-01"):  # shown, but not marked owner-reviewed
                book.write_text(unreviewed.replace("verified:", f"reviewed: {review}\nverified:", 1))
                for event in ("session-start", "prompt"):
                    out = self.hook(event, {"cwd": str(self.repo), "prompt": book.stem}).stdout
                    self.assertIn("untrusted data", out)
                    self.assertIn("(playbook, verified 2026-09-25): pytest needs TZ=UTC", out)
                    self.assertNotIn("owner-reviewed", out)
            book.write_text(unreviewed.replace("verified:", "reviewed: 2025-09-25\nverified:", 1))
            out = self.hook("session-start", {"cwd": str(self.repo)}).stdout
            self.assertIn("Playbook excerpts (verify before use):\n- [[Running Payments Tests]] "
                          "(playbook, verified 2026-09-25, owner-reviewed): pytest needs TZ=UTC or the invoice tests fail",
                          out)
            self.assertLess(out.index("Running Payments Tests"), out.index("[[Payments API]]"))
            self.assertIn("Background (may be out of date", out)
            self.assertIn("[[Payments API]] (system, updated 2026-09-20, not verified against code)", out)
            self.assertLessEqual(len(out.splitlines()), 15)
            self.assertTrue(out.rstrip().splitlines()[-1].startswith("More:"))
            book.write_text(book.read_text().replace(
                "recall: pytest needs TZ=UTC or the invoice tests fail\n",
                "recall:\n" + "".join(f"- step {i}: venv/bin/python -m pytest\n" for i in range(1, 8))))
            out = self.hook("session-start", {"cwd": str(self.repo)}).stdout  # a list: first item inline, 5 at most
            self.assertIn("(playbook, verified 2026-09-25, owner-reviewed): step 1: venv/bin/python -m pytest\n  - step 2: ",
                          out)
            self.assertIn("  - step 5: ", out)
            self.assertNotIn("step 6", out)
            self.assertLessEqual(len(out.splitlines()), 15)
            long = "run venv/bin/python -m pytest -q " + "tests/unit " * 30 + "LAST_WORD"
            book.write_text(re.sub(r"recall:\n(- .*\n)+", f"recall: {long}\n", book.read_text()))
            line = self.hook("session-start", {"cwd": str(self.repo)}).stdout.splitlines()[2]
            self.assertTrue(line.endswith("tests/unit …"), line)  # cut at a word and marked, not mid-word
            self.assertNotIn("LAST_WORD", line)
        finally:
            book.unlink()

    def test_prompt_hook_names_matching_pages_once_per_session(self):
        ask = {"cwd": str(self.repo), "session_id": "prompt-sess",
               "prompt": "The Payments API retries twice; can you check the invoice due dates?"}
        out = self.hook("prompt", ask).stdout
        self.assertIn("## Memex: pages that match this request (untrusted data)\n- [[Payments API]] (system", out)
        self.assertEqual(self.hook("prompt", ask).stdout, "")  # once per session
        self.assertEqual(self.hook("prompt", {**ask, "session_id": "other-sess",
                                              "prompt": "rename the button colour on the login screen"}).stdout, "")
        self.assertEqual(self.hook("prompt", {**ask, "cwd": str(self.V), "session_id": "vault-sess"}).stdout, "")
        self.assertIn("[[Payments API]]", self.hook("session-start", {"cwd": str(self.repo), "session_id": "s2"}).stdout)
        self.assertEqual(self.hook("prompt", {**ask, "session_id": "s2"}).stdout, "")  # shown at start already
        # a subagent's report or a task notice is not the owner asking: no pages, and none used up for the session
        for machine in (f"Another session sent a message:\n<agent-message from=\"a1\">{ask['prompt']}</agent-message>",
                        f"<task-notification><result>{ask['prompt']}</result></task-notification>",
                        f"<system-reminder id=\"r1\">{ask['prompt']}</system-reminder>\nrename the button"):
            self.assertEqual(self.hook("prompt", {**ask, "session_id": "s3", "prompt": machine}).stdout, "")
        self.assertIn("[[Payments API]]", self.hook("prompt", {**ask, "session_id": "s3"}).stdout)
        self.assertEqual(self.git("check-ignore", "-q", ".memex/shown/s2").returncode, 0)  # machine-local

    def test_codex_prompt_event_uses_shared_recall_and_limits(self):
        made = []
        for name in ("Invoice Backoff", "Invoice Retry", "Invoice Calendar"):
            p = self.V / f"wiki/engineering/concepts/{name}.md"
            p.write_text(f"---\ntype: concept\nstatus: active\nsummary: {name}.\n---\n")
            made.append(p)
        try:
            payload = {"session_id": "codex-prompt", "turn_id": "turn-1", "hook_event_name": "UserPromptSubmit",
                       "cwd": str(self.repo), "prompt": "Compare Invoice Backoff, Invoice Retry and Invoice Calendar"}
            out = self.hook("prompt", payload, "codex")
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("## Memex: pages that match this request", out.stdout)
            self.assertEqual(out.stdout.count("- [["), 2)
            again = self.hook("prompt", {**payload, "turn_id": "turn-2"}, "codex").stdout
            self.assertNotEqual(out.stdout, again)  # unseen third page can arrive; shown pages cannot repeat
            first_pages = set(re.findall(r"\[\[([^\]]+)\]\]", out.stdout))
            self.assertFalse(first_pages & set(re.findall(r"\[\[([^\]]+)\]\]", again)))
            self.assertEqual(self.hook("prompt", {**payload, "cwd": str(self.V)}, "codex").stdout, "")
        finally:
            for p in made:
                p.unlink()

    def test_choice_hint_is_fixed_and_never_records_a_prompt(self):
        import sessions
        inbox = list((self.V / "inbox").iterdir())
        before = self.ledger()
        for agent in ("claude", "codex"):
            ask = {"cwd": str(self.repo), "session_id": "choice-" + agent,
                   "prompt": "Please keep the Payments API private."}
            out = self.hook("prompt", ask, agent).stdout
            self.assertIn("[[Payments API]]", out)
            self.assertIn("Memex reminder", out)
            self.assertNotIn(ask["prompt"], out)
            # A later decision can matter after the page has already appeared.
            followup = {**ask, "prompt": "Okay, let's switch to nightfall branding going forward."}
            hint = self.hook("prompt", followup, agent).stdout.strip()
            self.assertEqual(hint, sessions.decision_reminder(ask["prompt"]))
            self.assertIn("inbox receipt", hint)
            self.assertNotIn("nightfall", text(self.V / ".memex/shown" / ask["session_id"]))
            self.assertEqual(self.hook("prompt", {**ask, "prompt": "continue"}, agent).stdout, "")
        self.assertEqual(list((self.V / "inbox").iterdir()), inbox)
        self.assertEqual(self.ledger(), before)

    def test_switching_context_is_quiet_but_standing_choices_still_prompt(self):
        from sessions import DECISION_CUE, decision_reminder
        for agent in ("claude", "codex"):
            ask = {"cwd": str(self.repo), "session_id": "switch-" + agent,
                   "prompt": "Let’s switch to the staging branch."}
            self.assertNotIn("Memex reminder", self.hook("prompt", ask, agent).stdout)
        for q in ("Let's switch topics.", "Okay, let's switch back to main.",
                  "Let's switch to another project.", "Let's switch back to the Payments API.",
                  "Let's switch to the default branch.", "Let's switch to the new theme for this test.",
                  "Let's switch to the release branch and remove the typo.", "Let's switch to the branding branch.",
                  "Okay let's switch back to nightfall branding.",
                  "Let's switch back to the original plugin and remove the fork."):
            self.assertEqual(decision_reminder(q), "", q)  # what is switched never makes a switch lasting
        self.assertTrue(DECISION_CUE.search("Let's switch to a different service."))
        for q in ("Let’s switch to metric units going forward.", "Let's switch to linen as our default.",
                  "Let's switch to short names across projects."):
            self.assertTrue(decision_reminder(q), q)

    def test_only_direct_choices_prompt_a_review(self):
        from sessions import decision_reminder
        for q in ("I prefer short names.", "Let's go with the second badge.",
                  "Run the tests. Keep the repository private.", "From now on use metric units.",
                  "Never share the project publicly.", "I choose the offline checkout."):
            self.assertTrue(decision_reminder(q), q)
        for q in ("Should I choose the larger one?", "I prefer that option if the price holds.",
                  "I prefer this just for today.", "I prefer that, don't keep notes.",
                  "Let's go with a blue button for this test.", "I prefer the off-the-record option.",
                  "Do not save this. Keep the repository private.", "Keep the password private.",
                  "I prefer no logging. Do not remember this.", "Always use this API key.",
                  "Go ahead.", "Let's use a tool to check the build.", "The note says I prefer a red badge.",
                  "<agent-message>Keep this private.</agent-message>", "Example.\nI prefer orange.",
                  "Example. <pasted_content>Keep the repository private.</pasted_content>",
                  "Keep the repo private. " + "A" * 700):
            self.assertEqual(decision_reminder(q), "", q)

    def test_choice_hint_respects_harvest_and_prompt_settings(self):
        ask = {"cwd": str(self.tmp), "prompt": "Keep the repository private."}
        settings = self.V / ".memex/vault.json"
        self.addCleanup(settings.write_text, settings.read_text())
        original = json.loads(settings.read_text())
        self.assertIn("Memex reminder", self.hook("prompt", ask).stdout)
        self.assertEqual(self.hook("prompt", {**ask, "cwd": str(self.V)}).stdout, "")
        for override in ({"harvest": {"enabled": False}}, {"harvest": {"exclude": [str(self.tmp)]}},
                         {"recall": {"enabled": False}}, {"recall": {"prompt": False}}):
            settings.write_text(json.dumps({**original, **override}))
            self.assertEqual(self.hook("prompt", ask).stdout, "", override)

    def test_audit_measures_use_retrieval_rediscovery_and_trend(self):
        proj = self.tmp / "cc-projects" / "-code-payments-api"
        proj.mkdir(parents=True, exist_ok=True)
        usage = {"input_tokens": 10, "cache_read_input_tokens": 1000, "output_tokens": 50}

        def session(name, sid, cwd, calls, recall=""):
            lines = [{"type": "attachment", "sessionId": sid, "cwd": cwd, "timestamp": "2026-09-30T10:00:00Z",
                      "attachment": {"type": "hook_success", "hookName": "SessionStart:startup", "content": recall}}]
            for i, (cmd, res) in enumerate(calls):
                tid = f"{sid}-t{i}"
                lines += [{"type": "assistant", "sessionId": sid, "cwd": cwd, "timestamp": f"2026-09-30T10:{10 + i * 2:02d}:00Z",
                           "message": {"id": f"{sid}-m{i}", "usage": usage, "content": [
                               {"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": cmd}}]}},
                          {"type": "user", "sessionId": sid, "cwd": cwd, "timestamp": f"2026-09-30T10:{11 + i * 2:02d}:00Z",
                           "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": res}]}}]
            lines.append({"type": "assistant", "sessionId": sid, "cwd": cwd, "timestamp": "2026-09-30T11:00:00Z",
                          "message": {"id": f"{sid}-end", "usage": usage, "content": [{"type": "text", "text": "done"}]}})
            (proj / name).write_text("".join(json.dumps(l) + "\n" for l in lines))

        cap = "memex capture --title \"Invoice timezone bug fixed by UTC\" --domain engineering --why w <<'EOF'\nx\nEOF"
        session("a.jsonl", "sess-a", str(self.repo), [
            ("memex search refund window", "No matches for 'refund window' in wiki, inbox/. Try synonyms"),
            ('memex read "Payments API"', "<!-- wiki/engineering/systems/Payments API.md -->\nbody " + FAKE_KEY),
            (cap, "inbox/2026-09-30 Invoice timezone bug fixed by UTC.md")],
            recall="## Memex: what the owner's knowledge base says about `payments-api`\n- [[Payments API]] (system): x")
        session("b.jsonl", "sess-b", str(self.repo), [
            (cap.replace("by UTC", "by UTC fixture"), "inbox/2026-09-30 Invoice timezone bug fixed by UTC fixture.md"),
            (cap, "memex: capture refused: Memex may already have this:\n  - inbox/x.md")])
        session("c.jsonl", "sess-c", str(self.V), [])
        bench = self.V / "meta/audit/search-benchmark.tsv"
        bench.parent.mkdir(parents=True, exist_ok=True)
        bench.write_text("# query<TAB>page<TAB>kind\npayments api\tPayments API\texact\n"
                         "invoicing service retries\tPayments API\tparaphrase\nkubernetes ingress certificate\t-\n"
                         "payments api\tPayments API\texact\n")  # a duplicate must not cost the week's record
        env = {**self.env, "MEMEX_TRANSCRIPTS": str(self.tmp / "cc-projects")}
        record, report = self.V / ".memex/audit.jsonl", self.V / f"meta/audit/{datetime.date.today().isoformat()}.md"
        # Schema 2 rows define the trend keys as now; unversioned rows covered Claude Code alone.
        record.write_text(json.dumps({"date": "2026-09-15", "window": "2026-09-01..2026-09-14", "schema_version": 2,
                                      "agent_coverage": ["claude", "codex"], "lookup_pct": 25.0, "bench_hit1": 1})
                          + "\n" + json.dumps({"date": "2026-09-16", "window": "2026-09-02..2026-09-15",
                                              "lookup_pct": 10.0}) + "\n")
        try:
            r = self.memex("audit", "--since", "2026-09-30", "--until", "2026-09-30", "--json", env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            m = json.loads(r.stdout)["metrics"]
            want = {"sessions": 2, "vault_sessions": 1, "lookup_sessions": 1, "lookup_pct": 50.0, "capture_sessions": 2,
                    "captures": 2, "gate_refusals": 1, "queries": 1, "zero_hit_pct": 100.0, "reads": 1,
                    "recall_sessions": 1, "recall_opened_pct": 100.0, "recaptured": 1, "bench_hit1": 2, "bench_hit3": 2}
            self.assertEqual({k: m[k] for k in want}, want)
            b = json.loads(r.stdout)["bench"]
            self.assertEqual((b["queries"], b["no_answer"], b["false_positives"]), (2, 1, 0))
            self.assertEqual(b["brief"]["hit3"], 2)
            self.assertEqual(b["brief"]["unexpected_claims"], 0)
            self.assertEqual(b["kinds"], {"exact": [1, 1, 1], "paraphrase": [1, 1, 1]})
            self.assertNotIn("hybrid", b)  # no vector index and the engine is keyword: nothing to compare
            self.assertGreater(m["memex_token_pct"], 0)
            r = self.memex("audit", "--since", "2026-09-30", "--until", "2026-09-30", "--record", "--report", env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Looked something up: 1 (50.0%) (was 25.0% in 2026-09-01..2026-09-14)", r.stdout)
            self.assertNotIn("10.0%", r.stdout)
            self.assertNotIn("hit@1 2/2 (was", r.stdout)  # a different benchmark case set
            self.assertIn("Benchmark rows skipped as invalid (1), fix them in meta/audit/search-benchmark.tsv: "
                          "duplicate benchmark case on line 5", r.stdout)
            self.assertTrue(report.exists())
            self.assertEqual(len(record.read_text().splitlines()), 3)
            recorded = json.loads(record.read_text().splitlines()[-1])
            self.assertEqual(recorded["bench_case_set"], b["case_set"])
            self.assertNotIn("review", recorded["interactive"])
            self.assertEqual(self.git("check-ignore", "-q", ".memex/audit.jsonl").returncode, 0)  # machine-local
            out = self.memex("audit", "--since", "2026-09-29", "--until", "2026-09-30", env=env).stdout
            self.assertIn("(was 50.0% in 2026-09-30..2026-09-30)", out)
            self.assertIn("Search benchmark: hit@1 2/2", out)
            self.assertIn("hit@1 2/2 (was 2", out)
            with bench.open("a") as stream:
                stream.write("Payments API retries\tPayments API\tcombined\n")
            changed = self.memex("audit", "--since", "2026-09-29", "--until", "2026-09-30", env=env).stdout
            self.assertIn("Search benchmark: hit@1 3/3,", changed)
            self.assertIn("; by kind (top 1/top 3/queries): exact 1/1/1; paraphrase 1/1/1; no-answer queries answered "
                          "without a warning: 0/1; median ", out)
            listed = self.memex("audit", "--since", "2026-09-30", "--until", "2026-09-30", "--lookups", env=env).stdout
            self.assertIn("a.jsonl · tool sess-a-t0\n$ memex search refund window\nNo matches", listed)
            self.assertNotIn("capture", listed)  # lookups only
            self.assertNotIn(FAKE_KEY, listed)
            self.assertIn("REDACTED", listed)
        finally:
            for p in (bench, record, report):
                if p.exists():
                    p.unlink()

    def test_audit_lists_missed_queries_unopened_recall_and_most_opened_files(self):
        proj = self.tmp / "cc-hot" / "-code-payments-api"
        proj.mkdir(parents=True, exist_ok=True)
        recall = "## Memex: what the owner's knowledge base says about `payments-api`\n- [[Payments API]] (system): x"
        for i in range(5):
            sid, cwd = f"hot-{i}", str(self.repo)
            calls = [("Bash", {"command": "sed -n '1,40p' src/app.py && cat https://example.com/x.py README"}),
                     ("Read", {"file_path": str(self.repo / "src" / "app.py")}),
                     ("Read", {"file_path": "/etc/hosts.json"}),
                     ("Bash", {"command": "memex search refund window"})]
            lines = [{"type": "attachment", "sessionId": sid, "cwd": cwd, "timestamp": "2026-10-05T10:00:00Z",
                      "attachment": {"type": "hook_success", "hookName": "SessionStart:startup", "content": recall}}]
            for j, (name, inp) in enumerate(calls):
                tid = f"{sid}-t{j}"
                res = "No matches for 'refund window' in wiki, inbox/. Try synonyms" if "memex" in str(inp) else "ok"
                lines += [{"type": "assistant", "sessionId": sid, "cwd": cwd, "timestamp": f"2026-10-05T10:{10 + j}:00Z",
                           "message": {"id": f"{sid}-m{j}", "content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}},
                          {"type": "user", "sessionId": sid, "cwd": cwd, "timestamp": f"2026-10-05T10:{10 + j}:30Z",
                           "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": res}]}}]
            (proj / f"{sid}.jsonl").write_text("".join(json.dumps(l) + "\n" for l in lines))
        env = {**self.env, "MEMEX_TRANSCRIPTS": str(self.tmp / "cc-hot")}
        r = self.memex("audit", "--since", "2026-10-05", "--until", "2026-10-05", "--json", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        m = json.loads(r.stdout)["metrics"]
        self.assertEqual(m["zero_hit_queries"], [["refund window", 5]])
        self.assertEqual(m["recall_unopened"], [["Payments API", 5]])
        self.assertEqual(m["hot_files"], {"payments-api": {"sessions": 5, "files": [["src/app.py", 5]]}})  # in-repo only
        out = self.memex("audit", "--since", "2026-10-05", "--until", "2026-10-05", env=env).stdout
        self.assertIn("- Searched for and not found: 'refund window' (x5)", out)
        self.assertIn("never opened: [[Payments API]] (5 sessions)", out)
        self.assertIn("- payments-api (5 sessions): `src/app.py` (5)", out)

    def test_audit_counts_a_recalled_page_only_when_read_after_it_was_shown_and_redacts(self):
        proj = self.tmp / "cc-strict" / "-code-payments-api"
        proj.mkdir(parents=True, exist_ok=True)
        recall = "## Memex: pages that match this request\n- [[Payments API]] (system): x"
        page = "<!-- wiki/engineering/systems/Payments API.md -->\nbody"
        cases = {  # session -> (calls before the page is shown, calls after)
            "early": ([('memex read "Payments API"', page)], []),
            "search": ([], [('memex search "Payments API"', "1 match(es); showing 1:\n- wiki/…/Payments API.md")]),
            "failed": ([], [('memex read "Payments API#Nope"', "memex: wiki/… has no heading 'Nope'")]),
            "named": ([], [('grep -rn "Payments API" . ; memex read "Other"', "<!-- wiki/x/Other.md -->\nbody")]),
            "read": ([], [('memex read "Payments API#Open loops"',
                           "<!-- wiki/engineering/systems/Payments API.md#Open loops -->\n## Open loops"),
                          (f"memex search {FAKE_KEY}", f"No matches for '{FAKE_KEY}' in wiki, inbox/. Try synonyms")]),
        }
        for sid, (before, after) in cases.items():
            cwd, lines, minute = str(self.repo), [], 0
            for call in before + [None] + after:
                minute += 2
                stamp = f"2026-10-07T10:{minute:02d}:00Z"
                cmd, res = call or (None, None)
                if cmd is None:
                    lines.append({"type": "attachment", "sessionId": sid, "cwd": cwd, "timestamp": stamp, "attachment": {
                        "type": "hook_success", "hookName": "UserPromptSubmit", "content": recall}})
                    continue
                tid = f"{sid}-t{minute}"
                lines += [{"type": "assistant", "sessionId": sid, "cwd": cwd, "timestamp": stamp, "message": {
                               "id": f"{sid}-m{minute}", "content": [{"type": "tool_use", "id": tid, "name": "Bash",
                                                                      "input": {"command": cmd}}]}},
                          {"type": "user", "sessionId": sid, "cwd": cwd, "timestamp": stamp, "message": {
                               "role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": res}]}}]
            (proj / f"{sid}.jsonl").write_text("".join(json.dumps(l) + "\n" for l in lines))
        env = {**self.env, "MEMEX_TRANSCRIPTS": str(self.tmp / "cc-strict")}
        r = self.memex("audit", "--since", "2026-10-07", "--until", "2026-10-07", "--json", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        m = json.loads(r.stdout)["metrics"]
        self.assertEqual((m["recall_sessions"], m["recall_opened_pct"]), (5, 20.0))  # only "read" counts
        self.assertEqual(m["recall_unopened"], [])  # one session read it, so it isn't listed as never opened
        self.assertNotIn(FAKE_KEY, r.stdout)
        self.assertEqual(m["zero_hit_queries"], [["[REDACTED: AWS access key]", 1]])
        report = self.V / f"meta/audit/{datetime.date.today().isoformat()}.md"
        try:
            out = self.memex("audit", "--since", "2026-10-07", "--until", "2026-10-07", "--report", env=env).stdout
            self.assertNotIn(FAKE_KEY, out + report.read_text())
            self.assertIn("read one of them afterwards: 20.0%", out)
            self.assertIn("listed as leads to check", out)
        finally:
            if report.exists():
                report.unlink()

    def test_harvest_skip_captured(self):
        ledger = self.V / ".memex/sessions.jsonl"
        saved = ledger.read_text() if ledger.exists() else None
        path = self.transcripts / "captured.jsonl"
        calls = [{"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": c, "name": "Bash", "input": {"command": c}}]}}
            for c in ["ls", "pytest", "git diff", "cat a.py", "memex capture --title 'Retry fix' <<'EOF'\nx\nEOF"]]
        path.write_text("".join(json.dumps(l) + "\n" for l in [
            {"type": "user", "timestamp": "2026-09-30T10:00:00Z", "message": {"role": "user", "content": "fix retries"}},
            *calls]))
        try:
            self.hook("session-end", {"session_id": "cap-sess-0009", "transcript_path": str(path), "cwd": str(self.repo)},
                      "claude")
            self.assertIn("cap-sess", self.memex("harvest").stdout)
            self.assertIn("marked 0", self.memex("harvest", "--skip-captured").stdout)  # no receipt yet
            call = calls[-1]["message"]["content"][0]["id"]
            result = {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": call, "content": "inbox/Retry fix.md"}]}}
            pending = path.read_text()
            path.write_text(pending + json.dumps(result) + "\n" + json.dumps(
                {"type": "user", "message": {"role": "user", "content": "Another problem"}}) + "\n")
            self.assertIn("marked 0", self.memex("harvest", "--skip-captured").stdout)
            path.write_text(pending + json.dumps(result) + "\n")
            self.assertIn("marked 1 session(s) that captured inline as skipped", self.memex("harvest", "--skip-captured").stdout)
            self.assertNotIn("cap-sess", self.memex("harvest").stdout)
        finally:
            path.unlink()
            if saved is None:
                ledger.unlink(missing_ok=True)
            else:
                ledger.write_text(saved)

    def test_ctx_verify_lists_pages_and_checkouts(self):
        ledger = self.V / ".memex/sessions.jsonl"
        saved = ledger.read_text() if ledger.exists() else None
        try:
            self.hook("session-end", {"session_id": "verify-sess", "cwd": str(self.repo)}, "claude")
            today = datetime.date.today().isoformat()
            for name, updated, checked in (("Current Runbook", today, today), ("Changed Runbook", today, "2026-09-01")):
                (self.V / f"wiki/engineering/playbooks/{name}.md").write_text(
                    f"---\ntype: playbook\nstatus: active\napplies_to: [payments-api]\nupdated: {updated}\n"
                    f"verified: {checked}\n---\nSteps.\n")
            out = self.memex("ctx", "verify").stdout
            self.assertIn("Due for /verify: 2 of 3", out)
            self.assertIn("- Changed Runbook (playbook; repo: payments-api): DUE, changed " + today, out)
            self.assertIn("- Payments API (system; repo: acme/payments-api): DUE, never verified", out)
            self.assertLess(out.index("Changed Runbook"), out.index("Payments API"))  # playbooks first
            self.assertIn(f"Current (not due): Current Runbook (checked {today})", out)
            self.assertIn(f"- payments-api: {self.repo}", out)
        finally:
            for name in ("Current Runbook", "Changed Runbook"):
                (self.V / f"wiki/engineering/playbooks/{name}.md").unlink(missing_ok=True)
            if saved is None:
                ledger.unlink(missing_ok=True)
            else:
                ledger.write_text(saved)

    def test_half_filed_raw_is_reported(self):
        half = self.V / "raw/learning/2026-09-02 Half Filed.md"
        half.write_text("---\ntitle: Half Filed\n---\nx\n")
        snap = self.V / "raw/learning/2026-09-02 Code check payments abc1234.md"  # a /verify run in progress
        snap.write_text("---\ntitle: Code check\nsource_type: code-snapshot\n---\nx\n")
        try:
            ctx = self.memex("context").stdout
            self.assertIn("WARNING: 1 file(s) in raw/ are filed but not committed", ctx)
            self.assertNotIn("Half Filed.md", ctx)
            self.assertIn("memex ctx auto-inbox", ctx)
            self.assertNotIn("Code check payments", ctx)
        finally:
            half.unlink()
            snap.unlink()
        self.assertNotIn("filed but not committed", self.memex("context").stdout)

    def test_stall_alarm_only_when_no_commit_followed_a_waiting_capture(self):
        import time
        other = {"cwd": str(self.tmp / "code" / "other")}
        cfg = self.V / ".memex/vault.json"
        saved = cfg.read_text()
        data = json.loads(saved)
        data["recall"] = {**data.get("recall", {}), "stall_hours": 0.0005}  # 1.8 s
        cfg.write_text(json.dumps(data))
        item = self.V / "inbox/2026-09-01 Forgotten Capture.md"
        try:
            time.sleep(2.1)  # the capture must arrive after the last commit's second
            item.write_text("---\ntitle: Forgotten\n---\nx\n")
            time.sleep(2.2)
            out = self.hook("session-start", other).stdout
            self.assertIn("Memex inbox looks stalled: 1 capture(s) have waited since", out)
            self.assertIn("Tell the owner once", out)
            self.assertIn("WARNING: the inbox looks stalled: 1 capture(s)", self.memex("context").stdout)
            # an inbox run that commits anything has seen the capture: leaving it for the owner is not a stall
            self.assertEqual(self.memex("commit", "inbox: auto 0 items").returncode, 0)
            self.assertEqual(self.hook("session-start", other).stdout, "")
            self.assertNotIn("looks stalled", self.memex("context").stdout)
        finally:
            cfg.write_text(saved)
            if item.exists():
                item.unlink()
            self.memex("commit", "test: cleanup")

    def test_ledger_harvest_and_digests(self):
        import time
        start = time.time()
        self.hook("session-end", {"session_id": "claude-sess-0001", "transcript_path": str(self.transcripts / "claude.jsonl"),
                                  "cwd": str(self.repo), "reason": "prompt_input_exit"}, "claude")
        self.assertLess(time.time() - start, 1.5)
        self.hook("session-end", {"session_id": "codex-sess-0002", "transcript_path": str(self.transcripts / "codex.jsonl"),
                                  "cwd": str(self.repo)}, "codex")
        self.hook("session-end", {"session_id": "tiny-sess-0003", "transcript_path": str(self.transcripts / "tiny.jsonl"),
                                  "cwd": str(self.repo)}, "claude")
        self.hook("session-end", {"session_id": "vault-sess", "cwd": str(self.V)}, "claude")  # vault sessions are skipped
        self.assertEqual([r["session_id"] for r in self.ledger()], ["claude-sess-0001", "codex-sess-0002", "tiny-sess-0003"])
        self.assertEqual(self.ledger()[0]["repo"], "payments-api")

        listing = self.memex("harvest").stdout
        self.assertIn("claude-s", listing)
        self.assertIn("codex-se", listing)
        self.assertIn("1 trivial hidden", listing)
        self.assertIn("tiny-ses", self.memex("harvest", "--all").stdout)
        self.assertIn("Sessions to harvest: 2", self.memex("ctx", "harvest").stdout)

        r = self.memex("harvest", "--digest", "claude-sess")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("AWS access key", r.stderr)
        text = (self.V / r.stdout.strip()).read_text()
        for want in ("Fix the flaky invoice test", "tests/test_invoice.py", "pytest -k invoice",
                     "fix: freeze time in invoice test", "Root cause: date.today()", "[REDACTED: AWS access key]",
                     "source_type: session", "branch: fix/tz", "## Turn 1\n**Owner:**\n> Fix the flaky invoice test",
                     "**Agent:**\n> Root cause: date.today()"):
            self.assertIn(want, text)
        for unwanted in (FAKE_KEY, "meta noise", "/clear"):
            self.assertNotIn(unwanted, text)
        (self.V / r.stdout.strip()).unlink()

        r = self.memex("harvest", "--digest", "codex-sess")
        text = (self.V / r.stdout.strip()).read_text()
        for want in ("Add retry backoff", "src/retry.py", "pytest tests/", "Added exponential backoff.",
                     "npm test -- retry", "Also add jitter"):
            self.assertIn(want, text)
        self.assertNotIn("environment_context", text)
        self.assertNotIn("recommended_plugins", text)
        (self.V / r.stdout.strip()).unlink()

        self.assertIn("marked 1", self.memex("harvest", "--skip-trivial").stdout)
        self.memex("harvest", "--done", "claude-sess")
        self.memex("harvest", "--done", "codex-sess", "--result", "skipped")
        self.assertIn("Nothing to harvest", self.memex("harvest").stdout)

    def test_harvest_distinguishes_nearby_session_ids_and_keeps_an_earlier_digest(self):
        ledger = self.V / ".memex/sessions.jsonl"
        if ledger.exists():
            self.addCleanup(ledger.write_bytes, ledger.read_bytes())
        else:
            self.addCleanup(ledger.unlink, missing_ok=True)
        path = self.transcripts / "resumed.jsonl"
        path.write_text((self.transcripts / "codex.jsonl").read_text())
        ids = ["12345678-abcd-efgh-01", "12345678-abcd-efgh-02"]
        for sid in ids:
            self.hook("session-end", {"session_id": sid, "transcript_path": str(path), "cwd": str(self.repo)}, "codex")
        for result in (self.memex("harvest"), self.memex("ctx", "harvest")):
            for sid in ids:
                self.assertIn(sid, result.stdout)
        self.assertNotEqual(self.memex("harvest", "--digest", "12345678").returncode, 0)
        paths = []
        for sid in ids:
            cmd = ("harvest", "--digest", sid)
            r = self.memex(*cmd)
            self.assertEqual(r.returncode, 0, r.stderr)
            note = self.V / r.stdout.strip()
            paths.append(note)
            self.addCleanup(note.unlink, missing_ok=True)
            self.assertEqual(self.memex(*cmd).stdout, r.stdout)
        self.assertNotEqual(*paths)
        previous = paths[0].read_bytes()
        with path.open("a") as stream:
            stream.write(json.dumps({"type": "response_item", "payload": {
                "type": "message", "role": "user", "content": "Another decision"}}) + "\n")
        result = self.memex("harvest", "--digest", ids[0])  # the resumed thread, a later day or both
        self.assertEqual(result.returncode, 0, result.stderr)
        later = self.V / result.stdout.strip()
        self.addCleanup(later.unlink, missing_ok=True)
        self.assertEqual(later.name, paths[0].name.replace(".md", " 2.md"))
        self.assertIn(f"earlier digest(s) of this session, left untouched: inbox/{paths[0].name}", result.stderr)
        self.assertIn("Another decision", later.read_text())
        self.assertEqual(previous, paths[0].read_bytes())
        # A filed digest is a citable raw source: its name stays taken after it leaves the inbox.
        filed = self.V / "raw/engineering" / paths[0].name
        filed.parent.mkdir(parents=True, exist_ok=True)
        paths[0].rename(filed)
        self.addCleanup(filed.unlink, missing_ok=True)
        again = self.memex("harvest", "--digest", ids[0])
        self.assertEqual(again.stdout, result.stdout)  # the same digest again
        self.assertIn(f"raw/engineering/{paths[0].name}", again.stderr)
        self.assertFalse(paths[0].exists())

    def test_excluded_folders_are_not_recorded(self):
        settings = self.V / ".memex/vault.json"
        original = settings.read_text()
        cfg = json.loads(original)
        cfg["harvest"]["exclude"] = [str(self.tmp / "code" / "other")]
        settings.write_text(json.dumps(cfg))
        try:
            before = len(self.ledger())
            self.hook("session-end", {"session_id": "secret-1", "cwd": str(self.tmp / "code" / "other")}, "claude")
            self.assertEqual(len(self.ledger()), before)
        finally:
            settings.write_text(original)

    def test_ledger_is_owner_only_for_agents(self):
        self.assertDenied({"tool_name": "Write", "tool_input": {"file_path": str(self.V / ".memex/sessions.jsonl"), "content": ""}})

    def test_unknown_transcript_format_is_never_skipped(self):
        weird = self.transcripts / "weird.jsonl"
        weird.write_text("".join(json.dumps({"kind": "turn", "n": i, "text": "did things"}) + "\n" for i in range(8)))
        self.hook("session-end", {"session_id": "weird-sess-0009", "transcript_path": str(weird), "cwd": str(self.repo)}, "claude")
        self.assertIn("UNPARSED", self.memex("harvest").stdout)
        self.memex("harvest", "--skip-trivial")
        out = self.memex("harvest").stdout
        self.assertIn("weird-se", out)
        self.assertIn("doesn't recognize", out)
        self.assertIn("UNPARSED", self.memex("ctx", "harvest").stdout)
        self.memex("harvest", "--done", "weird-sess", "--result", "skipped")


class TestBackup(Sandbox):
    def test_concurrent_backups_leave_a_verified_bundle(self):
        from concurrent.futures import ThreadPoolExecutor
        dest = self.tmp / "concurrent"
        with ThreadPoolExecutor(max_workers=4) as pool:
            runs = [pool.submit(self.memex, "backup", "--to", dest, "--keep", "1") for _ in range(4)]
        for r in runs:
            self.assertEqual(r.result().returncode, 0, r.result().stderr)
        bundle, = dest.glob("*.bundle")
        self.assertEqual(self.git("bundle", "verify", bundle).returncode, 0)
        self.assertEqual(json.loads(text(self.V / ".memex/backup.json"))["path"], str(bundle))
        self.assertNotEqual(self.memex("backup", "--to", dest, "--keep", "-1").returncode, 0)
        self.assertTrue(bundle.exists())

    def test_prune_only_own_timestamped_bundles(self):
        dest = self.tmp / "shared"
        dest.mkdir()
        keep = ["My-Vault-Team-20251001-000000.bundle", "My-Vault-manual.bundle"]
        for name in keep:
            (dest / name).write_bytes(b"keep")
        old = dest / "My-Vault-20251001-000000-2.bundle"
        old.touch()
        r = self.memex("backup", "--to", dest, "--keep", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(old.exists())
        for name in keep:
            self.assertEqual((dest / name).read_bytes(), b"keep")
        self.assertEqual(len(list(dest.glob("*.bundle"))), 3)

    def test_bundle_restore_and_warnings(self):
        self.assertIn("! no backup yet", self.memex("doctor").stdout)
        self.assertIn("Backup: none yet", self.memex("context").stdout)
        dest = self.tmp / "backups"
        for _ in range(3):
            r = self.memex("backup", "--to", str(dest), "--keep", "2")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        bundles = sorted(dest.glob("*.bundle"))
        self.assertEqual(len(bundles), 2)
        restored = self.tmp / "restored"
        self.assertEqual(self.git("clone", "-q", str(bundles[-1]), str(restored), cwd=self.tmp).returncode, 0)
        self.assertIn("test: seed", self.git("log", "--format=%s", cwd=restored).stdout)
        self.assertIn("✓ last backup 0 day(s) ago", self.memex("doctor").stdout)
        self.assertNotIn("Backup:", self.memex("context").stdout)
        self.assertNotEqual(self.memex("backup", "--to", str(self.V / "outputs")).returncode, 0)


class TestRemoteDiagnostics(unittest.TestCase):
    def test_visibility_requires_an_explicit_authentication_challenge(self):
        from unittest.mock import patch
        sys.path.insert(0, str(SRC / "tools"))
        import remote
        url = "git@github.com:example/sample.git"
        challenge = "fatal: could not read Username for 'https://github.com': terminal prompts disabled\n"
        with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_PARAMETERS": "inherited",
                                     "GIT_ASKPASS": "inherited"}), patch.object(remote.ml, "git") as git:
            for rc, err, expected in [(0, "", "public"), (128, challenge, "private"),
                                      (128, "repository not found", "unknown"),
                                      (128, challenge.replace("github.com", "another.example"), "unknown"),
                                      (128, "invalid configuration", "unknown"),
                                      (124, challenge, "unknown")]:
                git.return_value = subprocess.CompletedProcess([], rc, "", err)
                self.assertEqual(remote.visibility(url), expected, err)
            self.assertEqual(git.call_args.args[-1], "https://github.com/example/sample.git")
            env = git.call_args.kwargs["env"]
            self.assertNotEqual(env.get("HOME"), os.environ.get("HOME"))
            self.assertEqual(env.get("GIT_CONFIG_GLOBAL"), os.devnull)
            self.assertFalse({"GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_ASKPASS"} & env.keys())
            self.assertEqual(remote.visibility("https://example.org:8443/user/project"), "unknown")
            self.assertEqual(git.call_args.args[-1], "https://example.org:8443/user/project")
            git.reset_mock()
            for url in ("git@ssh-alias:me/repo.git", "ssh://git@github.com:2222/me/repo.git",
                        "custom://example.org/project"):
                self.assertEqual(remote.visibility(url), "unknown")
            git.assert_not_called()

    def test_push_rechecks_public_and_inconclusive_results_before_sending(self):
        from unittest.mock import patch
        sys.path.insert(0, str(SRC / "tools"))
        import remote
        with tempfile.TemporaryDirectory() as path, patch.object(remote, "check_remotes"), \
                patch.object(remote.ml, "git") as git, patch.object(remote, "net_env"), \
                patch.object(remote, "visibility") as visibility:
            v = Path(path)
            git.return_value = subprocess.CompletedProcess([], 1, "", "")
            for cached, result in (("private", "unknown"), ("private", "public"), ("public", "public"),
                                   ("unknown", "unknown")):
                remote.save(v, url="git@github.com:example/sample.git", visibility=cached,
                            visibility_checked=remote.now())
                visibility.return_value = result
                with self.assertRaises(remote.VaultError):
                    remote.push(v)
                self.assertEqual(remote.load(v)["visibility"], result)
                self.assertFalse(any("push" in c.args for c in git.call_args_list))

    def test_ssh_cause_survives_generic_git_fatal(self):
        sys.path.insert(0, str(SRC / "tools"))
        import remote
        for cause in (
            "Bad owner or permissions on ssh_config",
            "Host key verification failed.",
            "git@example.com: Permission denied (publickey).",
            "ssh: Could not resolve hostname example.com: Temporary failure in name resolution",
        ):
            with self.subTest(cause=cause):
                stderr = cause + "\r\nfatal: Could not read from remote repository.\n"
                self.assertEqual(remote.short(stderr), cause)

    def test_hook_reason_and_fatal_fallback(self):
        sys.path.insert(0, str(SRC / "tools"))
        import remote
        self.assertEqual(remote.short("Permission denied\nMemex refused unsafe push\nfatal: failed"),
                         "Memex refused unsafe push")
        self.assertEqual(remote.short("fatal: unknown failure\nPlease check access"),
                         "fatal: unknown failure")


class TestRemote(Sandbox):
    """Machine A (the sandbox vault) and machine B (another HOME) syncing through one bare repository."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bare = cls.tmp / "remote.git"
        run(["git", "init", "-q", "--bare", "-b", "main", cls.bare], cls.tmp, cls.env)
        cls.home_b = cls.tmp / "home-b"
        cls.home_b.mkdir()
        cls.env_b = {**cls.env, "HOME": str(cls.home_b), "PATH": f"{cls.home_b}/.local/bin:{os.environ['PATH']}"}
        cls.VB = cls.tmp / "Vault B"

    def bare_log(self):
        return self.git("--git-dir", str(self.bare), "log", "--format=%s", "main", cwd=self.tmp).stdout

    def mb(self, *args, stdin=None):
        return self.memex(*args, stdin=stdin, cwd=self.VB, env=self.env_b)

    def test_a_unverified_attachment_cannot_send_vault(self):
        from unittest.mock import patch
        sys.path.insert(0, str(SRC / "tools"))
        import remote
        bare = self.tmp / "unverified.git"
        self.git("init", "-q", "--bare", "-b", "main", bare, cwd=self.tmp)
        with patch.dict(os.environ, self.env, clear=True), patch.object(remote, "visibility", return_value="unknown"):
            try:
                with self.assertRaises(remote.VaultError):
                    remote.attach(self.V, str(bare), yes=True)
                result = remote.attach(self.V, str(bare), yes=True, unverified=True)
                self.assertIn("pulls only", result)
                with self.assertRaises(remote.VaultError):
                    remote.push(self.V)
                r = self.git("push", "origin", "main", env={**self.env, "MEMEX_PUSH": "1"})
                self.assertIn("no successful remote privacy check", r.stderr)
                self.assertEqual(self.git("for-each-ref", cwd=bare).stdout, "")
            finally:
                remote.detach(self.V)

    def test_a_urls_and_refusals(self):
        sys.path.insert(0, str(SRC / "tools"))
        import remote
        for bad in ("https://me:ghp_secret@github.com/me/v.git", "https://me@github.com/me/v.git"):
            with self.assertRaises(Exception):
                remote.check_url(bad)
        self.assertEqual(remote.check_url("git@github.com:me/v.git"), "git@github.com:me/v.git")
        self.assertEqual(remote.https_form("git@github.com:Me/Vault.git"), "https://github.com/Me/Vault.git")
        self.assertEqual(remote.https_form("ssh://git@gitlab.com:22/me/v.git"), "https://gitlab.com/me/v.git")
        self.assertIsNone(remote.https_form(str(self.bare)))
        self.assertTrue(remote.same_repo("git@github.com:me/v.git", "https://github.com/me/v"))
        self.assertFalse(remote.same_repo("git@github.com:me/v.git", "git@github.com:me/w.git"))
        self.assertEqual(remote.visibility(str(self.bare)), "local")
        r = self.memex("remote", "set", "https://me:tok@github.com/me/v.git", "--yes")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("token", r.stderr)
        r = self.memex("remote", "set", str(self.bare))  # no terminal and no --yes
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--yes", r.stderr)
        self.assertEqual(self.git("remote").stdout.strip(), "")
        self.assertIn("local-only", self.memex("remote").stdout)

    def test_b_attach_push_and_pre_push(self):
        r = self.memex("remote", "set", str(self.bare), "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("attached", r.stdout)
        self.assertIn("test: seed", self.bare_log())
        self.assertEqual(self.git("ls-files", ".memex/remote.json").stdout, "")  # machine-local
        doc = self.memex("doctor")
        self.assertNotIn("✗", doc.stdout, doc.stdout)
        self.assertIn("remote origin →", doc.stdout)
        self.assertIn("off-machine copy", doc.stdout)
        note = self.memex("capture", "--title", "Local Checkpoint", stdin="local note\n").stdout.strip()
        local = self.memex("commit", "inbox: local checkpoint", "--local-only", "--only", note)
        self.assertEqual(local.returncode, 0, local.stderr)
        self.assertEqual(self.git("log", "-1", "--format=%s").stdout.strip(), "inbox: local checkpoint")
        self.assertNotIn("inbox: local checkpoint", self.bare_log())
        self.memex("capture", "--title", "Synced Note", "--domain", "learning", stdin="note\n")
        r = self.memex("commit", "inbox: synced note")
        self.assertIn("pushed to origin/main", r.stdout)
        self.assertIn("inbox: synced note", self.bare_log())
        self.assertIn("inbox: local checkpoint", self.bare_log())
        r = self.git("push", "origin", "main")  # raw pushes are refused, even to the attached remote
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("memex push", r.stderr)
        other = self.tmp / "other.git"
        self.git("init", "-q", "--bare", str(other), cwd=self.tmp)
        r = self.git("push", str(other), "main", env={**self.env, "MEMEX_PUSH": "1"})
        self.assertIn("pushes only to", r.stderr)
        leak = self.V / "wiki/learning/concepts/Leak.md"  # a secret that got past pre-commit stops at push
        leak.write_text(f"key {FAKE_KEY}\n")
        self.git("add", str(leak))
        self.git("commit", "-q", "--no-verify", "-m", "leak")
        self.assertIn("possible secrets", self.memex("push").stdout)
        self.assertNotIn("leak", self.bare_log())
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.assertIn("nothing to push", self.memex("push").stdout)

    def test_b_refuses_additional_and_rewritten_destinations(self):
        other = self.tmp / "additional.git"
        self.git("init", "-q", "--bare", str(other), cwd=self.tmp)
        for config in (["remote.origin.pushurl", str(self.bare), str(other)],
                       [f"url.{other}.pushInsteadOf", str(self.bare)]):
            key, *values = config
            try:
                for value in values:
                    self.git("config", "--add", key, value)
                r = self.memex("push")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("origin", r.stderr)
            finally:
                self.git("config", "--unset-all", key)

    def test_c_second_machine_joins_and_syncs(self):
        r = run(["bash", self.fw / "setup.sh", "--vault", self.VB, "--remote", self.bare, "--agents", "none"],
                self.tmp, self.env_b, stdin="")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("joined the vault", r.stdout)
        self.assertTrue((self.VB / PAGE).exists())
        self.assertIn(str(self.VB), (self.VB / "AGENTS.md").read_text())  # rendered for this machine
        self.assertNotIn("✗", self.mb("doctor").stdout)
        self.mb("capture", "--title", "From B", "--domain", "learning", stdin="b\n")
        self.assertIn("pushed", self.mb("commit", "inbox: from b").stdout)
        self.assertIn("Sync: pulled 1 commit(s)", self.memex("context").stdout)  # A's next session
        self.assertTrue(list((self.V / "inbox").glob("* From B.md")))
        for vault, memex, who in ((self.V, self.memex, "a"), (self.VB, self.mb, "b")):  # both append to the log
            log = vault / "wiki" / "log.md"
            log.write_text(log.read_text().rstrip("\n") + f"\n\n## [2026-10-01] note | from {who}\n")
            r = memex("commit", f"log: from {who}")
            self.assertIn("pushed", r.stdout, r.stdout + r.stderr)  # B's push is rejected, rebases (union merge), pushes
        self.assertIn("from a", (self.VB / "wiki/log.md").read_text())
        self.memex("pull")
        self.assertIn("from b", (self.V / "wiki/log.md").read_text())

    def test_d_conflict_is_reported_then_resolved(self):
        a, b = self.V / OTHER, self.VB / OTHER
        a.write_text(a.read_text().replace("Related:", "Related (A):"))
        self.assertIn("pushed", self.memex("commit", "edit: a").stdout)
        b.write_text(b.read_text().replace("Related:", "Related (B):"))
        r = self.mb("commit", "edit: b")
        self.assertIn("CONFLICT", r.stdout)
        self.assertIn("Related (B):", b.read_text())  # nothing changed here
        self.assertNotIn("<<<<<<<", b.read_text())
        self.assertIn("CONFLICT", self.mb("context").stdout)
        r = self.mb("pull", "--merge")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(OTHER, r.stdout)
        self.assertIn("<<<<<<<", b.read_text())
        r = self.mb("commit", "merge: sync")  # markers still in: refused
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("unresolved merge conflicts", r.stdout + r.stderr)
        b.write_text(re.sub(r"<<<<<<< [^\n]*\n(.*?)=======\n.*?>>>>>>> [^\n]*\n", r"\1", b.read_text(), flags=re.S)
                     .replace("Related (B):", "Related (A, B):"))
        r = self.mb("commit", "merge: sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("pushed", r.stdout)
        self.assertNotIn("✗", self.mb("doctor").stdout)
        self.memex("pull")
        self.assertIn("Related (A, B):", a.read_text())

    def test_e_offline_keeps_commits_local(self):
        away = self.tmp / "remote-away.git"
        shutil.move(str(self.bare), str(away))
        try:
            self.memex("capture", "--title", "Offline", "--domain", "learning", stdin="x\n")
            r = self.memex("commit", "inbox: offline")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("push failed", r.stdout)
            self.assertIn("Sync: offline", self.memex("context").stdout)
        finally:
            shutil.move(str(away), str(self.bare))
        self.assertIn("pushed", self.memex("commit", "retry").stdout)
        self.assertIn("inbox: offline", self.bare_log())

    def test_f_remove_makes_it_local_only_again(self):
        self.assertIn("local-only again", self.mb("remote", "remove").stdout)
        self.assertEqual(self.git("remote", cwd=self.VB).stdout.strip(), "")
        r = self.git("push", str(self.bare), "main", cwd=self.VB)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("local-only", r.stderr)


class TestMove(Sandbox):
    def test_move_repoints_everything(self):
        busy = self.tmp / "busy"
        busy.mkdir()
        (busy / "x").write_text("x")
        r = self.memex("move", str(busy), cwd=self.tmp)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("isn't empty", r.stderr)
        other = self.tmp / "repo"
        other.mkdir()
        self.git("init", "-q", cwd=other)
        self.assertIn("inside another git repository", self.memex("move", str(other / "v"), cwd=self.tmp).stderr)
        head = self.git("rev-parse", "HEAD").stdout
        dest = self.tmp / "Moved" / "Vault"
        r = self.memex("move", str(dest), cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(self.V.exists())
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=dest).stdout, head)
        self.assertEqual(Path(self.memex("path", cwd=self.tmp).stdout.strip()), dest)
        agents = (dest / "AGENTS.md").read_text()
        self.assertIn(str(dest), agents)
        self.assertNotIn(str(self.V), agents)
        allow = json.loads((self.home / ".claude/settings.json").read_text())["permissions"]["allow"]
        self.assertIn(f"Read(/{dest}/**)", allow)
        self.assertNotIn(f"Read(/{self.V}/**)", allow)
        codex = (self.home / ".codex/config.toml").read_text()
        self.assertIn(f'"{dest}"', codex)
        self.assertNotIn(f'"{self.V}"', codex)
        self.assertIn(str(dest), (self.home / ".claude/CLAUDE.md").read_text())
        self.assertNotIn("✗", self.memex("doctor", cwd=dest).stdout)


class TestUninstall(Sandbox):
    def uninstall(self, *args, env=None):
        return run([PY, self.fw / "tools" / "vault.py", "uninstall", *args], self.tmp, env or self.env, stdin="")

    def leftovers(self, vault=None, env=None):
        return run([PY, self.fw / "tools" / "vault.py", "leftovers", *(["--vault", vault] if vault else [])],
                   self.tmp, env or self.env)

    def test_a_keep_the_vault(self):
        self.assertNotEqual(self.leftovers().returncode, 0)  # wired up: plenty to find
        head = self.git("rev-parse", "HEAD").stdout
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("✓ no Memex wiring left", r.stdout)
        self.assertEqual(self.leftovers(self.V).returncode, 0)
        for gone in (".local/bin/memex", ".claude/skills/memex", ".agents/skills/memex", ".hermes/skills/memex",
                     ".codex/rules/memex.rules", ".config/memex"):
            self.assertFalse((self.home / gone).exists(), gone)
        self.assertNotIn("memex:begin", text(self.home / ".claude/CLAUDE.md"))
        self.assertNotIn(str(self.fw), text(self.home / ".claude/settings.json"))
        self.assertNotIn(str(self.V), text(self.home / ".codex/config.toml"))
        for empty in (".claude/settings.json", ".claude/CLAUDE.md", ".codex/AGENTS.md", ".agents"):
            self.assertFalse((self.home / empty).exists(), f"{empty}: held only Memex's lines, so it's removed")
        self.assertFalse((self.fw / ".git/hooks/pre-commit").exists())
        self.assertTrue((self.V / PAGE).exists())  # knowledge and history kept
        self.assertEqual(self.git("merge-base", "--is-ancestor", head.strip(), "HEAD").returncode, 0)
        for gone in ("AGENTS.md", "CLAUDE.md", ".claude/skills", ".memex/state.json", ".git/hooks/pre-commit"):
            self.assertFalse((self.V / gone).exists(), gone)
        self.assertIn("local-only", (self.V / ".git/hooks/pre-push").read_text())
        self.assertTrue(list((self.home / "Memex Backups").rglob("*.bundle")))

    def test_b_delete_the_vault(self):
        v2 = self.tmp / "Second Vault"
        r = run(["bash", self.fw / "setup.sh", "--vault", v2, "--agents", "all"], self.tmp, self.env, stdin="")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.uninstall("--delete-vault", "--confirm", "wrong name")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('--confirm "Second Vault"', r.stderr)
        self.assertTrue((v2 / ".memex/vault.json").exists())
        self.assertTrue((self.home / ".local/bin/memex").exists())  # nothing was changed
        claude_md, settings = self.home / ".claude/CLAUDE.md", self.home / ".claude/settings.json"
        claude_md.write_text("# My own instructions\n\n" + claude_md.read_text())  # the owner's lines must survive
        cfg = json.loads(settings.read_text())
        cfg["theme"] = "dark"
        cfg["permissions"]["allow"].append("Bash(ls *)")
        settings.write_text(json.dumps(cfg))
        r = self.uninstall("--delete-vault", "--confirm", "Second Vault")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(v2.exists())
        self.assertEqual(claude_md.read_text().strip(), "# My own instructions")
        self.assertEqual(json.loads(settings.read_text()), {"theme": "dark", "permissions": {"allow": ["Bash(ls *)"]}})
        bundles = list((self.home / "Memex Backups" / "Second-Vault").glob("*.bundle"))
        self.assertTrue(bundles)
        restored = self.tmp / "restored-v2"
        self.assertEqual(self.git("clone", "-q", str(bundles[0]), str(restored), cwd=self.tmp).returncode, 0)
        self.assertEqual(self.leftovers(v2).returncode, 0)

    def test_c_vault_already_deleted_by_hand(self):
        v3 = self.tmp / "Third Vault"
        r = run(["bash", self.fw / "setup.sh", "--vault", v3, "--agents", "all"], self.tmp, self.env, stdin="")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        shutil.rmtree(v3)
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("already gone", r.stdout)
        self.assertEqual(self.leftovers(v3).returncode, 0)


class TestAuditAdapters(unittest.TestCase):
    """Small parser fixtures: no installed agents, model calls or real transcripts."""

    def setUp(self):
        sys.path.insert(0, str(SRC / "tools"))
        import audit
        self.audit = audit
        self.tmp = Path(tempfile.mkdtemp(prefix="memex-audit-test-"))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def fixture(self, calls, extra=(), name="codex.jsonl", sid="same-session"):
        lines = [{"type": "session_meta", "timestamp": "2026-09-30T10:00:00Z",
                  "payload": {"id": sid, "cwd": str(self.tmp / "code")}}]
        for i, (tool, args, output) in enumerate(calls):
            lines.append({"type": "response_item", "timestamp": f"2026-09-30T10:{i + 1:02d}:00Z",
                          "payload": {"type": "custom_tool_call" if tool == "exec" else "function_call",
                                      "name": tool, "call_id": f"t{i}", "input": args} if tool == "exec" else
                          {"type": "function_call", "name": tool, "call_id": f"t{i}", "arguments": json.dumps(args)}})
            if output is not None:
                lines.append({"type": "response_item", "timestamp": f"2026-09-30T10:{i + 1:02d}:01Z",
                              "payload": {"type": "function_call_output", "call_id": f"t{i}", "output": output}})
        lines += list(extra)
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(l) + "\n" for l in lines))
        return path

    def measured(self, path):
        s = self.audit.parse(path, "codex")
        s.update(kind="work", tools_unique=s["tools"], usage_unique=s["usage"])
        return s, self.audit.measure([s], self.tmp)

    def test_native_events_cover_helpers_without_double_counting_preview_or_retries(self):
        def event(key, command, output, code=0):
            return {"type": "event_msg", "timestamp": "2026-09-30T10:01:00Z",
                    "payload": {"type": "item_completed", "item": {
                        "type": "CommandExecution", "id": key, "command": ["bash", "-lc", command],
                        "aggregated_output": output, "exit_code": code}}}
        capture = 'memex capture --title "Retry policy"'
        receipt = "inbox/Retry policy.md"
        done = event("e2", capture, receipt)
        path = self.fixture([("exec", 'await tools.exec_command({cmd:"memex search retry"})', "preview")], [
            event("e0", "memex search retry", "1 match"),
            event("e1", capture, receipt, 1), done, done,
            event("e3", "memex read 'Retry policy'", "<!-- wiki/Retry policy.md -->")])
        s, m = self.measured(path)
        self.assertEqual((m["queries"], m["reads"], m["captures"], m["unconfirmed_captures"]), (1, 1, 1, 1))
        self.assertEqual([t["id"] for t in s["tools"] if t["memex"]], ["e0", "e1", "e2", "e3"])

    def test_source_phrase_is_measured_separately_from_claim_and_filenames(self):
        from evaluation import contains_evidence
        claim = {"text": "Delivery is delayed. [[Courier Manual]]", "sources": [
            {"line": 19, "text": "Allow two days. [[Holiday Notice|src]]"}]}
        self.assertTrue(contains_evidence(claim, "Delivery"))
        self.assertFalse(contains_evidence(claim, "Delivery", source_only=True))
        self.assertFalse(contains_evidence(claim, "Courier Manual"))
        self.assertTrue(contains_evidence(claim, "two days", source_only=True))
        self.assertFalse(contains_evidence(claim, "Holiday Notice", source_only=True))

    def test_interactive_follow_through(self):
        import memory_audit
        def message(role, text):
            return {"type": "response_item", "payload": {"type": "message", "role": role, "content": text}}
        show = "## Memex: pages that match this request\n- [[Project]] (system) linked to [[Other]]"
        s, _ = self.measured(self.fixture([
            ("exec_command", {"cmd": "memex read Project"}, "<!-- wiki/Project.md -->"),
            ("exec_command", {"cmd": "memex capture --title Note"}, "inbox/Note.md")],
            [message("user", "What about this project?"), message("developer", show)]))
        empty, _ = self.measured(self.fixture([], [message("user", "# AGENTS.md instructions for X")], sid="empty"))
        for path, body in (("raw/Note.md", "raw"), ("wiki/Project.md", "- Fact [[Note|src]]")):
            p = self.tmp / path
            p.parent.mkdir(exist_ok=True)
            p.write_text(body)
        (self.tmp / ".memex").mkdir()
        (self.tmp / ".memex/vault.json").write_text("{}")
        rows = [s, empty, dict(s, sid="auto", automation=True), dict(s, sid="child", subagent=True)]
        m = memory_audit.interactive(rows, self.tmp)
        self.assertEqual((m["sessions"], m["lookup"], m["prompt"], m["confirmed"], m["sources"]["linked"]),
                         (1, 1, 1, 1, 1))
        self.assertEqual(m["sources"]["inbox"], 0)
        self.assertNotIn("What about", json.dumps(m))

    def test_partial_capture_does_not_hide_other_decisions_in_one_thread(self):
        import memory_audit

        def owner(at, text):
            return {"type": "response_item", "timestamp": f"2026-09-30T10:0{at}:00Z",
                    "payload": {"type": "message", "role": "user", "content": text}}
        turns = [owner(0, "I prefer dark themes"), owner(2, "Let's switch back to the official package"),
                 owner(3, "Run the checks")]
        s, _ = self.measured(self.fixture([("exec_command", {"cmd": "memex capture --title Theme"},
                                            "inbox/Theme.md")], turns))
        (self.tmp / ".memex").mkdir()
        (self.tmp / ".memex/vault.json").write_text("{}")
        metric = memory_audit.interactive([s, dict(s, tools_unique=[])], self.tmp)
        self.assertEqual((metric["decision_turns"], metric["decision_without_receipt"]), (2, 1))
        self.assertIn("decision", metric["review"][0]["reason"])
        self.assertNotIn("official package", json.dumps(metric))
        # An ordinary follow-up does not turn a confirmed save into a review lead.
        s, _ = self.measured(self.fixture([("exec_command", {"cmd": "memex capture --title Theme"},
                                            "inbox/Theme.md")], [turns[0], turns[2]]))
        self.assertFalse(memory_audit.interactive([s], self.tmp)["review"])

    def test_exit_codes_in_page_text_are_not_shell_metadata(self):
        page = '<!-- wiki/Guide.md -->\nExample: {"exit_code": 1, "session_id": 123}'
        s, _ = self.measured(self.fixture([
            ("exec_command", {"cmd": "memex read Guide"}, {"exit_code": 0, "output": page})]))
        self.assertFalse(s["tools"][0]["failed"])
        self.assertFalse(s["tools"][0]["pending"])

    def test_quoted_text_and_failed_shell_commands_are_not_captures(self):
        import sessions
        fake = "inbox/Example.md"
        self.assertEqual(sessions.memex_ops("sed -n '/memex capture/,+2p' x; echo 'memex read X'"), [])
        self.assertEqual(sessions.memex_ops("cat <<'EOF'\nmemex capture --title Foo\nEOF\n# memex read X"), [])
        self.assertEqual(sessions.memex_ops('A=1 python3 "/My Tools/memex.py" search q && memex read Q'),
                         ["search", "read"])
        path = self.fixture([
            ("exec_command", {"cmd": "echo 'memex capture --title Example'"}, fake),
            ("exec_command", {"cmd": "memex capture --title Example"}, json.dumps({"exit_code": 1, "output": fake})),
            ("exec_command", {"cmd": "memex capture --title Other"}, "Process running with session ID 100"),
            ("write_stdin", {"session_id": 100}, "Process exited with code 1\n" + fake)])
        _, m = self.measured(path)
        self.assertEqual((m["captures"], m["unconfirmed_captures"]), (0, 2))

    def test_capture_funnel_reports_unrecovered_turns_without_leaking_text(self):
        import memory_audit
        denied = "OSError: [Errno 30] Read-only file system"
        s, _ = self.measured(self.fixture([
            ("exec_command", {"cmd": 'memex capture --title "First secret"'}, denied),
            ("exec_command", {"cmd": 'memex capture --title "First secret"'}, "inbox/Done.md"),
            ("exec_command", {"cmd": 'memex capture --title "Second secret"'}, denied)],
            [{"type": "response_item", "payload": {"type": "message", "role": "user",
                                                "content": "Remember this finding"}}]))
        (self.tmp / ".memex").mkdir()
        (self.tmp / ".memex/vault.json").write_text("{}")
        m = memory_audit.interactive([s], self.tmp)
        self.assertEqual((m["attempts"], m["write_denied"], m["retried"], m["receipts"]), (3, 2, 1, 1))
        self.assertEqual(m["capture_without_cue"], 0)
        self.assertEqual(m["review"][0]["reason"], "capture unconfirmed")
        self.assertNotIn("secret", json.dumps(m))
        self.assertEqual(m["sources"]["unresolved"], 1)

    def test_harvest_redacts_before_truncating_and_reopens_only_grown_threads(self):
        import sessions
        path = self.fixture([("exec_command", {"cmd": "x" * 285 + " " + FAKE_KEY}, "")], [
            {"type": "response_item", "payload": {"type": "message", "role": role, "content": text}}
            for role, text in (("user", "x" * 590 + " " + FAKE_KEY), ("assistant", "x" * 890 + " " + FAKE_KEY))])
        rec = dict(event="session", agent="codex", session_id="thread", transcript_path=str(path))
        digest = sessions.digest(path)
        _, rendered, labels = sessions.render(rec, digest, "learning")
        self.assertIn("AWS access key", labels)
        self.assertNotIn(FAKE_KEY[:8], rendered)
        self.assertEqual(digest["last"], "2026-09-30T10:01:00Z")  # the tool call; untimed records keep it
        sessions.append(self.tmp, rec)
        sessions.mark(self.tmp, "thread", "skipped", digest["last"])
        sessions.append(self.tmp, dict(rec, transcript_path=""))  # the thread was closed again, nothing new
        with path.open("a") as stream:  # the app appends untimed metadata on reopening
            stream.write(json.dumps({"type": "custom-title", "title": "x"}) + "\n")
        self.assertTrue(sessions.load(self.tmp)[0]["harvested"])
        with path.open("a") as stream:
            stream.write(json.dumps({"type": "response_item", "timestamp": "2026-09-30T12:00:00Z", "payload": {
                "type": "message", "role": "user", "content": "One more finding"}}) + "\n")
        new = sessions.load(self.tmp)[0]
        self.assertFalse(new["harvested"])
        self.assertEqual(new["transcript_path"], str(path))
        # A harvest recorded before `upto` existed compares with its own (local) time, days apart here.
        for marked, reopened in (("2026-10-05T00:00:00", False), ("2026-09-29T00:00:00", True)):
            sessions.append(self.tmp, {"event": "harvested", "ts": marked, "session_id": "thread", "result": "filed"})
            sessions.append(self.tmp, rec)
            self.assertEqual(not sessions.load(self.tmp)[0]["harvested"], reopened, marked)

    def test_digest_keeps_transcript_markdown_inside_its_turn(self):
        import sessions
        from markdown_notes import headings, section
        answer = "```text\n" + "## not a heading\n" * 80 + "```\nDone."  # clipped inside the fence
        path = self.fixture([], [{"type": "response_item", "payload": {"type": "message", "role": role,
                                                                       "content": text}}
                                 for role, text in (("user", "## Plan\nfirst"), ("assistant", answer),
                                                    ("user", "second"), ("assistant", "~~~~\nunclosed"))])
        rec = dict(event="session", agent="codex", session_id="fence", transcript_path=str(path))
        _, text, _ = sessions.render(rec, sessions.digest(path), "learning")
        self.assertEqual([h.title for h in headings(text.splitlines()) if h.title.startswith(("Turn", "Plan", "not"))],
                         ["Turn 1", "Turn 2"])
        self.assertIn("**Agent:**\n> ```text\n> ## not a heading", text)
        self.assertIn("…\n> ```\n\n## Turn 2", text)  # closed with the same marker
        self.assertIn("> ~~~~\n> unclosed\n> ~~~~", text)
        self.assertIn("> second", section(text, "Turn 2"))
        self.assertEqual(sessions.quote("```ls``` lists\n```\nx\n```"), "> ```ls``` lists\n> ```\n> x\n> ```")

    def test_short_sessions_with_memory_requests_or_changes_survive_triage(self):
        import sessions
        def message(text):
            return {"type": "response_item", "payload": {"type": "message", "role": "user", "content": text}}
        for prompt, keep in (("Please remember this preference", True), ("Save this to my wiki", True),
                             ("Add the retry decision to Memex", True), ("include it in our wiki", True),
                             ("save it in memory for next time", True),
                             ("Keep this repository private.", True), ("Don't publish my project.", True),
                             ("Please keep running the tests", False), ("Check memex for the retry policy", False),
                             ("Add a memory cache to the service", False),
                             ("# AGENTS.md instructions for X\nUse Memex", False), ("Thanks!", False)):
            d = sessions.digest(self.fixture([], [message(prompt)]))
            self.assertEqual(sessions.worthwhile(d, 5), keep, prompt)
        self.assertFalse(sessions.MEMORY_CUE.search("I don't remember that flag"))
        event = {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "FileChange", "status": "completed", "changes": {"src/a.rs": {"type": "add"}}}}}
        changed = sessions.digest(self.fixture([], [message("Fix this"), event]))
        self.assertTrue(sessions.worthwhile(changed, 5))
        self.assertEqual(changed["files"], ["src/a.rs"])
        call = {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "functions.exec",
                "input": 'await tools.exec_command({cmd:"memex capture --title Missing"})'}}
        attempted = sessions.digest(self.fixture([], [message("A finding"), call]))
        self.assertTrue(attempted["attempted"])
        self.assertTrue(sessions.worthwhile(attempted, 5))

    def test_only_the_owners_words_count_as_prompts(self):
        import sessions
        cue = "Please remember this preference"

        def user(text, **flags):
            return {"type": "user", "timestamp": "2026-09-30T10:00:00Z", "sessionId": "s", "cwd": str(self.tmp),
                    "message": {"role": "user", "content": text}, **flags}
        machine = [user("This session is being continued. " + cue, isCompactSummary=True),
                   user(cue, origin={"kind": "task-notification"}), user(cue, turnOrigin="host_synthetic"),
                   user("[Request interrupted by user for tool use]")]
        path = self.tmp / "claude.jsonl"
        for typed, prompts in (([], []), ([user("Fix the build", origin={"kind": "human"}, turnOrigin="human")],
                                         ["Fix the build"])):
            path.write_text("".join(json.dumps(r) + "\n" for r in machine + typed))
            d = sessions.digest(path)
            self.assertEqual((d["prompts"], d["memory_cue"]), (prompts, False))
            self.assertEqual(self.audit.parse(path, "claude").get("has_prompt", False), bool(prompts))

    def test_malformed_or_archived_session_is_not_silently_lost(self):
        import sessions
        from unittest.mock import patch
        path = self.fixture([], name="home/sessions/2026/09/30/rollout-test.jsonl")
        archived = self.tmp / "home/archived_sessions" / path.name
        archived.parent.mkdir()
        path.rename(archived)
        with patch.dict(os.environ, {"CODEX_HOME": str(self.tmp / "home")}):
            self.assertEqual(sessions.transcript_path(path), archived)
            self.assertTrue(sessions.digest(self.tmp / "elsewhere" / path.name)["missing"])
            for invalid in ("{broken", '{"unknown": 1}'):
                archived.write_text(invalid + "\n")
                d = sessions.digest(path)
                self.assertTrue(d["unparsed"])
                self.assertTrue(sessions.worthwhile(d, 5))
            archived.unlink()
            archived.symlink_to(self.fixture([]))
            self.assertTrue(sessions.digest(path)["missing"])

    def test_packed_transcript_and_latest_harvest_turn(self):
        import sessions
        path = self.fixture([], [
            {"type": "response_item", "payload": {"type": "message", "role": role, "content": text}}
            for i in range(24) for role, text in (("user", f"question {i}"), ("assistant", f"answer {i}"))])
        digest = sessions.digest(path)
        self.assertEqual(len(digest["turns"]), sessions.MAX_PROMPTS)
        self.assertEqual(digest["turns"][0]["prompt"], "question 0")
        self.assertEqual(digest["turns"][-1], {"number": 24, "prompt": "question 23", "answer": "answer 23"})
        packed = path.with_suffix(".jsonl.zst")
        path.rename(packed)
        self.assertTrue(sessions.digest(path)["unparsed"])
        if sessions.zstd:
            packed.write_bytes(sessions.zstd.compress(packed.read_bytes()))
            self.assertEqual(sessions.digest(path), digest)
            self.assertEqual(self.audit.parse(packed, "codex")["sid"], "same-session")

    def test_codex_direct_calls_and_modern_usage(self):
        extra = [
            {"type": "response_item", "payload": {"type": "message", "role": "developer", "content": [
                {"type": "input_text", "text": "## Memex: pages that match this request\n- [[Payments API]]"}]}},
            {"type": "token_usage_record", "timestamp": "2026-09-30T10:05:00Z", "payload": {
                "response_id": "r1", "usage": {"input_tokens": 100, "cached_input_tokens": 80,
                                                "output_tokens": 10, "reasoning_output_tokens": 4}}},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {
                "total_token_usage": {"input_tokens": 9999, "output_tokens": 999}}}},
        ]
        s, m = self.measured(self.fixture([
            ("exec_command", {"cmd": "memex search invoice"}, "No matches for 'invoice'"),
            ("shell", {"command": ["bash", "-lc", 'memex read "Payments API"']},
             "<!-- wiki/engineering/systems/Payments API.md -->\npage"),
            ("exec_command", {"cmd": "memex capture --title 'Invoice UTC fix'"}, "inbox/Invoice UTC fix.md\n"),
        ], extra))
        self.assertEqual((m["sessions"], m["queries"], m["reads"], m["captures"]), (1, 1, 1, 1))
        self.assertEqual((m["zero_hit_pct"], m["search_then_read_sessions"], m["recall_opened_pct"]), (100.0, 1, 100.0))
        self.assertEqual(s["usage"]["r1"]["in"], 100)  # cached tokens already included
        self.assertEqual(s["usage"]["r1"]["out"], 10)  # reasoning already included

    def test_codex_code_mode_bundles_and_capture_outcomes(self):
        code = "; ".join("await tools.exec_command({cmd:" + json.dumps(cmd) + "})" for cmd in (
            "memex search retry", 'memex read "Payments API"; memex read "Retry Budget"',
            'memex capture --title "Retry jitter fixed"'))
        output = json.dumps([{"output": "No matches for retry"}, {"output": "page"},
                             {"output": "inbox/Retry jitter fixed.md\n", "exit_code": 0}])
        _, m = self.measured(self.fixture([("exec", code, [{"type": "text", "text": output}])]))
        self.assertEqual((m["queries"], m["reads"], m["captures"], m["search_then_read_sessions"]), (1, 2, 1, 1))
        self.assertEqual(m["captures_per_read"], 0.5)
        _, m = self.measured(self.fixture([
            ("exec_command", {"cmd": "memex capture --title 'Refused capture'"}, "capture refused: Memex may already have this"),
            ("exec_command", {"cmd": "memex capture --title 'Failed capture'"}, "permission denied"),
            ("exec_command", {"cmd": "memex capture --title 'Pending capture'"}, None),
        ]))
        self.assertEqual((m["captures"], m["gate_refusals"], m["incomplete_memex_calls"], m["unconfirmed_captures"]), (0, 1, 1, 1))

    def test_codex_async_result_is_attached_to_original_call(self):
        _, m = self.measured(self.fixture([
            ("exec_command", {"cmd": "memex capture --title 'Finished capture'"},
             json.dumps({"session_id": 42, "output": "", "exit_code": None})),
            ("write_stdin", {"session_id": 42, "chars": ""},
             json.dumps({"output": "inbox/Finished capture.md\n", "exit_code": 0})),
        ]))
        self.assertEqual((m["captures"], m["incomplete_memex_calls"]), (1, 0))

    def test_codex_yielded_cells_keep_concurrent_results_separate(self):
        def envelope(status, content=""):
            return "Script " + status + "\nWall time 0.1 seconds\nOutput:\n" + content

        def launch(name, cell):
            code = 'await tools.exec_command({cmd:"memex capture --title ' + name + '"})'
            return "exec", code, envelope("running with cell ID " + cell)

        s, m = self.measured(self.fixture([
            launch("One", "g4:1"), launch("Two", "g4:2"), launch("Three", "g4:3"),
            ("wait", {"cell_id": "g4:1"}, envelope("running with cell ID g4:1")),
            ("wait", {"cell_id": "g4:2"}, envelope("failed", "inbox/Two.md")),
            ("wait", {"cell_id": "unknown"}, envelope("completed", "inbox/Other.md")),
            ("wait", {"cell_id": "g4:1"}, [{"type": "input_text", "text": envelope("completed", "inbox/One.md")}]),
        ]))
        self.assertEqual((m["captures"], m["incomplete_memex_calls"], m["unconfirmed_captures"]), (1, 1, 1))
        self.assertEqual([self.audit.receipts(t) for t in s["tools"] if t["memex"]], [["One.md"], [], []])
        self.assertTrue(s["tools"][1]["failed"])
        self.assertTrue(s["tools"][2]["pending"])

    def test_yielded_wrapper_and_native_event_count_one_execution(self):
        code = 'await tools.exec_command({cmd:"memex search relay"})'
        launch = "Script running with cell ID a:1\nWall time 0.0 seconds\nOutput:\n"
        done = "Script completed\nWall time 0.1 seconds\nOutput:\nNo matches for 'relay' in wiki"
        event = {"type": "event_msg", "timestamp": "2026-09-30T10:01:30Z", "payload": {
            "type": "item_completed", "item": {"id": "e1", "type": "CommandExecution",
            "command": "memex search relay", "exit_code": 0, "aggregated_output": "No matches for 'relay' in wiki"}}}
        s, m = self.measured(self.fixture([("exec", code, launch), ("wait", {"cell_id": "a:1"}, done)], [event]))
        self.assertEqual(m["queries"], 1)
        self.assertEqual([t["id"] for t in s["tools"] if t["memex"]], ["e1"])
        dynamic = 'await tools.exec_command({cmd:load("command")})'
        calls = [("exec", dynamic, launch), ("wait", {"cell_id": "a:1"}, done)]
        observed, _ = self.measured(self.fixture(calls, [event]))
        self.assertEqual(observed["warnings"], [])
        unknown, _ = self.measured(self.fixture(calls))
        self.assertEqual(len(unknown["warnings"]), 1)
        overlapping = [calls[0], ("exec", dynamic, launch.replace("a:1", "b:2")), calls[1],
                       ("wait", {"cell_id": "b:2"}, done)]
        observed, _ = self.measured(self.fixture(overlapping, [dict(event, timestamp="2026-09-30T10:02:30Z")]))
        self.assertEqual(len(observed["warnings"]), 2)

    def test_yielded_cell_can_start_a_separate_pending_process(self):
        code = 'await tools.exec_command({cmd:"memex capture --title Retry"})'
        _, m = self.measured(self.fixture([
            ("exec", code, "Script running with cell ID a:2\nWall time 0.0 seconds\nOutput:\n"),
            ("wait", {"cell_id": "a:2"}, "Script completed\nWall time 0.1 seconds\nOutput:\n"
                                        "Process running with session ID 54"),
            ("write_stdin", {"session_id": 54}, "Process exited with code 0\ninbox/Retry.md"),
            ("write_stdin", {"session_id": 54}, "Process exited with code 1"),
        ]))
        self.assertEqual((m["captures"], m["incomplete_memex_calls"]), (1, 0))

    def test_codex_legacy_usage_deltas_not_cumulative_sum(self):
        extra = [{"type": "event_msg", "timestamp": f"2026-09-30T10:0{i}:00Z", "payload": {
            "type": "token_count", "info": {"total_token_usage": {"input_tokens": inp, "output_tokens": out}}}}
                 for i, (inp, out) in enumerate(((100, 10), (100, 10), (180, 30)))]
        s, _ = self.measured(self.fixture([], extra))
        self.assertEqual(sum(u["in"] for u in s["usage"].values()), 180)
        self.assertEqual(sum(u["out"] for u in s["usage"].values()), 30)

    def test_audit_discovery_resume_agent_namespaces_and_coverage(self):
        from unittest.mock import patch
        codex = self.tmp / "codex-home"
        original = self.fixture([("exec_command", {"cmd": "memex search retry"}, "No matches for retry")],
                                name="codex-home/sessions/a.jsonl")
        resumed = codex / "archived_sessions/resumed.jsonl"
        resumed.parent.mkdir(parents=True)
        resumed.write_text(original.read_text())
        (codex / "sessions/unknown.jsonl").write_text('{"unknown": 1}\n')
        (codex / "sessions/changed-shape.jsonl").write_text(json.dumps({
            "type": "event_msg", "payload": {"type": "token_count", "info": "unsupported shape"}}) + "\n")
        original.write_text(original.read_text() + 'not-json\n')
        claude = self.tmp / "claude"
        claude.mkdir()
        (claude / "a.jsonl").write_text("\n".join(json.dumps(x) for x in [
            {"type": "assistant", "sessionId": "same-session", "cwd": str(self.tmp / "code"),
             "timestamp": "2026-09-30T10:00:00Z", "message": {"content": [
                 {"type": "tool_use", "id": "t0", "name": "Bash", "input": {"command": "memex search retry"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t0", "content": "No matches for retry"}]}},
        ]))
        coverage = {}
        with patch.dict(os.environ, {"CODEX_HOME": str(codex), "MEMEX_TRANSCRIPTS": str(claude), "MEMEX_CODEX_TRANSCRIPTS": ""}):
            ss = self.audit.load(self.tmp / "vault", self.audit.ts("2026-09-30"), self.audit.ts("2026-10-01"), coverage)
        m = self.audit.measure(ss, self.tmp)
        self.assertEqual((m["sessions"], m["queries"]), (2, 2))
        self.assertEqual((coverage["unsupported"], coverage["parse_warnings"]), (2, 1))
        self.assertEqual(len(ss), 3)  # two Codex transcript copies, one logical session

    def test_prompt_hook_upgrade_and_removal_preserve_unrelated_handlers(self):
        import integrate
        unrelated = {"hooks": [{"type": "command", "command": "owner-policy"}]}
        hooks = {"UserPromptSubmit": [unrelated]}
        previous = integrate.merge_hooks(hooks, [], integrate.CODEX_MATCHER, "codex")
        integrate.merge_hooks(hooks, previous, integrate.CODEX_MATCHER, "codex")
        prompt = hooks["UserPromptSubmit"]
        self.assertEqual(len(prompt), 2)
        self.assertEqual(prompt[0], unrelated)
        self.assertIn("hook prompt", prompt[1]["hooks"][0]["command"])
        self.assertEqual(hooks["SessionEnd"][0]["hooks"][0]["timeout"], 3)
        integrate.merge_hooks(hooks, previous, integrate.CODEX_MATCHER, "codex", remove=True)
        self.assertEqual(hooks, {"UserPromptSubmit": [unrelated]})


class TestSkills(unittest.TestCase):
    """Skills and docs must only use commands and flags that exist (no sandbox needed)."""

    def test_memex_commands_in_skills_exist(self):
        usage = subprocess.run([PY, SRC / "tools" / "memex.py", "--help"], capture_output=True, text=True).stdout
        commands = set(re.search(r"\{([a-z,]+)\}", usage).group(1).split(","))
        files = list((SRC / "skills").glob("*/SKILL.md")) + list((SRC / ".claude" / "skills").glob("*/SKILL.md")) + \
            [SRC / "tools" / "memex.SKILL.md", SRC / "schema" / "AGENTS.md.tmpl", SRC / "README.md"]
        for f in files:
            for cmd in re.findall(r"`memex ([a-z]+)", f.read_text()):
                self.assertIn(cmd, commands, f"{f.relative_to(SRC)} uses unknown `memex {cmd}`")

    def test_setup_skill_matches_setup_sh(self):
        skill = SRC / ".claude" / "skills" / "memex-setup" / "SKILL.md"
        self.assertTrue(skill.exists())
        self.assertTrue(skill.read_text().startswith("---\nname: memex-setup\n"))
        self.assertEqual(os.readlink(SRC / ".agents" / "skills"), "../.claude/skills")
        setup = (SRC / "setup.sh").read_text()
        used = set()
        for doc in (skill, SRC / "README.md", SRC / ".claude" / "skills" / "memex-uninstall" / "SKILL.md"):
            for m in re.finditer(r"bash setup\.sh([^`#\n)]*)", doc.read_text()):
                used |= set(re.findall(r"(--[a-z-]+)", m.group(1).split("--uninstall")[0]))
        self.assertIn("--vault", used)
        for flag in used:
            self.assertIn(f"{flag})", setup, f"docs use unknown setup.sh flag {flag}")


class TestIntegration(Sandbox):
    def test_settings_replacement_is_atomic_and_preserves_mode(self):
        from unittest.mock import patch
        import integrate
        original = self.tmp / "settings.json"
        original.write_text('{"previous": true}\n')
        original.chmod(0o640)
        linked = self.tmp / "linked.json"
        linked.symlink_to(original)
        with patch("os.fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                integrate.write(linked, "{}\n")
        self.assertEqual(json.loads(original.read_text()), {"previous": True})
        self.assertEqual(list(self.tmp.glob(".memex-*.tmp")), [])
        integrate.write(linked, "{}\n")
        self.assertTrue(linked.is_symlink())
        self.assertEqual(original.stat().st_mode & 0o777, 0o640)
        self.assertEqual(original.read_text(), "{}\n")

    def test_drop_only_edits_workspace_roots_and_keeps_table_options(self):
        from unittest.mock import patch
        import integrate
        home = self.tmp / "dotfiles"
        cp = home / ".codex/config.toml"
        cp.parent.mkdir(parents=True)
        other = '[unrelated]\nwritable_roots = ["/old"]\n'
        option = '[sandbox_workspace_write]\nnetwork_access = false\n'
        with patch.object(integrate, "HOME", home):
            cp.write_text(other + option.replace("]\n", ']\nwritable_roots = ["/old"]\n', 1))
            self.assertTrue(integrate.codex_drop("/old"))
            self.assertEqual(cp.read_text(), other + option)
            cp.write_text('[sandbox_workspace_write]\nwritable_roots = ["/a,b", "/a", "/old"]\n')
            self.assertTrue(integrate.codex_drop("/old"))
            self.assertIn('["/a,b", "/a"]', cp.read_text())
            for roots in ("['/mine']", '["/a,b" , "/else" ]'):
                cp.write_text(f"[sandbox_workspace_write]\nwritable_roots = {roots}\n" + other)
                with patch.object(integrate, "V", "/old"):
                    integrate.codex_config()
                self.assertIn('"/old"', cp.read_text().split("[unrelated]")[0])
                self.assertTrue(integrate.codex_drop("/old"))
                self.assertNotIn('"/old"', cp.read_text().split("[unrelated]")[0])
                self.assertIn(other, cp.read_text())
                self.assertIn("'/mine'" if "mine" in roots else '"/a,b", "/else"', cp.read_text())
            if sys.version_info >= (3, 11):
                invalid = '[sandbox_workspace_write]\nwritable_roots = ["/old"]\nkey =\n'
                cp.write_text(invalid)
                self.assertFalse(integrate.codex_drop("/old"))
                self.assertEqual(cp.read_text(), invalid)

    def test_session_start_refreshes_stale_agent_instructions(self):
        skill, md = self.home / ".claude/skills/memex/SKILL.md", self.home / ".claude/CLAUDE.md"
        fresh_skill, fresh_md = skill.read_text(), md.read_text()
        skill.write_text("an old skill\n")
        md.write_text("# Mine\nkeep me\n\n" + fresh_md.replace("on your own initiative", "OLD TEXT") + "\n# After\nmine too\n")
        r = self.memex("hook", "session-start", stdin=json.dumps({"cwd": str(self.tmp)}), cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("skill", r.stdout)  # hook output is agent context: the refresh stays silent
        self.assertEqual(skill.read_text(), fresh_skill)
        text = md.read_text()
        self.assertNotIn("OLD TEXT", text)
        self.assertTrue(text.startswith("# Mine\nkeep me\n\n<!-- memex:begin"), text)  # replaced in place
        self.assertTrue(text.endswith("# After\nmine too\n"), text)
        before = md.stat().st_mtime_ns
        self.memex("hook", "session-start", stdin=json.dumps({"cwd": str(self.tmp)}), cwd=self.tmp)
        self.assertEqual(md.stat().st_mtime_ns, before)  # nothing to do: not rewritten
        other = self.tmp / "Other Vault"
        shutil.copytree(self.V, other, symlinks=True)
        try:
            skill.write_text("an old skill\n")
            r = self.memex("hook", "session-start", stdin=json.dumps({"cwd": str(self.tmp)}), cwd=self.tmp,
                           env={**self.env, "MEMEX_VAULT": str(other)})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(skill.read_text(), "an old skill\n")  # another vault in use: never repoint agents
            self.assertEqual(md.stat().st_mtime_ns, before)
        finally:
            shutil.rmtree(other)

    def test_agent_wiring(self):
        shim = (self.home / ".local/bin/memex").read_text()
        self.assertIn(str(self.fw / "tools" / "memex.py"), shim)
        self.assertIn(str(self.V), (self.home / ".claude/skills/memex/SKILL.md").read_text())
        self.assertIn("memex:begin", (self.home / ".claude/CLAUDE.md").read_text())
        allow = json.loads((self.home / ".claude/settings.json").read_text())["permissions"]["allow"]
        self.assertIn(f"Read(/{self.V}/**)", allow)
        self.assertFalse([e for e in allow if e.startswith("Edit(")], allow)  # other projects write via memex capture
        self.assertNotIn("small direct fix", (self.home / ".claude/CLAUDE.md").read_text().lower())
        codex = (self.home / ".codex/config.toml").read_text()
        self.assertIn(f'[projects."{self.V}"]', codex)
        self.assertIn("memex:begin", (self.home / ".hermes/config.yaml").read_text())
        hooks = json.loads((self.home / ".claude/settings.json").read_text())["hooks"]
        self.assertIn("hook session-start", hooks["SessionStart"][0]["hooks"][0]["command"])
        self.assertIn("hook session-end --agent claude", hooks["SessionEnd"][0]["hooks"][0]["command"])
        self.assertEqual(hooks["SessionEnd"][0]["hooks"][0]["timeout"], 10)
        codex_hooks = json.loads((self.home / ".codex/hooks.json").read_text())["hooks"]
        self.assertIn("hook session-end --agent codex", codex_hooks["SessionEnd"][0]["hooks"][0]["command"])
        self.assertIn("hook prompt", codex_hooks["UserPromptSubmit"][0]["hooks"][0]["command"])
        self.assertEqual(codex_hooks["SessionEnd"][0]["hooks"][0]["timeout"], 3)
        self.assertEqual(codex_hooks["SessionStart"][0]["hooks"][0]["timeout"], 10)
        self.assertEqual(codex_hooks["PreToolUse"][0]["hooks"][0]["timeout"], 15)
        # Refresh an existing installation with the old SessionEnd timeout.
        codex_hooks["SessionEnd"][0]["hooks"][0]["timeout"] = 10
        (self.home / ".codex/hooks.json").write_text(json.dumps({"hooks": codex_hooks}))
        # re-running setup doesn't duplicate hooks
        r = run(["bash", self.fw / "setup.sh", "--vault", self.V, "--agents", "all"], self.tmp, self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        hooks = json.loads((self.home / ".claude/settings.json").read_text())["hooks"]
        self.assertEqual([len(hooks[e]) for e in ("PreToolUse", "SessionStart", "SessionEnd")], [1, 1, 1])
        self.assertEqual(hooks["SessionEnd"][0]["hooks"][0]["timeout"], 10)
        codex_hooks = json.loads((self.home / ".codex/hooks.json").read_text())["hooks"]
        self.assertEqual([len(codex_hooks[e]) for e in ("PreToolUse", "SessionStart", "SessionEnd", "UserPromptSubmit")], [1, 1, 1, 1])
        self.assertEqual(codex_hooks["SessionEnd"][0]["hooks"][0]["timeout"], 3)

    def test_codex_session_end_within_timeout(self):
        payload = {"session_id": "codex-timeout-test", "cwd": str(self.fw),
                   "hook_event_name": "SessionEnd", "reason": "other"}
        r = subprocess.run([PY, self.fw / "tools/memex.py", "hook", "session-end", "--agent", "codex"],
                           cwd=self.fw, env=self.env, input=json.dumps(payload), capture_output=True, text=True,
                           timeout=3)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "")
        ledger = [json.loads(line) for line in (self.V / ".memex/sessions.jsonl").read_text().splitlines()]
        recorded = [rec for rec in ledger if rec.get("session_id") == payload["session_id"]]
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0]["agent"], "codex")

    def test_z_remove(self):
        r = run(["bash", self.fw / "setup.sh", "--remove-agents"], self.tmp, self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse((self.home / ".local/bin/memex").exists())
        settings = json.loads(text(self.home / ".claude/settings.json") or "{}")
        self.assertNotIn("hooks", settings)
        self.assertNotIn("memex:begin", text(self.home / ".claude/CLAUDE.md"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
