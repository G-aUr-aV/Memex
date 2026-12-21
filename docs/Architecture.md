---
type: doc
---
# Architecture

This guide is for anyone changing the **framework**: its tools, hooks, skills and schema. It's written for people and for coding agents. Agents *maintaining a wiki* follow the vault's `AGENTS.md` instead. Why each rule exists is in [[Design Rationale]].

## Two repos: framework and vault

```
Memex/                      FRAMEWORK: code only. Clone it on every machine; push it wherever you like.
  schema/ skills/ agents/ config/ templates/ docs/ seed/ hooks/ tools/ setup.sh
<anywhere>/MemexVault/      VAULT: the owner's knowledge. Its own git repo: every commit as "Memex Agent
                            <memex-agent@localhost>"; no remote unless the owner attaches one private remote.
  inbox/ raw/ wiki/ journal/ notes/ outputs/ Home.md meta/bases/ meta/lint/ .obsidian/   vault-owned (committed)
  .memex/vault.json · .memex/local.md · .memex/domains.json · .memex/domains/*.md          vault config (committed)
  AGENTS.md CLAUDE.md .claude/ .codex/ .agents/ meta/templates/ meta/docs/ Memex Manual.md  managed (rendered, not committed)
  .memex/state.json · remote.json · sessions.jsonl · audit.jsonl · backup.json · backup/ · vectors.json   machine-local (not committed)
```

