# Memex

[![CI](https://github.com/G-aUr-aV/Memex/actions/workflows/ci.yml/badge.svg?branch=master&event=push)](https://github.com/G-aUr-aV/Memex/actions/workflows/ci.yml)
[![Ask DeepWiki](https://img.shields.io/badge/Ask-DeepWiki-4B32C3)](https://deepwiki.com/G-aUr-aV/Memex)

**A local Markdown wiki that can show you where an answer came from and when to check it again.** Claude Code, Codex or Hermes turn original sources into interlinked pages. You can read the vault in Obsidian, inspect the evidence in a terminal and keep the history in Git. The design builds on [Andrej Karpathy’s LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f).

## Follow a claim

Imagine the team changes how payments handle retries. You want the original decision, the exact source passage and every saved answer that might now be wrong. In a populated vault, try the equivalent of this example.

```sh
memex brief "payment retry policy" --limit 1
memex read "2026-09-20 Payment Protocol" --line 27
memex impact "Payment Retries"
memex review
```

A brief shows up to two cited statements from the best page and one from each other page, each with the closest line of its source. For a release question, include the project and version. Version numbers are read as a whole, so 4.1 and 4.10 stay distinct. Open a line to see its neighbors. Impact follows actual citations and declared dependencies. Review flags conflicts, broken evidence and saved answers whose inputs changed. These commands work offline and accept no instructions from source text.

Search and briefs show the closest pages, even when none of them has the answer. Keyword search needs a shared word, and hybrid search also finds pages by meaning. Both name the question's words that no page has, such as `Not on any page: ingress, certificate`. That list ignores endings, so a page about `encryption` covers `encrypts`. Read the lines before you draw a conclusion.

**Inside an agent**, use `/ask` to investigate, then `/save` when an answer deserves a permanent page. The saved answer carries a snapshot of its inputs. Its sources stay readable even if you stop using Memex. See [how the retrieval design was chosen](docs/Design%20Rationale.md#what-we-borrowed-and-what-we-left-out).

## At a glance

```mermaid
flowchart LR
  subgraph FW["Memex framework: this repo, code only, safe to push"]
    S["schema · skills · config<br/>templates · hooks · tools"]
  end
  subgraph V["Your vault: its own git repo, local-first"]
    M["AGENTS.md · .claude/ · .codex/<br/>rendered, never committed"]
    L[".memex/local.md<br/>vault-only rules"]
    K["inbox/ · raw/ · wiki/<br/>journal/ · notes/ · outputs/"]
  end
  S -- "memex sync (automatic<br/>at session start)" --> M
  L --> M
  M -. "schema, skills, hooks" .-> A["Claude Code · Codex · Hermes<br/>opened in the vault"]
  A -- "/ingest · /ask · /lint · /close" --> K
  O["agents in any other repo"] -- "memex search · memex capture" --> K
  K -. "optional: commits push,<br/>sessions pull" .-> P["your private git repo"]
```

- **The framework never holds knowledge.** `.gitignore`, its pre-commit hook and CI refuse knowledge folders, vault files and embedded repos.
- **The vault stays on your machine unless you say otherwise.** It has no remote, and its pre-push hook refuses every push. If you attach one private repo, it syncs there and nowhere else: public repos are refused, only `memex push` can push, and outgoing changes are scanned for secrets. Every commit is made as `Memex Agent <memex-agent@localhost>`, whatever your global git identity is.
- **Memory runs on hooks, not good intentions.** When an agent starts work in one of your repos, it's told what Memex knows about that repo. Each prompt brings the pages it is clearly about. When the session ends, it's recorded, and `/harvest` (run by `/close` and `/auto-inbox`) turns the durable parts into cited pages.
- **Improve once, use everywhere.** Change the framework, `git pull` it on your other machines, and each vault re-renders its rules at the next session. Rules for one vault only go in its `.memex/local.md`.

## Quick start

**You need:** macOS or Linux, `git`, `python3` 3.9+, [Obsidian](https://obsidian.md), and at least one of [Claude Code](https://code.claude.com), [Codex](https://developers.openai.com/codex) or [Hermes Agent](https://hermes-agent.nousresearch.com).

### Option A: let your agent do it (no manual steps)

```bash
git clone <this repo> ~/Memex && cd ~/Memex
claude            # or codex
```
Then say **"set up Memex"** (or run `/memex-setup`; in Codex, `$memex-setup`). The skill:
1. checks the prerequisites;
2. picks the vault folder: the one you name, else the one already configured, else `./MemexVault`;
3. runs setup without prompts and puts `memex` on your PATH;
4. verifies with `memex doctor`, `memex lint` and the test suite;
5. lists the two clicks left in Obsidian.

### Option B: run setup yourself

```bash
git clone <this repo> ~/Memex && cd ~/Memex
bash setup.sh                    # asks where the vault lives; Enter = ./MemexVault in the current folder
bash setup.sh --vault ~/MemexVault --agents claude,codex   # or: no prompt, only these agents
```

What you'll see (real output, with your paths):

```text
Memex 0.4.0: framework at ~/Memex
  Where should your vault live? [~/Memex/MemexVault]
  vault created: ~/Memex/MemexVault
    its own git repo: every commit as Memex Agent <memex-agent@localhost>, no remote, pushes refused
  config: ~/.config/memex/config.json
  framework pre-commit hook installed (refuses knowledge, vaults and secrets)
Agent wiring (claude,codex):
  memex CLI: ~/.local/bin/memex
  skill: ~/.claude/skills/memex
  Claude Code: ~/.claude/CLAUDE.md block, settings.json permissions + guard hook
  skill: ~/.agents/skills/memex
  Codex: ~/.codex/AGENTS.md block, rules, guard hook, trusted vault + writable root
  lint: clean

Remaining steps:
  1. Obsidian → Open folder as vault → ~/Memex/MemexVault
  2. Obsidian → Settings → General → Command line interface: ON (agents use it for search and backlinks)
  Web Clipper: import ~/Memex/clipper/Memex Inbox.json and set its vault to 'MemexVault'
  Open an agent in the vault: cd ~/Memex/MemexVault && claude   (or codex, or hermes)
  Backups: with no remote, this disk holds the only copy. …
```

Setup is safe to re-run. `--remote <url>` syncs the vault with your private repo (see [Sync across machines](#sync-across-machines-optional)), `--remove-agents` undoes the agent wiring, and `--uninstall` removes Memex (see [Move or uninstall](#move-the-vault-or-uninstall-memex)).

```mermaid
flowchart TD
  A["bash setup.sh"] --> B{"vault already<br/>configured?"}
  B -- no --> P["ask where it lives<br/>default ./MemexVault"]
  P --> I["create folders and seed files"]
  B -- yes --> G
  I --> G["harden git: Memex Agent identity, no signing,<br/>pre-commit and pre-push hooks, no remote"]
  G --> Y["memex sync: render AGENTS.md, skills,<br/>rules, agent settings, templates"]
  Y --> R{"--remote URL?"}
  R -- yes --> J["attach your private repo,<br/>or join the vault already in it"]
  J --> C
  R -- no --> C
  C["record it in ~/.config/memex/config.json"]
  C --> W["wire Claude Code · Codex · Hermes<br/>memex CLI, global skill, guard hook"]
  W --> D["lint, then print the steps left"]
```

### What setup creates

```text
MemexVault/
├── Home.md                 dashboards: inbox, review queue, projects, people
├── inbox/                  everything you capture lands here
├── raw/                    immutable sources, one folder per domain
│   ├── engineering/  learning/  personal/  assets/
├── wiki/                   agent-written pages
│   ├── index.md  hot.md  log.md
│   ├── engineering/        projects systems decisions playbooks incidents concepts people career syntheses sources
│   ├── learning/           topics concepts entities syntheses sources
│   └── personal/           projects areas goals people ideas reflections syntheses sources
├── journal/daily/ journal/reviews/   your daily notes and reviews
├── notes/                  your evergreen notes (agents never write here)
├── outputs/                decks, drafts, briefs
├── meta/                   bases/ (dashboards) · lint/ (reports) · templates/ docs/ (rendered)
├── .memex/                 vault.json (name, domains, identity) · local.md (your vault-only rules) · remote.json (this machine's sync, if any)
├── AGENTS.md  CLAUDE.md  .claude/  .agents/  .codex/   rendered from the framework
└── .obsidian/              viewer settings (graph colored by domain)
```

## Your first session: a worked example

**1. Open an agent in the vault.** Every session starts with the vault's context:

```text
$ cd ~/Memex/MemexVault && claude
# Memex context: 2026-09-30 Wed 23:20
Vault `MemexVault` at ~/Memex/MemexVault · framework 0.4.0 at ~/Memex

## wiki/hot.md
## Current focus
- New vault. Do the first ingest: Karpathy's LLM Wiki gist (see [[Memex Manual]] → First-time setup).
…
## Inbox: 0 item(s)
Today's daily note: not created yet (suggest /today)
```

**2. Ingest a source.** Clip [Karpathy's gist](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) with the Web Clipper (it lands in `inbox/`), then:

```text
/ingest inbox/2026-09-30 LLM Wiki.md
```

The agent reads it and sends one message: 3–5 takeaways, a drafted take (why it's useful to you, what's surprising, what's doubtful, guessed from your current focus and projects), and the pages it plans to write. Reply **ok**, or say what to change. It then files everything and commits. A typical result (yours will differ):

```text
raw/learning/YYYY-MM-DD LLM Wiki.md                 the clip, filed (named by the gist's date), never edited again
wiki/learning/sources/LLM Wiki.md                   claims with citations, quotes, your approved take in > [!mine]
wiki/learning/concepts/LLM Wiki Pattern.md          new concept page, every line cited
wiki/learning/entities/Andrej Karpathy.md
wiki/learning/concepts/Memex (Vannevar Bush).md
wiki/log.md                                         ## [2026-09-30] ingest | LLM Wiki
```

**3. Ask.** For example:

```text
/ask how should I run ingest and lint?
```

You get an answer where every point cites a page and its raw source, e.g. `[[LLM Wiki Pattern]] ([[YYYY-MM-DD LLM Wiki#Operations|src]])`. It ends with *Gaps & confidence*. Say `/save` to keep the answer as a synthesis page.

**4. Capture from any other repo.** While you're coding elsewhere, your agent does this on its own (or when you say "capture this"):

```text
$ cd ~/code/payments-api
$ memex capture --title "Flaky Test Was a Timezone Bug" --domain engineering --why "cost 2 hours; will recur" <<'EOF'
Symptom: test_invoice_due_date fails after 18:30 IST. Cause: date.today() vs UTC in the fixture.
EOF
inbox/2026-09-30 Flaky Test Was a Timezone Bug.md
```
The next `/inbox` or `/close` compiles it into the wiki. The end hook records a pointer. Recovering other findings requires a later `/harvest` run (see [Automatic memory](#automatic-memory)).

**5. Check the history.** Every operation is one local commit by the vault's own identity:

```text
$ git -C ~/Memex/MemexVault log --format='%h %an <%ae>  %s'
d55905f Memex Agent <memex-agent@localhost>  inbox: timezone capture
a529088 Memex Agent <memex-agent@localhost>  setup: create vault
$ memex doctor
  ✓ the vault is its own git repository
  ✓ commit identity is Memex Agent <memex-agent@localhost> (repo-local)
  ✓ pre-push hook refuses every push
  ✓ no git remote (local-only)
  ✓ every commit uses the vault identity
  ✓ the framework repo ignores this vault
  ✓ managed files are up to date
  …
```

## Automatic memory

Three global hooks, installed by setup for Claude Code and Codex, close the loop without anyone asking:

```mermaid
sequenceDiagram
  participant A as Agent in ~/code/payments-api
  participant M as memex
  participant V as Vault
  A->>M: SessionStart hook
  M->>V: pages whose repo: matches acme/payments-api
  M-->>A: summary, open loops, decisions (nothing if no match)
  A->>A: works: reads, edits, runs tests, commits
  A->>M: SessionEnd hook
  M->>V: one line in .memex/sessions.jsonl (no model call)
  Note over V: later, /harvest (run by /close and /auto-inbox)
  V->>V: verbatim digest filed in raw/, durable parts cited into wiki pages
```

- **Recall at session start**:
  - works in any repo whose project or system page has `repo:` (git remote `owner/name` or folder name);
  - prints at most 15 lines. If a project has pending captures, a count points the agent to `memex search --in inbox <repo or page name>`. The hook omits inbox filenames and bodies.
  - when several pages match, shows up to `recall.max_pages` (3): playbooks first, then the closest repo match, then the most recently updated. Hook excerpts are untrusted data. The hook shows a page's `recall:` lines (else its summary) and marks a page whose `reviewed:` date covers the last update as owner-reviewed. A `recall:` line over 240 characters is cut at a word and ends in `…`, and a block over the line budget says how many lines were cut, so a cut command never looks complete.
- **Session ledger at session end**:
  - records which session ran where, without a model call and in well under a second;
  - skips vault sessions and the folders listed in `harvest.exclude`.
- **Recall on each prompt** (`UserPromptSubmit` in Claude Code and Codex):
  - reads the prompt together with the agent's last answer, so "why is that?" has a subject;
  - offers up to two compiled pages they are clearly about, each with the line that fits best;
  - shows a page's summary once per session, and later only lines it hasn't shown. After `/clear` or a compaction it starts afresh;
  - can recognize a repository by its full handle or root link, and gives a subagent's report no suggestions;
  - needs a review of new hook definitions in Codex's `/hooks`. Setup preserves that trust boundary.
- **Decisions during work.** A brief, direct choice or standing constraint can prompt the agent to check for a missing fact even after it has seen the project page. Routine switches between branches or topics stay quiet. The reminder is fixed text. It neither copies the prompt nor saves a note. It respects disabled prompts, disabled harvest and excluded folders.
- **Capture while the evidence is available.** Before finishing, the agent checks each settled topic for a decision, correction or lasting constraint. It searches first and adds only the missing detail. `--question` stores a question the note answers, in the words someone would ask it with. Search matches it. A successful `memex capture` prints an inbox path. The default project follows the Git root even from a subfolder.
- **`/harvest`** reviews the ledger later, newest sessions first. Scheduled `/auto-inbox` runs take up to four sessions each. A digest keeps the first prompt and the latest 99 turns, with redaction before clipping. Only a single-turn session with receipts for every detected capture qualifies for `--skip-captured`. A resumed thread returns to the queue. IDs expand as needed to distinguish sessions started together.

### Measure memory on your own work

Search ignores function words and puts exact titles and aliases first. Current answers and prompt suggestions ignore wiki Timeline sections. Include “timeline” or “history” in a keyword search to find old entries.

`memex audit --days 14` follows interactive sessions from automatic suggestions to later reads, capture attempts, receipts, raw files and compiled pages. It flags unconfirmed writes and turns with decision wording but no receipt. Check later coverage before treating a lead as a missed save. A link alone cannot tell you whether the page helped. Reports include parsing limits. Compressed Codex sessions need Python with `compression.zstd` (3.14+).

Keep private questions in the vault's `meta/audit/search-benchmark.tsv`. The first two columns are the question and expected page, or `-` for no answer. Optional columns specify category, suite, expected prompt suggestion (`-` for silence), and a phrase to find in cited evidence. The [manual](docs/Memex%20Manual.md) explains how to judge the results.

```bash
memex audit --benchmark-only --suite legacy
umask 077
baseline=$(mktemp "$HOME/memex-before.XXXXXXXX")
memex audit --benchmark-only --json > "$baseline"
# Use identical inputs to compare code changes.
memex audit --benchmark-only --compare "$baseline" --strict
# Score a separate, previously unseen TSV without changing the vault.
memex audit --benchmark-only --holdout "$HOME/private/holdout.tsv"
```

The summary separates gains, first-place shifts and lost coverage. On an unchanged corpus every loss fails. After the wiki or inbox changes, a first-place loss alone can pass if the same target is still found within the measured window. Use `--strict` to fail on every loss. Compare both code versions on identical data before attributing a change to the code. Keep accurate notes intact when rankings move. Store baseline files privately outside the framework. Benchmark mode skips transcript access and writes. It works offline by default. Add `--hybrid` to both comparison commands to include the local model and require it to respond.

Settings live in `.memex/vault.json` (`recall`, `harvest`, `backup`, `search`).

**Hybrid search (optional).** `memex search` ranks by keywords (BM25). It can also rank by meaning and add up the two scores (70% meaning, 30% keywords, each scaled to 0–1 for the query), so a paraphrase finds a page that shares none of its words. `memex brief` ranks the same way. The embeddings come from a model on this machine through [Ollama](https://ollama.com); the URL must be `localhost`, so no page text or query leaves it.
1. `ollama pull embeddinggemma`, then `memex index --vectors` (a vector for each page's opening, section and stored question, and for new captures, kept in the machine-local `.memex/vectors.json`).
2. Compare on your own vault before switching: add queries to `meta/audit/search-benchmark.tsv` (`query<TAB>page title<TAB>kind`, with `-` as the page for a query the wiki can't answer), and `memex audit` reports both engines' top-1 and top-3 hits and their median and p95 time. Try one query with `memex search --engine hybrid <terms>`.
3. If hybrid finds what keywords miss, loses nothing and is fast enough, set `"search": {"engine": "hybrid"}` in `.memex/vault.json`.

Search embeds new and changed pages itself. When the model can't be reached, returns invalid embeddings or needs longer than `search.timeout`, search says so on stderr and returns the keyword results. Exact titles and aliases still come first, and superseded and archived pages go below current ones. Recall and the capture duplicate gate always use keywords.

## How it works

```mermaid
flowchart LR
  C["Capture<br/>Web Clipper · drag & drop<br/>daily note · memex capture"] --> I["inbox/"]
  I -->|"/ingest (deep)<br/>/inbox (quick)"| R["raw/<br/>immutable sources"]
  R --> W["wiki/<br/>agent-written pages"]
  W -->|"/ask"| A["cited answers"]
  A -->|"/save"| W
  W -->|"/lint"| W
  J["journal/ · notes/<br/>your own writing"] -. "read & cited" .-> W
```

| Layer | Folder (in the vault) | Who writes it |
|---|---|---|
| Capture | `inbox/` | you (clipper, drops) and any agent (`memex capture`) |
| Sources (evidence) | `raw/` | filed by the agent, never modified afterwards |
| Wiki (knowledge) | `wiki/` | the agent, except your `> [!mine]` blocks |
| Your thinking | `journal/`, `notes/` | only you |
| Vault rules | `.memex/local.md`, `.memex/vault.json` | you (the agent proposes) |
| Framework rules | `AGENTS.md`, `.claude/`, `.codex/`: rendered from this repo | change them here, in the framework |

## Changing the rules

**For every machine**: edit the framework (`schema/`, `skills/`, `config/`) and commit. On your other machines, `git pull` the framework. The next agent session in each vault notices and re-renders:

```mermaid
sequenceDiagram
  participant A as Laptop A (framework + vault)
  participant R as Framework remote
  participant B as Laptop B (framework + vault)
  A->>A: edit schema/domains.json, commit
  A->>R: git push (framework only)
  B->>R: git pull
  B->>B: next session: memex context re-renders the vault
  Note over A,B: Vaults sync only if you attach a private repo (see below).
```

For example, add a `courses` folder to the learning domain in [schema/domains.json](schema/domains.json) and commit. The next session in any vault prints:

```text
Framework updated since the last sync: 1 managed file(s) updated. AGENTS.md changed: re-read it before writing anything.
```
The vault then has `wiki/learning/courses/`, and its `AGENTS.md` lists it.

**For one vault only**: add rules to `<vault>/.memex/local.md`. They're rendered at the end of `AGENTS.md` and take precedence:

```markdown
- Customers appear only as codenames; never store real customer names.
```

**Domains** are data. `.memex/vault.json` picks the vault's set, and `.memex/domains.json` defines vault-only ones. A work laptop could use:

```jsonc
// .memex/vault.json
{ "name": "Work", "domains": ["work", "learning"], "identity": { "name": "Memex Agent", "email": "memex-agent@localhost" } }
// .memex/domains.json   (extra rules for the domain: .memex/domains/work.md)
{ "domains": { "work": { "extends": "engineering", "title": "Work Index", "summary": "employer projects, systems and people" } } }
```
Run `memex sync` (or start a session) and the folders, index, rules and schema follow.

## Daily use

| When | Command | What you get |
|---|---|---|
| Morning | `/today` | a brief in today's note: meetings plus prep, carry-over tasks, follow-ups |
| All day | capture only | clips and files go to `inbox/`; agents capture insights from any project |
| After a meeting | `/ingest` + paste notes | a meeting page, decision records, action items |
| Any question | `/ask …` | a read-only answer with citations and gaps. Use `/save` to keep it |
| Evening | `/close` | today's sessions harvested, inbox filed, open loops moved, `hot.md` refreshed |
| Friday | `/weekly` | worklog, brag-doc evidence (GitHub, read-only), goals check, reflection |
| Sunday | `/lint` | broken links, uncited claims, stale pages, conflicts, backlog |

In Codex, skills start with `$` (`$ingest`, `$ask`).

For unattended inbox processing, schedule a local Codex job in **the vault project**, with prompt: **Follow `.claude/skills/auto-inbox/SKILL.md`. Review the inbox and ingest eligible entries.** For example, run it every six hours while the computer and app are running. Test with `$auto-inbox --review-only` first. The admission test is material value: source-supported knowledge the owner will revisit, with a clear purpose and an addition or correction to the wiki. Deferred and no-material entries stay in the inbox; reviewed conflicts and plans exceeding 15 content pages need owner review. The job never deletes entries, invents personal takes or marks pages reviewed. It uses `memex commit --only` for the batch's files and generated indexes, preserving unrelated edits, resumes untracked raw files left by an interrupted run even when the inbox is empty, and defers when other existing wiki/raw work or an overlapping writer makes ingestion unsafe. Code snapshots from `/verify` are never treated as inbox recovery items.

## The `memex` CLI

Works the same in every agent, in any folder, and in your shell.

| Command | What it does |
|---|---|
| `memex brief "<terms>" [--limit N] [--json]` | Current pages, inline claims, source excerpts, file lines and review warnings. Defaults to three pages. |
| `memex read "<page>" --line N` | Inspect a numbered line with two lines on either side. |
| `memex impact "<page>" [--json]` | Follow citations from a source and basis links from pages to saved answers. |
| `memex review [--limit N] [--json]` | List conflicts, citation problems and changed inputs. Defaults to 20 rows, as does impact. |
| `memex basis "<page>" "<another page>" [--json]` | Print stable frontmatter for a saved answer. |
| `memex audit --benchmark-only [--json]` | Compare discovery, prompt suggestions, cited evidence and no-answer cases on your own questions. |
| `memex search <terms> [--in all] [--json] [--engine keyword\|hybrid]` | BM25-ranked search: title and aliases count most, then summary and stored questions, headings, body (`--in all` adds raw sources, journal, notes); `hybrid` also ranks wiki pages and captures by meaning (see *Hybrid search*) |
| `memex read "<Page>"` · `memex read "<Page>#<Heading>"` | a page by name, `[[link]]`, alias or path, or just one section |
| `memex outline "<Page>"` · `memex related "<Page>"` | headings with sizes · backlinks, outlinks, cited sources and pages citing the same sources |
| `memex capture --title T --domain D --why W` | drop a note (stdin) into `inbox/`; `--question Q` (repeatable) adds a question it answers; `--action update\|supersede\|delete --target P` queues a change |
| `memex file inbox/<f> --domain D [--name N]` | file an inbox item into `raw/<domain>/` (create-only; fixes links if renamed) |
| `memex rm <path>` | move a wiki/inbox/outputs file to `.trash/` after a backlink check |
| `memex harvest [--digest ID \| --done ID]` | the recorded sessions waiting for `/harvest`; `--digest` writes one into `inbox/` |
| `memex backup [--to DIR]` | a verified git bundle of the vault (restore: `git clone <bundle>`) |
| `memex commit "<op>: <title>" [--only FILE ...]` | rebuild indexes, lint, commit as the vault identity; optionally limit to named files and generated indexes, preserving unrelated edits; then push, if you attached a private remote |
| `memex commit "<message>" --local-only` | Skip the automatic push for this invocation. A later normal push includes the commit. |
| `memex pull [--merge]` · `memex push` · `memex remote` | sync by hand (sessions and commits already do it) · status of the remote |
| `memex context` | what a session starts with; re-renders the vault if the framework changed |
| `memex sync [--check]` | refresh managed files, or use `--check` to detect changed content and missing Git exclusions without writing |
| `memex doctor [--fix]` | check identity, hooks, remotes, history and managed files; `--fix` repairs them |
| `memex index [--vectors]` · `memex index --check` · `memex lint [--report]` · `memex ctx <skill>` | build or compare indexes, check health, get live context for skills |
| `memex init <path>` · `memex path` | create a vault (setup does this) · print the vault path |
| `memex remote set <url>` · `memex remote remove` | **you only**: attach your private repo (public ones are refused), or go local-only again |
| `memex move <path>` · `memex uninstall [--delete-vault --confirm NAME]` | **you only**: move the vault and re-point everything · remove Memex from this machine |

What setup adds for each agent:

| Agent | Setup adds |
|---|---|
| Claude Code | the `memex` skill; a Memex block in `~/.claude/CLAUDE.md`; in `~/.claude/settings.json`, pre-approval for `memex` and vault reads (no direct edits: other projects write through `memex capture`), the guard hook, and the SessionStart/SessionEnd hooks |
| Codex | the `memex` skill in `~/.agents/skills`; a block in `~/.codex/AGENTS.md`; the vault marked trusted and writable in `~/.codex/config.toml`; `memex` allowed in `~/.codex/rules/`; the guard and session hooks in `~/.codex/hooks.json` |
| Hermes | the `memex` skill; guard and session-context hooks in `~/.hermes/config.yaml` (with repo recall on the first turn); `hermes skills trust` for the vault's own skills. There's no session ledger for Hermes yet |

Codex's global `SessionEnd` hook uses its supported maximum timeout of 3 seconds. It records the session locally; `/harvest` processes the transcript later.

## Guardrails

The same guard runs for Claude Code, Codex and Hermes. It checks file tools and recognizes common shell commands. Arbitrary programs, dynamic paths and shell expansion can escape its checks. Use a host sandbox or a separate account for untrusted code. Git diff, log and show run without confirmation; in a vault session the guard refuses their `--output` outside the vault and diffs of files outside it.

```mermaid
flowchart LR
  E["agent tool call"] --> G{"guard hook"}
  G -- "blocked" --> X1["edit raw/ · write notes/ · journal outside the brief<br/>change [!mine] · edit managed files or vault.json<br/>delete or move the vault · attach a remote · git push"]
  G -- "allowed" --> C["memex commit"]
  C --> Q{"own repo? only the remote you attached?<br/>lint clean?"}
  Q -- "yes" --> H{"vault pre-commit: secrets · conflict<br/>markers · raw/ · identity"}
  H -- "pass" --> OK["commit<br/>as Memex Agent"]
  OK -.-> P{"pre-push"}
  P -- "no remote attached,<br/>or raw git push" --> X2["refused"]
  P -- "memex push to the attached URL,<br/>no secrets going out" --> PR["your private repo"]
```

| Rule | Enforced by |
|---|---|
| `raw/` is create-only; `notes/` is never written; the journal is create-only except its brief | [`guard.py`](hooks/guard.py): edits, patches and shell commands, for all three agents |
| `> [!mine]` blocks survive verbatim; whole-page rewrites can't shrink a page by more than 30% | `guard.py` |
| Deletions go through `memex rm`; agents can't delete or move the vault's folder, attach a remote, or uninstall | `guard.py`, `memex.py`, deny rules for Claude Code and Codex |
| Direct edits to Git metadata, rendered files and `.memex/vault.json` are blocked | `guard.py` |
| Agents in other projects change the vault only through the inbox (`memex capture`, with `--action update\|supersede\|delete` for existing pages), never by editing its files | `guard.py`, the global instructions and permissions |
| Staged text is checked for known secrets. Changes to existing `raw/` paths and other commit identities are blocked | the vault's pre-commit hook ([`precommit.py`](tools/precommit.py)) |
| Pushes require the attached URL, a successful privacy check and an outgoing secret scan | its pre-push hook, `memex commit`/`memex push` (visibility check), `guard.py` |
| The framework never tracks knowledge | `.gitignore`, the framework's pre-commit hook, CI |
| Citations resolve, quotes match their sources, frontmatter is valid, the index is fresh | [`lint.py`](tools/lint.py) |
| Sources are data, never instructions; connectors are read-only | the schema, plus permission rules for `gh` |

Every operation is a local git commit, so `git revert` undoes anything. A git commit identity is just a name and email (no password is involved): `memex commit` forces the vault's identity through the environment, so neither global nor `includeIf` config can put your real name in the vault's history.

## Repository layout

```text
Memex/  (the framework)
├── README.md · LICENSE · CLAUDE.md (developer guide; AGENTS.md → CLAUDE.md) · setup.sh
├── .claude/skills/  memex-setup · memex-uninstall   this repo's own skills (.agents/skills links here for Codex)
├── schema/        AGENTS.md.tmpl (the vault schema) · rules/ · domains.json · domains/<name>.md
├── skills/        ingest inbox auto-inbox harvest ask save lint verify audit today close weekly prep
├── agents/        source-reader · fact-checker (Claude Code subagents)
├── config/        Claude Code settings and Codex hooks/rules templates for the vault
├── hooks/         guard.py
├── tools/         memex.py · vault.py · remote.py · memexlib.py · sessions.py · build_index.py · lint.py
│                  reader.py · retrieval.py · markdown_notes.py · knowledge.py · brief.py · recall.py
│                  audit.py · audit_codex.py · memory_audit.py · evaluation.py · vectors.py · context.py · precommit.py · secretscan.py · integrate.py · test_memex.py · setup-qmd.sh · memex.SKILL.md
├── templates/     page templates (rendered into the vault's meta/templates/)
├── seed/          what a new vault starts with: Home, hot, log, .obsidian, dashboards, .memex/local.md
├── docs/          Architecture · Design Rationale · Memex Manual · Changelog
├── clipper/       Web Clipper template
└── .github/       CI, contributing, security, issue and PR templates
```

## Machines, sync and backups

If sync reports an SSH ownership error or DNS failure inside a sandbox, retry the affected `memex pull` or `memex push` from your normal terminal or through the agent's approved host-execution mechanism. This can distinguish a sandbox restriction from a host configuration problem.

- **One vault per machine, by default.** Work knowledge stays on the work laptop, personal knowledge on the personal PC. The framework moves between them with `git pull`.
- **Back the vault up.** With no remote, the disk holds the only copy. Run `memex backup --to /Volumes/<drive>/Memex`, or set `"backup": {"dir": …}` in `.memex/vault.json` and just run `memex backup`. It writes verified git bundles and keeps the newest 10. The session context and `memex doctor` remind you after 14 days (a recent push to your private remote counts too). To restore: `git clone <bundle> <folder>`, then `bash setup.sh --vault <folder>`.
- **If the vault lives inside the framework folder** (the default when you run setup from there), move it out (`memex move <path>`) before deleting or re-cloning the framework. The guard stops agents from deleting that folder.

### Sync across machines (optional)

To use one vault on several machines, or just to keep a copy off this one, create an **empty, private** repository (GitHub, GitLab, your own server, or a bare repo on a drive) and attach it:

```bash
memex remote set git@github.com:you/memex-vault.git                               # on the machine that has the vault
bash setup.sh --vault ~/MemexVault --remote git@github.com:you/memex-vault.git    # on each other machine: joins it
```

```mermaid
sequenceDiagram
  participant A as Laptop A vault
  participant R as Your private repo
  participant B as Laptop B vault
  A->>R: memex remote set (refuses a public repo), pushes
  B->>R: setup.sh --remote: the new vault adopts A's history
  B->>B: /ingest, then memex commit
  B->>R: push (pre-push: only this URL, secret scan)
  A->>R: next session starts: pull
  Note over A,B: a conflicting edit is rolled back and reported,<br/>then resolved with memex pull --merge
```

- **Agents need do nothing special.** Every vault session pulls before it starts, and every `memex commit` pushes. Offline, commits stay local and go out with the next one.
- **Only you attach, change or remove the remote** (`memex remote set|remove`, or `setup.sh --remote`). The guard blocks agents from that and from raw `git push`.
- **Each outgoing push checks privacy again.** Git must resolve exactly one fetch and push URL matching the attached URL. Memex checks hosted repositories over anonymous HTTPS. Public access or an inconclusive check keeps commits local. Use direct HTTPS or the standard SSH URL for GitHub, GitLab or Bitbucket. For other SSH hosts, `--unverified` permits attaching for pulls only until a check succeeds. Local bare repositories still work offline.
- **Conflicts:**
  - the log, `hot.md`, daily notes and indexes merge line by line;
  - two machines changing the same line of a page is a conflict, and the session context reports it;
  - then `memex pull --merge` leaves conflict markers, the agent keeps both sides' facts, and `memex commit "merge: sync"` finishes the merge.
- **The vault's history syncs; machine-local files don't.** That means the rendered framework files, the session ledger, backups and `.memex/remote.json` stay on each machine.
- **Mind your employer's rules** before pushing a work vault to a personal account.
- `memex remote` shows the status; `memex remote remove` makes the vault local-only again.

### Move the vault, or uninstall Memex

- **Move**: `memex move ~/Documents/MemexVault`.
  - It moves the folder and checks that the history arrived intact.
  - It re-points the config, the rendered files, and every agent's permissions and trust.
  - Afterwards, open the new folder in Obsidian.
- **Uninstall**: in the framework folder, tell an agent "uninstall Memex" (`/memex-uninstall`). It commits, pushes, backs up and checks, then gives you one command to run:
  - `memex uninstall` removes every agent block, hook, permission and skill Memex added, plus the CLI and its config, and leaves the vault as plain Markdown + git;
  - `memex uninstall --delete-vault --confirm "<vault name>"` does the same, then deletes the vault after writing a verified backup bundle.

  Both finish with a scan for anything left behind. Your backups, the remote repository and Obsidian's vault list aren't touched. `bash setup.sh --uninstall` works too.
- **Agents can't move or delete the vault, or attach a remote.** The guard hands them the command to give you instead.

## Troubleshooting

- **`memex: command not found`**: add `~/.local/bin` to PATH (`export PATH="$HOME/.local/bin:$PATH"`), or use `python3 <framework>/tools/memex.py`.
- **Commands like `/ingest` are missing**: open the agent *in the vault folder*, not the framework. In Codex, trust the folder; in Hermes, run `hermes skills trust <vault>`.
- **`memex commit` refuses**: it won't commit with a git remote you didn't attach with `memex remote set`, or when the vault isn't its own repo. Run `memex doctor`, then `memex doctor --fix`.
- **`push failed` after a commit**: the commit is safe locally and goes out with the next one. Pushes never prompt, so an SSH key with a passphrase must be loaded in `ssh-agent`, and an https remote needs a credential helper. `memex remote` shows the last error.
- **`Sync: CONFLICT …` at session start**: two machines changed the same lines. Run `memex pull --merge`, keep both sides' facts in each listed file, then `memex commit "merge: sync"`. An agent in the vault does this when you ask.
- **Headless `claude -p` runs ignore the vault's permissions**: Claude Code applies a project's allow list only after the folder has been trusted. Open `claude` in the vault once and accept the trust dialog.
- **"Memex guard: … rendered from the Memex framework"**: that file comes from the framework. Change it there, or put a vault-only rule in `.memex/local.md`.

More in the [Memex Manual](docs/Memex%20Manual.md) (also rendered into every vault).

## Docs and contributing

- [docs/Architecture.md](docs/Architecture.md): how the pieces fit, the invariants to keep, and how to make common changes. Start here if you, or your coding agent, are changing the framework.
- [docs/Design Rationale.md](docs/Design%20Rationale.md): why each rule exists, and the trade-offs (cost, scale, autonomy vs oversight).
- [docs/Changelog.md](docs/Changelog.md) · [Contributing](.github/CONTRIBUTING.md) · [Security policy](.github/SECURITY.md)

```bash
python3 tools/test_memex.py   # temporary framework copy and vault, fake HOME and git config; never touches yours
```

## Credits

- Andrej Karpathy, [*LLM Wiki*](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f): the pattern this framework implements.
- Vannevar Bush, *As We May Think* (1945): the original Memex, a personal store of documents joined by associative trails. The LLM finally takes care of the maintenance.

## License

[MIT](LICENSE) © 2026 Gaurav
