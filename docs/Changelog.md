---
type: doc
---
# Changelog

Notable changes to the Memex framework. The format follows [Keep a Changelog](https://keepachangelog.com/). Dates are ISO.

## Unreleased

- **Questions that name Memex stay on their subject.** In "check memex: …" or "what does memex say about …", the word "memex" made the Memex page the subject: it led hybrid search and briefs, and claims about the real subject were filtered out. Search, briefs, warnings and the prompt hook now drop the tool's name where it opens its clause after at most one other word. Later in a sentence, in a path, before a content word ("memex hybrid search") or with nothing specific left, it stays. "say" and "said" now count as question words, like "tell". On the 177-question benchmark under 9 held-out wordings that name the tool, first-place hits per run went 96.3 → 132.1 of 163 in hybrid search, 89.2 → 134.3 in briefs, 93.7 → 100.3 in the prompt hook and 117.6 → 125.3 in keyword search (plain question: 139, 139, 102, 135). Other wordings and the strict gate are unchanged, and the prompt hook shows the same pages for 3,593 of 3,594 replayed owner prompts. Keyword search gains least: a question after a lead-in ("Ask Memex: …") isn't read as a question, so words like "ask" or "use" still count, and on two wordings one no-answer question each lost its warning.
- **Fewer false warnings in keyword search, more cited claims in briefs.** Keyword search has no meaning ranking to tell a paraphrase from a missing subject. It now flags a page short of two thirds of the question's words only if some word appears on no result page; words other pages use are wording or framing. Page choice keeps the strict test, so rankings don't change. A brief's chosen pages keep their claims on the same grounds, checked against all current wiki pages; this never adds, drops or reorders a page. On the 177-question benchmark, false warnings per run went 22.5 → 10.3 of 163 under 6 tuning rewordings and 25.4 → 16.0 under 8 held-out ones. Unwarned no-answer questions stayed at 1.8 and 2.4 of 14. The cost: a wrong first page is warned less often (8.5 → 4.8 and 10.5 → 6.0 per run). Briefs traced to a source went 127.7 → 134.0 and 117.2 → 125.0 per run, with the same pages listed.
- **Recall lines show again.** Session start shows a playbook's `recall:` lines whether or not the owner reviewed the page, and marks pages whose `reviewed:` covers `updated:` as owner-reviewed. Hiding unreviewed lines had removed all 27 lines on 11 pages of a vault where no page had `reviewed:`.
- **Broken code fences no longer hide headings.** When fences don't pair up (an answer clipped inside a code block, a closing fence glued to text), outlines, section reads, lint and review treat no line as code. On the review vault, unresolvable `Page#Heading` citations went 49 → 0 and `memex review` items 48 → 2.
- **Hybrid search fuses scores, not ranks.** A page scores 0.8 × its scaled cosine plus 0.2 × its scaled keyword score; 0.8 is the published default, not tuned here. On a 177-question vault benchmark under 8 held-out rewordings, top-1 hits went 130.6 → 139.2 and top-3 154.0 → 156.6 of 163.
- **Fewer false "may not be in Memex" warnings in hybrid search.** A page the meaning ranking also puts first counts as a paraphrase, so only unknown capitalized names count as a missing subject. All English question openers ("can you …", "is there …") are recognized. Held out: false warnings per run 44.9 → 12.1, unwarned no-answer questions 1.1 → 4.2 of 14 (1c5a3ec: 20.5 and 5.6). Keyword search still warns on words no page has.
- **`memex brief` ranks like `memex search`.** Briefs use the configured engine and rank as search ranks a question, so a statement's framing words ("I need to know …") still don't count, and then show pages the query names. Right page first 132 → 139 of 163, top three 146 → 154, source errors 11 → 0.
- **Installed instructions stay current.** Session start rewrites the installed memex skill and the CLAUDE.md or AGENTS.md block in place when the framework's text changes, and only for the vault recorded at setup.
- **Faster hooks.** Hooks and the guard keep bytecode caches even under `PYTHONDONTWRITEBYTECODE=1`, and a page whose Timeline comes last is tokenized once. The prompt hook went 129 → 97 ms from a shell with that setting (1c5a3ec: 79 ms).
- **Guard: here-document text is data.** A here-document or here-string is checked as shell only when a shell reads it (`cat <<EOF | sh`, `eval`, `bash <<<`); an unquoted body's `$(…)` and backticks are still checked. A reversed glob range no longer crashes the guard. In the vault, `git restore` is blocked unless it only unstages. Pre-commit messages say only the owner bypasses with `--no-verify`, and the guard also refuses the forms git reads as it (`--no-veri`, `-en`, `-on`).
- **Guard: `2>&1` writes no file.** A `>&` to a descriptor (`2>&1`, `>&2`, `2>&-`) is no longer checked as a write to a file named `1`. From other projects, that refused read commands such as `cd <vault> && memex lint 2>&1` (6 refusals in past transcripts). `>& file` and `&> file` are still checked.
- **Harvest.** A harvested session reopens only when its transcript gains turns after the harvest (9 → 0 needless reopens on the review ledger). Digests quote prompts and answers, so their headings and fences stay inside their turn, and a re-run never overwrites an earlier digest. Owner turns exclude compaction summaries, host notices, relayed agent messages and interrupt markers. The memory cue needs an explicit request (83 → 5 prompts).
- **Audit.** An invalid benchmark row is skipped and listed instead of losing the weekly record. `--compare` excuses a lost first place only when the page now first, or the target, changed since the baseline. The trend counts schema 2 rows, and `memex related` lists cited sources newest first.
- **Frontmatter.** A `#` inside a quoted list item (`["… PR #12 …"]`) is no longer cut off as a comment.

- Search and briefs can recover partial matches from active cited sentences. Competing partial matches keep the search warning. Briefs check the displayed source for overlapping details, prefer traceable statements and preserve later citations on crowded lines. Filename matches and unrelated actions on similar objects get stricter checks. An unreviewed inbox capture cannot supply a missing qualifier for a leading wiki result.
- Git hooks check staged blob IDs and literal filenames, including Unicode, tabs and newlines. Git read failures block the operation. Outgoing pushes require one exact destination and a fresh anonymous access check. An unverifiable remote can be attached for pulls only.
- The guard checks shell command boundaries, redirects, common wrappers, Git metadata and hook overrides. Git diff, log and show stay allowed; in a vault session the guard refuses `--output` outside the vault and diffs of outside files. Arbitrary scripts still require host isolation.
- Filing refuses traversal, linked sources and redirected folders. Cooperating writers lock the vault directory. Filing and trash moves require same-filesystem hard links and preserve existing destinations. Relinks and agent settings use synced temporary files and atomic replacement. Setup validates Codex TOML edits where available. Backups serialize creation and prune only matching timestamped bundles.
- Recall labels excerpts as untrusted and marks pages with a current owner review. Startup omits inbox filenames. Full reads, section reads, search and outlines redact recognized secrets. Detection includes additional GitHub, Stripe, AWS and private-key patterns.

- Current retrieval ignores wiki Timeline entries and keeps question framing out of keyword scores. Explicit history searches, exact names and physical citations remain available.
- Benchmark mode accepts a separate `--holdout` TSV and reports gains alongside losses. With a changed corpus, first-place shifts alone can pass when the original targets remain in range. Use `--strict` with `--compare` for the previous fail-on-any-loss behavior.
- Routine context switches no longer trigger a decision reminder. Explicit standing choices still qualify and retrospective review retains broader leads.
- Search and briefs now check the requested transfer and its target together. Separate mentions of a design format and a general export feature no longer justify a cited answer.
- Benchmark comparisons flag changes to the searchable wiki and inbox while retaining every per-question check and compatibility with earlier snapshots.
- Follow interactive Claude Code and Codex sessions through recall, later reads, capture receipts, source filing and wiki citations. Audit follows Codex commands across wrapper calls and later polls. It reports retry outcomes and possible missed decisions within a session.
- Added row-level benchmark comparisons, named suites, prompt recall, evidence phrases, no-answer checks and an optional local hybrid run. The terminal lists affected TSV lines. Trends require the same questions. Existing two- and three-column files still work.
- Improved ranking for natural questions, aliases and specific details. Prompt recall recognizes explicit repository references, supported partial names and workflows linked to requested tools. Briefs surface complementary excerpts and measurements, flag indirect evidence and withhold claims on weak matches. Hooks suppress generic and machine turns and can point to pending project captures without showing their contents.
- Release questions keep version components together across search previews and cited statements. A separately cited fact can survive a correction elsewhere on the line. Evidence checks exclude link destinations. Search previews and briefs favor details together in the prose and relevant section headings. Natural contractions and pronouns no longer count as missing features in common questions.
- Captures use the repository root by default, create files exclusively and explain how to check a denied write. The shared agent guide distinguishes a receipt from a session-end record. A direct choice can trigger a fixed reminder to check for missing knowledge, even when the relevant page already appeared.
- Harvest keeps recent turns, distinguishes colliding session IDs, reopens a resumed session once it gains turns, never overwrites an earlier digest and checks receipts before skipping. Archived Codex paths are resolved by filename. Python 3.14 builds with `compression.zstd` also read packed transcripts.

### 0.4.0 — traceable answers

- Filing rejects sensitive source and destination names before displaying them. Content warnings report only detector labels.

- Added `memex commit --local-only` to defer the push for one commit while retaining all normal checks. A later sync includes that history.

- Fixed sync on sandboxes with read-only Git metadata. Unchanged exclusions are left alone. Required exclusion changes happen before rendering, and failed index builds prevent a new sync record. `memex sync --check` compares managed content and exclusion rules.

- Added offline `memex brief` and `memex read --line N` to inspect wiki claims against their cited source passages. Briefs include warnings and skip archived and superseded pages.
- Added `memex basis`, `memex impact` and `memex review`. Saved answers can detect same-day changes with an optional `basis_digest`. Existing pages work without migration.
- Added `memex audit --benchmark-only` for local keyword and brief evaluation without transcript access, reports or embedding requests. Full audit counts brief usage separately.
- Rebuilt related-page lookup around one link inventory. Search recognizes Unicode words. Section reads, outlines and heading checks share a fence-aware Markdown parser. Duplicate names and anchors require disambiguation.
- Rewrote the agent guide and separated answering from explicit saving. Ingest, lint and weekly review now follow affected pages. Unattended ingestion uses `memex index --check` for a read-only comparison.
- Split CLI readers, ranking, recall, Markdown parsing, dependencies and excerpt selection into separate modules. No new package, server, vault rewrite or permission change is required.

## Earlier development — 0.3.0, framework and vault split
### Added: hybrid search, off by default
- **`memex search --engine hybrid`** (or `"search": {"engine": "hybrid"}` in `.memex/vault.json`) fuses the keyword ranking with a ranking by meaning, using reciprocal rank fusion. One embedding per wiki page comes from a local Ollama model (`embeddinggemma` by default) and is kept in the machine-local `.memex/vectors.json`; `memex index --vectors` builds it and a search re-embeds the few pages that changed. The URL must be `localhost`, proxies are ignored and redirects refused. When the model or the index can't be used, search says so on stderr and returns the keyword results. Recall and the capture duplicate gate still use keywords only.
- **`memex audit` compares the engines** on `meta/audit/search-benchmark.tsv`: top-1 and top-3 hits, by kind when the file has a third column, no-answer queries (`-` as the page) answered without a warning, and median and p95 time. The default stays `keyword` until a vault's own numbers favour hybrid.
- **Search says when Memex probably has no answer.** If even the best page has under half of the query's terms, the result says so and each hit shows how many terms it has. Superseded and archived pages are listed below current ones and labelled.

### Fixed
- **A scoped commit says what it left behind.** When `memex commit --only` leaves new or changed `wiki/` or `raw/` files uncommitted, its output ends with a warning naming them, and `/auto-inbox` commits the ones its run wrote. A run that left its own pages out used to stall every later inbox run.
- Fall back to keyword search when the local embedding service returns malformed, non-finite or zero-norm vectors.
- **Recall never shows half a command as a whole one.** A `recall:` line over 240 characters is cut at a word and ends in `…` (it used to stop mid-word with no mark), and a block over its 14 lines says how many were cut.
- **`memex audit` counts a recalled page as read only when `memex read` printed it after it was shown.** A search that mentioned it, a failed read, an earlier read or its name inside another command no longer count. The three fix lists are worded as leads, and queries, capture titles and paths taken from transcripts are redacted in the terminal, `--json` and the saved report.
- **Secrets are screened at both doors.** `memex capture` scans `--source`, `--project` and `--target` as well as the note, and `memex file` refuses an inbox item with a likely secret before it reaches `raw/`, leaving it in `inbox/` and naming only the kind.
- **`/verify` records what an approved command ran on**: branch, commit and whether the tree had local changes, and uses the result only for that commit and state.
- Generated indexes, `.memex/state.json` and `.memex/remote.json` are replaced in one step, so an index rebuild at session start can't hand a concurrent commit a half-written file.
- **Prompt recall ignores turns the harness started.** A subagent's report or a background-task notice (`<agent-message>`, `<task-notification>`) no longer gets pages matched against its text, which also used up those pages for the rest of the session. System reminders that carry attributes are stripped like plain ones.
- Preserve SSH ownership and host-key diagnostics in remote-sync errors instead of hiding them behind Git's generic fatal message.
- **Codex memory parity:** install the shared prompt-recall hook for Codex as well as Claude Code, preserving exact hook trust review, the two-page budget, session suppression and the three-second SessionEnd timeout. `memex audit` now reads both agents' transcripts, including Codex code-mode and asynchronous calls, reports combined/per-agent metrics and coverage, and avoids counting resumed history, cached tokens or cumulative usage twice. Lookup excerpts are redacted; incomplete captures are not credited as writes. Combined-agent trends use a new record version.
- Keep the Python 3.9 Linux CI job on Ubuntu 24.04: `ubuntu-latest` moved to Ubuntu 26.04, where `setup-python` cannot install Python 3.9. Python 3.12 still tests `ubuntu-latest`; both Python versions continue to test macOS.
- Reconciled the independently added `/auto-inbox` workflows: retain full-inbox context, interrupted-run recovery and `/verify` coordination while preserving scoped commits and unrelated staged or unstaged changes. Recovery is checked before exiting for an empty inbox; review-only runs never file or commit recovery candidates.
- Codex's global `SessionEnd` hook now requests its supported 3-second timeout instead of 10 seconds, removing the timeout-clamping warning. Setup refreshes existing installations with the corrected value; other hook timeouts are unchanged.

### Changed
- **Shorter instructions for agents outside the vault.** The Memex block in `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md` is about half as long; the details live in the `memex` skill. Re-run `setup.sh` to refresh it.

### Changed (breaking layout)
- **The framework no longer is the vault.** This repo holds code only (`schema/ skills/ agents/ config/ hooks/ tools/ templates/ seed/ docs/`). `setup.sh` (now at the root) creates the vault in a separate folder, asking where. The default is `MemexVault` in the folder you run it from; a vault inside the framework folder is git-ignored there.
- **Managed files are rendered, not copied by hand.** `memex sync` renders the schema (`AGENTS.md` + `CLAUDE.md`), skills, subagents, path rules, Claude Code and Codex settings, templates and docs into the vault. They're excluded from the vault's git, the guard blocks edits to them, and each session re-syncs when the framework changed. Hand edits are backed up to `.memex/backup/`.
- **Per-vault layer**: `.memex/vault.json` (name, domains, commit identity), `.memex/local.md` (vault-only rules, rendered with precedence), `.memex/domains.json` (vault-only domains, e.g. `"extends": "engineering"`).
- **Domains are data**: `schema/domains.json` defines the presets and the default set. Nothing about domain names is hardcoded any more.
- Skills call `memex ctx`, `memex lint` and `memex commit` instead of tool paths.

### Added
- **`recall:` may be a short list.** A playbook's `recall:` can hold up to 5 lines (the test command, the interpreter, the database). Session start prints them all, so a session can use them without a lookup; the 14-line budget still holds.
- **`memex audit` names what to fix:** the queries that found nothing, the pages shown at session start that no session opened, and the files most work sessions opened in each repo. `/audit` carries them into its verdict.
- **Upkeep may run commands the vault lists.** `/verify` stays read-only on code repos, except for commands under "Commands upkeep may run" in the vault's `.memex/local.md`, for facts that need a run.
- `/auto-inbox`: scheduled material-value review and serial quick ingestion, with a read-only review mode, preserved deferred/no-material entries, no deletions and checks for overlapping wiki work. `/ingest` now states the shared admission test explicitly: compile source-supported knowledge the owner will revisit, with a clear purpose and a material addition or correction.
- `memex commit --only <files...>` commits a batch's named vault files and generated indexes while preserving unrelated staged and unstaged edits. Default commits are unchanged; scoped commits retain identity, lint and hooks, and refuse directories, paths escaping the vault and partial merge resolutions.
- **Vault git (local-only by default)**: repo-local `Memex Agent <memex-agent@localhost>` identity (also `author.*`/`committer.*`), no commit signing, local `core.hooksPath`, a pre-commit hook that also refuses other identities, and a pre-push hook that refuses everything. `memex commit` forces the identity through the environment (beating global and `includeIf` config), refuses to run with a remote or without its own repo, and adds a `Memex-Framework: <version> (<sha>)` trailer.
- The framework's own pre-commit hook and a CI check refuse knowledge folders, vault config and embedded repos.
- `memex init`, `memex sync [--check]`, `memex doctor [--fix]`, `memex ctx`, `memex index`, `memex lint`.
- **`memex-setup` skill** (`.claude/skills/memex-setup`, also `.agents/skills` for Codex): an agent opened in a fresh clone installs Memex end to end. It checks prerequisites, picks the vault folder, runs setup without prompts, puts `memex` on PATH, verifies with doctor, lint and tests, and reports the Obsidian clicks left.
- README rewritten: diagrams (overview, setup flow, rule propagation, guardrails), both setup paths, and a worked first session with real output.
- Setup always installs the `memex` CLI, even when no agent is found.
- Tests check that skills and docs only use real `memex` subcommands and `setup.sh` flags.
- Guard: protects managed files and `.memex/vault.json`, refuses deleting or moving a folder that holds the vault, and blocks `git clean -ff/-x/-X` and `git stash --all` there.
- MIT license.

### Added: unattended inbox
- **`/auto-inbox` skill** for scheduled runs: reviews every inbox capture for material value (`auto` · `review` · `no-material`), quick-ingests up to 10 clear keepers serially without asking, and leaves the rest in `inbox/` with a reason. It never deletes, switches to review-only when `wiki/` or `raw/` already has uncommitted changes, and starts its report with a one-line headline a scheduler can show. In Claude Code it runs on Claude Sonnet 5.5 at medium effort (`model:` and `effort:` frontmatter), whatever the session's model; other agents ignore those fields.
- `memex ctx auto-inbox`: the whole inbox (no 20-item cap) plus the vault's uncommitted changes outside `inbox/`.

### Changed: /verify checks what's due, not just the oldest 3
- `memex ctx verify` marks a page **due** when it was never verified, changed after its last check, or was last checked over 30 days ago. Due pages are listed by exposure (playbooks, which recall shows first, then repo-tied pages), then by reason and age; pages that aren't due are summarised on one line.
- `/verify` with no argument now checks the first 6 due pages (`all` or a number N also work) and does nothing when nothing is due, so unchanged pages aren't re-checked for the sake of it.
- **Runs don't trample each other.**
  - `/verify` stops with "SKIPPED: another vault run in progress" when `wiki/` or `raw/` has uncommitted changes.
  - `/auto-inbox` stops with "SKIPPED: /verify in progress" when a code snapshot is uncommitted, instead of mistaking it for a half-filed capture.
  - The session context's half-filed warning ignores code snapshots too.

### Added: task-aware recall, no source page per capture, upkeep helpers
- **Prompt recall** (`memex hook prompt`, installed as Claude Code's `UserPromptSubmit` hook).
  - Each prompt can bring up to 2 compiled pages that it names (a title or alias phrase, or a single-word alias) or is clearly about. "Clearly about" means its words in the page's title, aliases and summary are rare among compiled pages: summed IDF ≥ 6.5, with 2+ words found in ≤2 pages.
  - Pasted blocks, URLs, path prefixes, package names and generic words are ignored, and a page a session was already shown (at start or earlier) never repeats.
  - On 70 real first prompts it offered pages for 28, all on topic, and nothing for prompts with no matching page. It takes about 20 ms. `recall.prompt: false` turns it off.
- **Captures skip the source page.** Schema, `/ingest` and `/auto-inbox`: a `source_type: capture` note is compiled straight into its canonical pages, which cite its raw file. It gets a source page only when no compiled page fits, or for redaction or embedded-instruction warnings; real sources keep theirs. Before this, 108 source pages sat against 18 compiled pages, and 77 of them were near-copies.
- **`memex harvest --skip-captured`** marks sessions that already ran `memex capture` as skipped, so `/harvest` covers the sessions that captured nothing. `/harvest` runs it first.
- **`/verify`** is pinned to Sonnet 5.5 at medium effort in Claude Code, like `/auto-inbox`, for cheap scheduled runs.

### Added: `memex audit` and `/audit`, so "is Memex helping?" has numbers
- **`memex audit`** (`tools/audit.py`) reads Claude Code transcripts (`~/.claude/projects`, or `$MEMEX_TRANSCRIPTS`) and the vault for a window (`--days N`, default 14, or `--since`/`--until`). It reports, for sessions outside the vault and the framework:
  - use: % of sessions that looked up or captured, captures written vs refused by the duplicate gate, captures per full read;
  - retrieval: zero-hit and partial-only queries, follow-up reads, recalled pages opened later, stall alarms;
  - re-discovery: captures repeating an earlier capture from another session;
  - cost and latency: Memex's share of input and output tokens, time spent writing captures;
  - pipeline health: inbox, half-filed raw, conflicts, verified system pages, unreviewed pages, hot.md age, backup;
  - the vault's search benchmark, `meta/audit/search-benchmark.tsv` (`query<TAB>expected page`), with hit@1 and hit@3.
- `--record` appends the key numbers to the machine-local `.memex/audit.jsonl`, and each audit prints "was … in <window>" against the last recorded one. `--report` writes `meta/audit/<date>.md`; `--json` prints everything; `--lookups` lists every lookup with its output. Read-only otherwise, and runs in about 2 s.
- **`/audit` skill**: the numbers, then a judged sample of real lookups (relevance, used, impact, stale) with the 2026-11-06 audit's rubric, written into the report with a short verdict, then logged and committed.

### Changed: fewer, better captures, and claims checked against the code (audit follow-up)
- **Capture discipline.** The standing instructions (the CLAUDE.md / AGENTS.md block and the `memex` skill) now say:
  - capture only durable, *settled* knowledge, and search first;
  - add to what's already there with `--action update`;
  - put "as of" on volatile facts;
  - look things up before building, testing or running in a repo;
  - treat Memex as a lead to check against the code.
  - "Say the captured path at the end of your reply" is gone.
- **Duplicate gate.** `memex capture` refuses a new capture whose title says what an existing page, source or inbox item already says (≥60% of its words). It names the match, and for a source page the compiled page to update instead. `--new` overrides.
- **Folded sources.** `memex search` folds away source pages that a compiled page ranked above them already cites; `--all-sources` lists them.
- **`/verify` skill + `memex ctx verify`.** Check system pages and playbooks against the code they describe, read-only on the code.
  - The evidence is saved as a verbatim code snapshot in `raw/`, which stale claims are struck against.
  - Summaries are refreshed, and `verified_on`/`verified_at_commit` are filled in.
  - Code that settles an open conflict is attached as evidence, but the owner decides.
  - The ctx lists pages least recently verified first, plus each repo's main checkout from the session ledger.
- **Summaries follow the body.** The schema and `/ingest` now rewrite `summary:` and `> [!summary]` whenever an update changes what a page says is current.
- **Stale `hot.md` is flagged.** The vault session context marks `wiki/hot.md` when it hasn't been rewritten for over 7 days.

### Changed: retrieval and recall reach the moment of need (from the 2026-11-06 usage audit)
- **Search covers the inbox.** `memex search` now searches `wiki/` plus `inbox/` by default, and labels inbox hits "captured, not compiled or reviewed yet". Before this, knowledge was invisible for up to days after capture. `--in wiki` keeps the old scope; `--in inbox` is new.
- **Ranking.**
  - Compiled pages get a ×1.5 prior and per-capture source pages and inbox items ×0.8. BM25 length normalisation used to rank short dated sources above the canonical page.
  - A page whose title or an alias equals the query comes first.
  - `wiki/hot.md` is no longer searched.
  - The default limit is 5, and the header says how to see the rest.
  - On the audit's 25-query benchmark, hit@1 went from 9 to 22 and hit@3 from 18 to 23.
- **Recall.**
  - Matches `applies_to:` as well as `repo:`/`repos:`, and never picks source pages.
  - Lists playbooks first under "Before building, testing or running anything here", with an optional one-line `recall:` field (else the summary); other pages follow as background.
  - Each line says when the page was verified, or "not verified against code" for system pages.
  - The `More:` footer is never cut off.
- **Stall alarm.**
  - When the oldest inbox capture has waited longer than `recall.stall_hours` (default 24), SessionStart in other repos prints one line asking the agent to tell the owner.
  - The vault session context warns too, and also lists `raw/` files that were filed but never committed.
- **`/auto-inbox` resumes a run that died.** Untracked `raw/` files with no uncommitted wiki changes are compiled as the oldest items instead of forcing review-only forever. Any other dirty state makes the headline start with `auto-inbox: STALLED:`.

### Added: automatic memory (Phase 1)
- **Repo-aware recall:** a global SessionStart hook (`memex hook session-start`, Claude Code and Codex; Hermes on its first turn) prints what the wiki knows about the current repo: pages whose `repo:` matches, their open loops and linked decisions. It prints nothing when nothing matches.
- **Session ledger + `/harvest`:** a global SessionEnd hook records each session outside the vault in `.memex/sessions.jsonl`. `memex harvest` turns Claude Code and Codex transcripts (including Codex's JavaScript tool mode) into verbatim, redacted digests; the `/harvest` skill files them and compiles durable knowledge; `/close` runs it first. The `harvest` settings are `enabled`, `exclude` and `min_tool_calls`.
- **Better retrieval:** BM25-ranked `memex search` (with `--json`), `memex read "Page#Heading"`, `memex outline` and `memex related`. Skills use these before the Obsidian CLI.
- **`memex file`:** files an inbox item into `raw/<domain>/` without Obsidian, fixing links if it's renamed.
- **`memex backup`:** verified git bundles, pruning, and reminders in doctor and the session context.
- `repo:` on project pages; `recall`, `harvest` and `backup` settings written into new vaults' `vault.json`.

### Added: sync, move and uninstall
- **Optional private remote:**
  - attaching: `memex remote set <url>` (owner only) attaches one private repository. Public repositories (checked anonymously, again daily) and URLs with credentials are refused. The URL is stored machine-locally in `.memex/remote.json`;
  - syncing: vault sessions pull at start, `memex commit` pushes after every commit, and `memex pull [--merge]`, `memex push` and `memex remote` do it by hand;
  - joining from another machine: `bash setup.sh --vault <folder> --remote <url>` creates a vault that adopts the remote's history;
  - the pre-push hook allows only `memex push` to that URL, with a secret scan of the outgoing commits;
  - conflicts: a conflicting pull is rolled back and reported, `--merge` leaves markers to resolve, and the pre-commit hook refuses leftover markers. The log, `hot.md`, daily notes and indexes union-merge.
- **`memex move <path>`** (owner only): moves the vault and re-points the config, managed files and every agent's permissions, trust and instructions (the old Codex entries are removed).
- **`memex uninstall [--delete-vault --confirm NAME]`** and `bash setup.sh --uninstall` (owner only):
  - first commits, pushes and writes a verified backup bundle;
  - removes every agent block, hook, permission and skill Memex added, plus the CLI, `~/.config/memex`, the framework's hook and exclude lines, and the `# Memex` PATH line (if `~/.local/bin` is otherwise empty);
  - then deletes the vault, or leaves it as plain Markdown + git;
  - finishes with a leftover scan (`python3 tools/vault.py leftovers`). It works even if the vault folder is already gone.
- **`memex-uninstall` skill:** an agent prepares, backs up and verifies, and hands the owner the one command to run.
- **Guard:** agents can't attach or change the remote, move the vault, uninstall, or run raw `git push`/`git remote` changes in the vault. Allow and deny tests cover each case.

### Changed
- **`/ingest` no longer interviews you.** It sends one message with the takeaways, a drafted take (why it's here, surprising, doubtful; or what to emphasize, for engineering) and the page plan, then waits for **ok** or your changes. An approved draft is stored in `> [!mine]`, headed `(agent's draft, approved YYYY-MM-DD)`. Your own words replace it wherever you give any.
- **Other projects write only through the inbox.** Agents outside the vault capture (`memex capture`, with `--action update|supersede|delete` for existing pages) and never edit vault files. The "small direct fix" instruction and the global `Edit` permissions for the vault are gone. The guard refuses file-tool and shell writes, `memex rm`/`memex file` and `obsidian` writes into the vault from sessions outside it.
- **Reading:** read whole pages by default. Search results show each page's length, and outline → section is only for pages over 150 lines.
- **`memex harvest`:** a transcript in a format the parser doesn't recognize is listed as UNPARSED and never skipped as trivial.

### Fixed
- Guard: case-insensitive path matching on macOS (a differently-cased path used to pass), and non-ASCII vault paths in the fail-closed check.
- Secret scans no longer skip `meta/tools/` inside the vault.

## 2026-09-27: Codex and Hermes, autonomous upkeep
### Added
- **Codex and Hermes support** next to Claude Code. The vault's skills are shared through `.agents/skills`, and Codex gets hooks and command rules in `.codex/`. The schema explains `$skill` syntax and how to handle Claude-only features.
- **`memex` CLI** (`meta/tools/memex.py`): `search`, `read`, `context`, `capture`, `rm`, `commit`, plus `hook hermes`. It works the same in every agent and without Obsidian.
- **`integrate.py`**, run by `setup.sh`: for each agent it installs the `memex` command, a global `memex` skill and instructions, permissions to read and write Memex from any project without prompts, and the guard hook. It merges into existing configs, re-runs cleanly, and `--remove-agents` undoes it.
- **Test suite** (`meta/tools/test_memex.py`) and CI on macOS and Linux, Python 3.9 and 3.12.
- Docs: README, Architecture guide, contributing and security policies, issue and PR templates.

### Changed
- **Autonomy**: agents act without asking inside the ownership rules and report afterwards. `/inbox` and `/close` no longer wait for an OK, redactions are applied then reported, `/ask` files reusable answers, and deletions go through `memex rm` (link check, copy in `.trash/`).
- **One guard for every agent**: `guard.py` understands Claude Code, Codex (`apply_patch`, argv shells) and Hermes (`write_file`, `patch`, `terminal`) payloads, and now also checks shell commands.
- The pre-commit hook also refuses changes to existing `raw/` files.
- Every skill finishes with `memex commit` (index, lint, commit) instead of separate steps.
- The session-start context moved from bash to Python, so it works on Linux too.
- The capture skill `memex-capture` was replaced by the broader `memex` skill.

## 2026-09-26: initial framework
- Schema, path rules, 9 skills, 2 subagents, guard and session hooks, page templates, Obsidian dashboards and Web Clipper template, index builder, lint, pre-commit secret scan, setup script, Manual and Design Rationale.