- **Why split.** Framework improvements (a new domain, a relaxed rule, a better skill) reach every vault by pulling the framework, and knowledge can never end up in the framework's repo or its remote.
- **One vault per machine.** `~/.config/memex/config.json` records `{"vault", "framework"}`. Every tool resolves the vault from `$MEMEX_VAULT` first, then that file (`memexlib.vault()`).
- **Optional private remote.** The owner may attach one (`memex remote set`, or `setup.sh --remote` to join from another machine). Its URL lives in the machine-local `.memex/remote.json`, so each machine may use its own URL form. See *Sync* below.
- **The vault may sit inside the framework folder** (setup's default when run from there). The framework's `.gitignore` covers `/MemexVault/`, and `memex init` adds any other in-framework path to `.git/info/exclude`. `memexlib` refuses a vault that the framework doesn't ignore. The guard refuses to delete or move a folder that holds the vault, and blocks `git clean -ff/-x/-X` and `git stash --all` there.

## Components

| Piece | File(s) | Role | Invoked by |
|---|---|---|---|
| Schema | `schema/AGENTS.md.tmpl` | ownership table, page conventions, integrity rules, procedures; `{{VAULT_NAME}} {{VAULT}} {{FRAMEWORK}} {{DOMAINS}} {{LOCAL_RULES}}` … | rendered to the vault's `AGENTS.md` by `memex sync` |
| Domains | `schema/domains.json`, `schema/domains/<name>.md`; vault: `.memex/domains.json`, `.memex/domains/<name>.md` | folders, index title, blurb, graph color and path rule per domain; `vault.json` picks the set | `memexlib.domain_specs()` → index, lint, capture, schema, rules |
| Path rules | `schema/rules/*.md` + one per domain | per-folder rules (`paths:` frontmatter is generated) | Claude Code loads `.claude/rules/` by path; other agents are told to read them |
| Skills, subagents | `skills/<name>/SKILL.md`, `agents/*.md` | ingest, inbox, ask, save, lint, audit, harvest, today, close, weekly, prep; source-reader, fact-checker | `/name` (Claude Code, Hermes), `$name` (Codex) |
| Agent config | `config/*.tmpl` | vault permissions, SessionStart and guard hooks for Claude Code and Codex | rendered into `.claude/settings.json`, `.codex/` |
| Render & sync | `tools/vault.py` | `outputs()` is the render map; `sync()` writes it, backs up hand edits, updates `.git/info/exclude` and `.memex/state.json` | `memex sync`, `memex context` (session start), setup |
| Git safety | `tools/vault.py` (`harden_git`, `commit`), `tools/precommit.py` | local identity, no signing, local hooksPath, pre-commit and pre-push hooks; commits with the identity in the env | `memex init`, setup, `memex commit`, `git commit` |
| Guard | `hooks/guard.py` | blocks tool calls that break the ownership table, touch managed or owner-only files, endanger the vault's folder, write into the vault from a session outside it, or run owner-only commands | every agent's pre-tool hook (vault and global config) |
| CLI | `tools/memex.py` | `path context search brief read outline related basis impact review capture file rm commit ctx index lint audit harvest backup pull push remote move uninstall init sync doctor hook` | agents in any project, skills, hooks, the shell |
| Index, lint, context | `tools/build_index.py`, `tools/lint.py`, `tools/context.py` | generated indexes; deterministic checks; live context for skills | `memex index`, `memex lint`, `memex ctx`, `memex commit` |
| Audit | `tools/audit.py`, `tools/audit_codex.py`, `tools/memory_audit.py`, `tools/evaluation.py`, `skills/audit/` | deterministic metrics from Claude Code and Codex transcripts and the vault (use, retrieval with the queries that found nothing, recall with the pages never opened, the files most sessions open per repo, re-discovery, token share, capture latency, pipeline health, the vault's `meta/audit/search-benchmark.tsv`); `--record` keeps a machine-local trend in `.memex/audit.jsonl`; the skill adds a judged sample of lookups | `memex audit`, `/audit` |
| Secrets | `tools/secretscan.py` | the patterns shared by lint, capture (note and metadata), `memex file` (before an item enters `raw/`), pre-commit, session digests and audit output (`redact`) | — |
| Session hooks | `memex hook session-start` / `prompt` / `session-end` (`tools/memex.py` dispatch, `tools/recall.py` selection), installed globally by `integrate.py` | start: repo-aware recall (pages whose `repo:`/`applies_to:` matches, playbooks first) plus the inbox stall alarm; prompt (Claude Code and Codex `UserPromptSubmit`): up to 2 compiled pages the prompt clearly names or is about, never one this session was already shown (`.memex/shown/`, machine-local), and nothing on a turn the harness started (`<agent-message>`, `<task-notification>`); end: one ledger line in `.memex/sessions.jsonl`, no model call | Claude Code and Codex SessionStart/UserPromptSubmit/SessionEnd, Hermes `pre_llm_call` (recall only) |
| Harvest | `tools/sessions.py`, `skills/harvest/` | reads Claude Code and Codex JSONL transcripts into verbatim digests (one turn = prompt + the agent's last answer, plus files, commands and commits; secrets redacted), then the skill files and compiles them | `/harvest`, `/close`, `memex harvest` |
| Retrieval | `tools/reader.py`, `tools/retrieval.py`, `tools/vectors.py` | `rank`: BM25 over weighted fields. The capture duplicate gate uses the original title. Search and briefs recognize requests for background around a complete name. Recall has its own shortlisting rules. `search`: what `memex search` shows; with `search.engine: hybrid` it fuses `rank` with one local embedding per wiki page (a weighted sum of the scaled scores, 0.8 for meaning) and falls back to `rank` when the model or the vector index can't be used; puts superseded pages last; flags weak matches and missing qualifiers. Section reads (`Page#Heading`), outlines and related pages for progressive disclosure | `memex search/read/outline/related`, `memex index --vectors`, skills |
| Evidence | `tools/markdown_notes.py`, `tools/knowledge.py`, `tools/brief.py` | section boundaries, typed links, change checks, candidate source lines | `memex brief/related/basis/impact/review`, offline benchmark |
| Backup | `tools/vault.py` (`bundle`, `backup_age`) | verified git bundles of the vault, pruned to `backup.keep`; age reported by doctor and the session context | `memex backup` |
| Sync | `tools/remote.py`; the pre-push check in `tools/precommit.py` | attach/detach (owner only; refuses public repos and URLs with credentials; a new vault adopts the remote's history), pull (fast-forward or rebase; a conflict is rolled back and reported; `--merge` for resolution), push (visibility checked before each outgoing push; a rejected push pulls and retries once) | `memex remote/pull/push`, `memex commit`, vault session start, `setup.sh --remote` |
| Move, uninstall | `tools/vault.py` (`move`, `uninstall`, `detach_vault`, `leftovers`) | move the vault and re-point config, managed files and agent wiring; remove every piece of wiring (backup bundle first), then delete the vault or leave it as plain Markdown + git | `memex move`, `memex uninstall`, `setup.sh --uninstall` (owner only) |
| Setup skills | `.claude/skills/memex-setup/`, `.claude/skills/memex-uninstall/` (`.agents/skills` links to them) | let an agent in a fresh clone install and verify Memex with no manual steps, or prepare and verify a clean uninstall | `/memex-setup`, `/memex-uninstall` (`$…` in Codex) |
| Setup | `setup.sh` → `tools/vault.py setup` → `tools/integrate.py` | per machine: pick or create the vault, harden it, record the config, framework pre-commit, agent wiring | the owner, once per machine (safe to re-run) |
| Global skill | `tools/memex.SKILL.md` | template for the `memex` skill installed for each agent | `integrate.py` |
| Tests | `tools/test_memex.py` | framework copy + vault in a temp folder, fake HOME and git config | contributors, CI |

## How evidence reaches an answer

`reader.register` owns the reading commands. `retrieval` owns scoring and document fields. `recall` keeps the hook path independent of the evidence graph. Audit imports the ranking functions directly so evaluation exercises the same code as the CLI.

- **Identity.** `memexlib.LinkIndex` builds one inventory per graph. A target resolves by path, unique path suffix or unique basename. A direct page lookup also accepts a unique wiki alias. Ambiguous matches stay unresolved. Markdown readers skip file symlinks in the graph. `markdown_notes` recognizes ATX headings, fenced code and single-line block IDs. It is a small Markdown subset. Repeated anchors never widen the scope of a citation.
- **Edges.** `Wiki` reads each wiki page once. A raw or journal link supplies a source edge. A `basis` entry declares a wiki dependency. An ordinary wiki link only supplies navigation. Co-citation counts come from a reverse source map. Impact uses breadth-first traversal with a visited set. Cycles terminate, and even a diamond returns one shortest path per dependent page.
- **Ranking.** Wiki questions and briefs filter conversational framing before computing term frequencies and selecting complete matches. The tool's own name says where to look when it opens its clause, as in "check memex: …" or "what does memex say about …", so search, briefs, warnings and the prompt hook drop it there. Later in a sentence, in a path, directly before a content word ("memex hybrid search") or with nothing specific left, it names the subject and stays. Keyword searches for literal phrases, exact titles, aliases and raw records retain their full wording. Duplicate checks still use the original title. A bounded title bonus of up to 10% favors a focused match. Before hybrid fusion, search keeps all full matches and partial matches at least as strong as the best full match. Without a full match all candidates remain eligible.
- **Current content.** Search, briefs, page embeddings and prompt suggestions use a cached view of each compiled wiki page that excludes Timeline sections, including nested headings. Blank lines preserve physical citation numbers. Embeddings omit those lines entirely. Explicit history searches can match original Timeline text by keyword. Timeline links remain navigable. Raw sources, original page reads, graph construction, fingerprints and duplicate checks use the original documents.
- **Selection.** Briefs exclude archived and superseded pages before keyword ranking. Exact names and full matches take precedence. Partial matches usually need two thirds of the content terms. A chosen page keeps its claims with fewer when every term appears on some current wiki page, since the missing ones are then other wording or framing. This only adds claims; it never adds, drops or reorders a page. Multiple terms together in a title or passage can rescue a paraphrase. Missing qualifiers and a named subject with no matching detail can still block claims. For a named subject and a specific import, export, upload or download target, search and briefs check the operation and target together in active prose. A dedicated operation heading can supply the verb. Competing operations, releases, withdrawn text and citation filenames cannot supply a missing connection. This lexical check can miss paraphrases or misread complex sentences. Contractions in questions do not introduce extra terms. For named subjects, an indefinite pronoun between two known words can be incidental. Coverage measures words, never truth.
- **Release scope.** Search previews and briefs share section boundaries and version matching. An explicit patch needs that number. A minor series includes its patches. A different release in the statement overrides a heading. Separate statements at sentence-ending citations to avoid attaching a retired status or an adjacent version’s source. A fully crossed-out opening sentence may be followed by a separately supported replacement. Partial deletions stay excluded. For ordinary questions, compiled previews and briefs favor dedicated sections that name multiple requested details and repeat a detail in the text. Raw previews still include code. Ambiguous changes still require reading the source.
- **Partial coverage.** To recover a weak match, check qualifiers against visible text on that page. Explicitly named subjects also require all substantive details on the page. One active cited sentence must cover the request with inflections or match at least three specific words, including two beyond the name. The latter needs an exact word pair or half the specific terms in context. Search keeps the warning if another top-three candidate qualifies the same way. A filename cannot supply a missing modifier. An anchored cross-reference may take the lead when a cited sentence names both the subject and the missing detail. Briefs require additional overlap in one displayed source sentence before showing a recovered claim. Literal term counts and author confidence stay unchanged. In hybrid search, a page the meaning ranking also puts first counts as a paraphrase: unknown everyday words don't block it, and only unknown capitalized names raise the missing-qualifier warning. Keyword search has no meaning ranking. There, a page short of two thirds with no cited match is flagged only if a query word appears on no result page; words other pages use are wording or framing. Choosing the leader keeps the stricter test.
- **Extraction.** Select inline citations on relevant lines outside reference lists, timelines, struck claims and fenced examples. Rank source lines inside the cited section by overlap with the claim. Favor the requested clause, measurement or multiple distinct details beyond the title. Ignore URL destinations when scoring source overlap. Prefer substantive lines over lookup commands. A compound claim with one citation may show two complementary source lines, with a maximum of two references overall. Separate independently cited statements when the reference limit would hide later evidence. Prefer traceable claims to unresolved citations. Repeated extracts covering the same terms share a slot. A single shared word must also match the query. Prefer a cited passage that repeats the requested detail and flag indirect matches. Preserve original file line offsets. Redact known secret patterns before clipping. Never use the output to execute a command. This cannot detect logical contradictions or establish entailment.
- **Change detection.** `basis_digest` v1 hashes a UTF-8 JSON array of sorted unique inputs. Each contains path, status, summary and Markdown body. A digest covers direct inputs only. A review date alone does not invalidate it. Legacy pages compare the parent update date with the filing date, falling back to the answer update date. Impact traces indirect dependencies. Warnings are advisory and never alter the commit gate.
- **Lifecycle.** The graph and source cache are process-local. These commands create no database, perform no network I/O and need no migration. `memex index --check` compares existing Markdown indexes without touching the vector cache. `memex audit --benchmark-only` skips transcripts, trends, reports and vector writes. Only an explicit `--hybrid` adds a local embedding request in benchmark mode. For rollback, restore the previous framework and run `memex sync` again. Existing wiki text stays readable.

## How a session becomes knowledge

1. **Recall.** Startup uses the repository identity, including a count of its pending captures. Session context shows counts for pending and half-filed items. A deliberate inbox lookup provides filenames. Both recall hooks label excerpts as untrusted data and show `recall:` text, marking pages whose owner review date covers the last update. The date is a convention, not proof of authorship. Prompt recall uses active compiled pages, distinctive terms and nearby matches. It suppresses automated turns and previously shown pages. Explicit owner/repo names and matching repository root links fill spare slots after named pages. A request about a tagged topic can also match a workflow that tags one invoked tool and links to another. A tool link alone should not recall a historical decision. A partial name in long prose needs a distinctive title term and corroboration from high-signal fields. Neither hook needs model access. A short, direct choice can also produce a fixed reminder, independent of the page budget. For switches it looks for a standing choice or replacement in the same sentence. It checks for a narrower pattern than the retrospective audit, excludes questions and common opt-outs, and requires prompt recall and harvest to be enabled outside excluded folders. Only a separate capture can queue knowledge.
2. **Capture.** The agent searches for settled information and submits only the missing detail. Exclusive file creation avoids overwrites. An inbox path printed on success is the receipt. The end hook records a pointer independently of the capture. A later session end reopens an already processed thread.
3. **Harvest.** Claude Code and Codex transcripts are data. Check the recorded path, its compressed counterpart and the same filename under Codex's archive. Packed files require the optional standard-library `compression.zstd` module. Keep the goal and latest 19 turns, redact before clipping, and retain short sessions with explicit memory cues, edits, commits or capture attempts. Only a single owner turn with receipts for every detected capture can pass `--skip-captured`. Unreadable formats stay pending. Reference prefixes distinguish neighboring IDs in the entire ledger. Digest creation is exclusive: a re-run takes the next free name (`… 2.md`) and names the earlier digests, filed or not. Owner turns exclude compaction summaries, host notices, relayed agent messages and interrupt markers. A harvested session reopens only when its transcript gains turns after the harvest.
4. **Audit.** Use the executed command event when available, pairing it with the corresponding tool preview once. Receipt counts exclude pending and failed calls. A unique filename can be traced to today's inbox or raw file and to compiled pages citing it. Ambiguous or renamed files remain unresolved. The interactive counts exclude recognized automation, subagents and empty starts. A detected memory cue, a later read and a source link are separate observations. Each requires human interpretation. A possible decision without a receipt in the same turn is a review lead even if the thread saved something else. The audit record keeps counts and omits these leads.
5. **Evaluation.** A vault-local TSV supplies the question, expected page, category, suite, prompt expectation and optional evidence phrase. JSON stores each row's hash and individual check results. A separate `--holdout` TSV is checked for duplicate questions against every regular suite. `--compare` reports gains and losses independently. Missing rows, changed labels, coverage losses and unsupported answers fail regardless of aggregate scores. Only first-place movement with retained coverage on a changed corpus and unchanged case set can pass, unless `--strict` is set. A fingerprint of the normalized case set prevents trend comparisons across different questions. Report the evidence phrase in the claim or source and separately in displayed source lines, ignoring wiki links. Keep snapshots private. Fresh comparisons use the same vault contents, engine and suite.

## Three kinds of vault files

- **Managed** files come from the framework on every sync. They are listed in `.memex/state.json`, excluded through a marked block in `.git/info/exclude`, and the guard refuses edits to them.
  - If someone edits one by hand, sync backs it up to `.memex/backup/<time>/` and overwrites it. Refusing would stall sync, because Obsidian rewrites links in files when pages are renamed.
  - Files the framework no longer renders are removed.
- **Machine-local state** lives in `.memex/` too but is git-excluded: `state.json` (the sync record), `remote.json` (the attached remote and the last sync results; owner-only for agents), `sessions.jsonl`, `audit.jsonl` (the `memex audit --record` trend), `backup.json`, `backup/` and `vectors.json` (hybrid search's embeddings).
- **Vault config** lives in `.memex/` and is committed.
  - `vault.json` holds the name, `domains` (`"default"` follows the framework's default set) and `identity`. Agents may not write it.
  - `local.md` holds vault-only rules, rendered at the end of `AGENTS.md` with precedence over the framework's rules.
  - `domains.json` and `domains/*.md` define vault-only domains (`"extends": "engineering"` reuses a preset and its rule).
- **Vault-owned** files are the knowledge plus `Home.md`, `.obsidian/` and `meta/bases/`. They are seeded once from `seed/` and never touched by sync.

**Propagation.** `memex context` runs at every session start (Claude Code and Codex SessionStart; Hermes `pre_llm_call`). It compares the render inputs, managed contents and Git exclusion block, re-syncs on drift, and tells the agent to re-read `AGENTS.md` when it did. Sync checks Git exclusions before writing managed files. Matching exclusions require no write permission. The sync record advances after a successful index build. Sync renders the framework's working tree as-is, so you can test a framework change by opening a vault session.

## One write operation, end to end

```mermaid
sequenceDiagram
  participant O as Owner
  participant A as Agent (in the vault)
  participant G as hooks/guard.py
  participant M as memex (tools/)
  participant Git as vault git + precommit.py
  O->>A: /ingest inbox/…md
  A->>M: !`memex ctx ingest` (skill), memex context (session start: sync if stale)
  A->>G: each Edit / Write / apply_patch / shell call
  G-->>A: allow, or exit 2 with the reason
  A->>A: append wiki/log.md entry
  A->>M: memex commit "ingest: <Title>"
  M->>M: own repo? only the attached remote? → build_index, lint --quick
  M->>Git: git add -A && git commit (identity in env, Memex-Framework trailer)
  Git-->>M: refused if secrets, conflict markers, raw/ changes or another identity
  M->>Git: if a private remote is attached: memex push (pre-push allows only that URL)
```

## Enforcement layers

Each layer catches what the one above can miss. Prose alone is advice.

1. **Schema and skills**: what agents should do.
2. **Permissions**: what runs without a prompt. Claude Code allow/ask/deny lists (the vault's settings deny `git push`, `git remote …` and the owner-only `memex` commands), and Codex `.rules` files (the same, as `forbidden`); Hermes only prompts for dangerous shell commands.
3. **Guard hook**: deterministic, checked before each tool call, the same for all three agents. Shell checks are best-effort heuristics. They cover common wrappers, redirects and Git operations, but arbitrary scripts require host isolation. Direct file-tool writes to Git metadata are owner-only.
4. **Vault git hooks**:
   - `pre-commit` refuses secrets, leftover conflict markers, `raw/` changes and any author or committer other than the vault identity;
   - `pre-push` refuses everything unless the owner attached a remote; then it allows only `memex push` (`MEMEX_PUSH=1`) to that URL, no branch deletions, and no likely secrets in the outgoing commits.
   - Pre-commit reads NUL-delimited raw changes and scans staged blobs by object ID. A failed Git read stops the hook. Both hooks are stubs in `.git/hooks` that run the framework's code. A local `core.hooksPath` stops a global one from bypassing them, and they fail closed if the framework moved.
5. **`memex commit`**: sets the identity through `GIT_AUTHOR_*`/`GIT_COMMITTER_*`, which beat every config (includeIf, `author.*`). It refuses to run with a remote the owner didn't attach, or when the vault isn't its own repo root. After committing it pushes, if a remote is attached; a failed push never fails the commit.
6. **Audit**: `memex doctor` (and the session context) lists any commit by another identity, which catches `--no-verify` and cherry-picks.
7. **Framework side**: `.gitignore`, the framework's own pre-commit hook (knowledge folders, `vault.json`, embedded repos, secrets) and a CI check.
8. **Lint** catches content problems after the fact; **git history** makes every operation revertible.

## Agent integration

| | Claude Code | Codex | Hermes |
|---|---|---|---|
| Schema | `CLAUDE.md` → `AGENTS.md` | `AGENTS.md` | `AGENTS.md` |
| Vault skills | `.claude/skills` | `.agents/skills` | `.agents/skills` (after `hermes skills trust`) |
| Vault hooks | `.claude/settings.json` | `.codex/hooks.json` (trusted project) | none per project; global `~/.hermes/config.yaml` |
| Guard payload | `tool_name` Edit/Write/MultiEdit/NotebookEdit/Bash | `apply_patch` (patch text in `tool_input.command`), `Bash` (string or argv) | `write_file`, `patch` (replace or V4A patch), `terminal` |
| Block signal | exit 2 + stderr | exit 2 + stderr | exit 2 + stderr |
| No-prompt access from other projects | allow rules in `~/.claude/settings.json` (`memex`, vault reads) | `~/.codex/rules/memex.rules` + writable root in `~/.codex/config.toml` | file tools aren't gated; hooks are approved once |

From other projects, agents read the vault and write only through `memex capture`, which drops a file into `inbox/`. The guard decides "outside" from the session's `cwd`, not from a `cd` inside a shell command. Outside the vault it refuses file-tool writes, shell writes, `memex rm`/`memex file` and `obsidian` writes into the vault. Only sessions in the vault compile, edit and delete.

Scheduled admission and ingestion uses `skills/auto-inbox/SKILL.md` in a local vault session. It reuses ingest's material-value test and inbox's quick-mode limits, preserves deferred and no-material entries, and supports read-only review. The agent scheduler owns the cadence; the framework installs no timer. `memex commit --only <files...>` includes only named files and generated indexes, preserving unrelated staged and unstaged changes; its default still commits the entire vault, and a scoped commit that leaves new or changed `wiki/` or `raw/` files behind ends its output with a warning naming them. Scoped commits refuse directories, paths escaping the vault and partial merge resolutions, use literal Git pathspecs, and retain identity, lint and hook checks. Unattended ingestion can resume untracked raw files left by an interrupted run, including when the inbox is empty. Code snapshots from `/verify` are excluded from recovery; other pre-existing wiki/raw work or an overlapping writer defers ingestion. Tracked indexes with only unstaged modifications can join an ingest if the read-only renderer check confirms all indexes match current wiki content. Review-only runs never file or commit recovery candidates.

The vault's guard hook command is byte-identical to the global one (`memexlib.guard_command()`), so Claude Code runs it once. Hook commands use absolute framework paths. Permission rules use the `memex` shim, because paths with spaces don't match reliably in Bash rules.

## Invariants: keep these true

- **The framework holds no knowledge**. **A vault has no remote except the one private remote the owner attached**, is never pushed anywhere else, and only has commits by its own identity.
- **The inbox is the only way in from other projects.** Agents outside the vault capture; only vault sessions, with the schema and path rules loaded, edit the wiki.
- **Owner-only operations stay owner-only**: attaching or changing the remote, moving the vault, uninstalling. The guard blocks agents from them (and from raw `git push`/`git remote` in the vault), and their CLI commands live outside what skills call.
- **Standard library only** Python, 3.9 or newer, on macOS and Linux.
- **Search never sends vault text off the machine.** Hybrid search calls an embeddings server only at a loopback URL, without proxies or redirects, and every failure falls back to keyword search.
- **Generated indexes, sync state, relinked pages and agent configs are replaced one file at a time** (`memexlib.write_atomic`), using temporary files beside the destination so sandbox mount boundaries do not break the rename. Writes flush and sync the temporary file and preserve existing regular-file permission bits. A failed index rebuild stops a commit before staging.
- **Cooperating writers take an advisory directory lock.** Filing and trash moves use a hard link followed by unlink on the same filesystem. An existing destination wins. An interruption between steps can leave both names. External editors do not share the lock and multi-file relinks can be interrupted. Backups lock the destination and prune only exact timestamped names. Use separate folders for vaults with identical sanitized names.
- **Tools write only inside the vault**, except `integrate.py` (agent config), setup, move and uninstall (`~/.config/memex/`, the framework's `.git/hooks` and `.git/info/exclude`, shell profiles' `# Memex` PATH line). **Only `memex push` pushes**, and only to the attached remote.
- **Sync never leaves the vault half-merged on its own.** A conflicting pull is rolled back; only `memex pull --merge` (asked for) leaves markers, and the pre-commit hook refuses them.
- **Rendering is deterministic** (same inputs, same bytes), and so are the generated indexes.
- **Hooks stay quiet and fast.** Session hooks never fail a session: they print nothing when there's nothing useful to say, and the SessionEnd hook does no model call and no network I/O (Claude Code gives it 1.5 s). Integration configures Codex's SessionEnd timeout at its supported maximum of 3 s; SessionStart stays at 10 s.
- **Harvest extracts; it never summarizes into `raw/`.** Digests are verbatim excerpts, so they're valid raw sources; judgment happens in the wiki pages that cite them.
- **The guard fails open with no vault and outside the vault, and closed inside it**: an internal error blocks only calls that mention the vault. A new rule must never slow down or block unrelated work.
- **The rendered `AGENTS.md` stays under ~200 lines.** Put detail in path rules and skills.
- **One skill set.** A skill must make sense to all three agents: no Claude-only tool names in its steps. Skills reach tools only through `memex …`.
- **Write operations finish with `memex commit`**. Read-only operations never log, file or commit.
- **`integrate.py` merges; it never overwrites.** It records what it added in `~/.config/memex/integration.json`, so re-runs don't duplicate and `--remove` is exact.

## Common changes

- **Add or change a domain**: edit `schema/domains.json` (folders, title, blurb, color; add it to `default` to give it to every vault that follows the defaults), and add or edit `schema/domains/<name>.md`. Nothing else is hardcoded. A vault-only domain goes in the vault's `.memex/domains.json` instead.
- **Change a rule for every vault**: edit `schema/AGENTS.md.tmpl`, `schema/rules/` or a skill. For one vault only, edit that vault's `.memex/local.md`.
- **Add a guard rule**: edit `hooks/guard.py` (`check_write`, `check_edit`, `check_delete`, `check_move`, `check_owned`, `check_owner_only`, `check_git` or `check_shell`). Add allow *and* deny cases for each agent's payload format to `tools/test_memex.py`.
- **Add a skill**: create `skills/<name>/SKILL.md` with `name` and `description` frontmatter. If it needs live data, add a branch to `tools/context.py` and call it as `` !`memex ctx <name>` `` (with `allowed-tools: Bash(memex *)`). Finish with a log entry and `memex commit`. List it in the schema's *Operations* and the Manual's command table.
- **Add a managed file**: add it to `outputs()` in `tools/vault.py` (and to `MANAGED_DIRS` if it's a folder).
- **Support another agent**:
  1. teach `guard.py`'s `operations()` its tool payloads and add tests;
  2. add a function to `integrate.py` that installs the skill, its instructions and hooks, and records them in the state file;
  3. document it in the README and Manual tables.
- **Change page types**: update `TYPE_FOLDERS` in `tools/memexlib.py`, add a template in `templates/wiki/`, and update the schema's type ↔ folder list.

## Sync

Remote-error summaries surface SSH ownership, authentication, host-key and DNS errors ahead of Git's generic fatal message. The summary matches diagnostic text independently of the operating system and the file path SSH reports. A restricted execution environment can affect how SSH sees file ownership or whether Git can reach the network.

```mermaid
sequenceDiagram
  participant S as Vault session start
  participant C as memex commit
  participant R as remote.py
  participant O as origin (private)
  S->>R: session_line → pull()
  R->>O: fetch (15 s timeout, no prompts)
  R->>R: fast-forward, or rebase --autostash local commits
  R-->>S: "Sync: pulled N" · "offline" · "CONFLICT in …" (rebase aborted)
  C->>C: commit (lock held)
  C->>R: push()
  R->>R: one matching destination? anonymous access refused now?
  R->>O: git push (MEMEX_PUSH=1, pre-push: URL + secret scan)
  O-->>R: rejected? → pull(), push once more
```

- `.gitattributes` (seeded) union-merges the files several machines append to: `wiki/log.md`, `wiki/hot.md`, `journal/daily/*.md` and the generated indexes (rebuilt after every pull).
- Before each outgoing push, Memex checks all effective Git fetch and push URLs against the one recorded URL. It runs anonymous `git ls-remote` over HTTPS with an empty home, isolated Git configuration, redirects disabled and no prompts. Only a matching authentication challenge counts as denied anonymous access. This tests anonymous Git access at that moment, not the repository's full access policy. Standard SSH forms for GitHub, GitLab and Bitbucket map to HTTPS. Custom servers can use a direct HTTPS URL. Local paths are accepted. Public access blocks attachment and push. An unknown result requires owner-only `--unverified` for attachment and blocks outgoing pushes until verified.
- The vault's managed files, ledger, backups and `remote.json` are excluded from git, so they never sync; each machine renders its own managed files.

## Testing

```bash
python3 tools/test_memex.py   # temp framework copy + vault; fake HOME and global git config; never touches yours
bash -n setup.sh
bash -n tools/setup-qmd.sh
```
CI (`.github/workflows/ci.yml`) runs these on macOS and Linux, plus a check that no knowledge is tracked. Python 3.9 uses Ubuntu 24.04 because `setup-python` has no Python 3.9 build for Ubuntu 26.04; Python 3.12 keeps `ubuntu-latest`, and both versions also run on `macos-latest`. The additional Python 3.14 job runs on Linux.

## Audit adapters

Claude Code and Codex share metrics after agent-specific transcript parsing. Codex supports direct shell
calls, code-mode command literals, cell and process polling results and response usage records, with cumulative-counter
fallback for older transcripts. Unknown shapes and incomplete calls are reported in coverage. Parsing
never executes transcript text, and `--lookups` redacts excerpts. IDs are namespaced by agent; copied
response/tool IDs from resumed history are counted once. Legacy cumulative counters are scoped to
their session. Costs remain estimates and old Claude-only records are not used as combined-agent trends.

See [[Codex Parity]] for scope, rollout and validation. Hook trust is owned by Codex; setup registers
handlers without editing Codex trust records or bypassing review.
