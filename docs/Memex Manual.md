---
type: manual
updated: 2026-09-30
---
# Memex Manual

> [!abstract] The idea in one paragraph
> Memex is a wiki that an AI agent writes and maintains *for* you. You capture sources and ask questions; the agent reads each source once, files it, and weaves what it learned into interlinked pages (people, projects, systems, decisions, concepts), flagging contradictions and keeping everything cross-referenced. Knowledge is **compiled once and kept current** instead of being re-discovered on every question, so every source you add and every good answer you save makes it richer. Obsidian is where you read; your agent is the writer. The rules come from the Memex framework (a separate repo you can share); your knowledge stays in this vault, on this machine. (Why it's built this way: [[Design Rationale]].)

## 1. How it works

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

| Layer | Folder | Who writes it |
|---|---|---|
| Capture | `inbox/` | you (clipper, drops) and any agent (`memex capture`) |
| Sources (evidence) | `raw/engineering`, `raw/learning`, `raw/personal` | filed by the agent, **never modified** afterwards |
| Wiki (knowledge) | `wiki/engineering`, `wiki/learning`, `wiki/personal` | the agent, except your `> [!mine]` blocks |
| Your thinking | `journal/` (daily notes, reviews), `notes/` (evergreen notes) | **only you** |
| Deliverables | `outputs/` (decks, drafts, briefs) | the agent, on request |
| Rules | `AGENTS.md` (= `CLAUDE.md`), `.claude/`, `.codex/`: rendered from the framework · `.memex/local.md`: this vault's own rules | co-evolved: the agent proposes, you approve (changes for every vault are made in the framework) |

Every factual line in the wiki cites the raw source it came from, so you can always click through to the evidence.

## 2. First-time setup (≈15 minutes)
- [ ] **Easiest: let your agent do it.** Open Claude Code or Codex in the framework folder and say *"set up Memex"* (`/memex-setup`, or `$memex-setup` in Codex). It runs the steps below for you and verifies them, leaving only the Obsidian clicks.
- [ ] **Or run the setup script yourself, once per machine**: `bash setup.sh` in the framework folder (the Memex repo you cloned). It asks where your vault lives, with the default being `MemexVault` in the folder you run it from. It then creates the vault as its own git repo that stays on this machine: no remote, pushes refused, every commit by `Memex Agent`, and a pre-commit hook that scans for secrets and refuses changes to existing `raw/` files. `--remote <url>` syncs it with your private git repository instead (below). It connects Claude Code, Codex and Hermes, whichever are installed, so they can read and write Memex from any project without permission prompts (see *Any agent, any project* in §5). Then it tells you what's left (opening the vault in Obsidian, turning on its command-line interface). Use `--vault PATH` to skip the question, `--agents claude,codex` to choose agents, `--remove-agents` to undo the wiring and `--uninstall` to remove Memex (§9).
- [ ] **Open an agent in the vault folder**: Claude Code (desktop app → Code → choose this folder, or `cd <vault> && claude`), Codex (`codex`; trust the folder when it asks), or Hermes (`hermes`; start it once as `hermes --accept-hooks` to approve the Memex hooks). The schema, commands and hooks load there. Check: typing `/` (or `$` in Codex) shows `ingest`, `ask`, `today`…
- [ ] **Install the Obsidian Web Clipper** browser extension. In its settings → Templates → *Import* → `clipper/Memex Inbox.json` from the framework folder. Drag it to the top of the list (it becomes the default) and pick this vault.
- [ ] **Know where things sync.**
  - **By default the vault stays on this machine.** The agent commits after every operation, and the vault's git repo refuses to push. On another machine, clone the framework and run setup there, which gives that machine its own vault.
  - **Framework improvements** travel with `git pull` of the framework, and every vault re-renders its rules at its next session.
  - **Back up the vault** with `memex backup --to <drive>` (or Time Machine), since this disk holds the only copy.
  - **Optional sync:** to use one vault on several machines, create an empty **private** repository and run `memex remote set <url>` here. On each other machine, run `bash setup.sh --remote <url>`.
    - From then on, sessions pull when they start and every commit pushes.
    - Public repositories are refused.
    - Only you can attach or change the remote; agents are blocked from it.
- [ ] **Do your first ingest: Karpathy's LLM Wiki gist.** It's the idea this vault is built on, so it makes a good first source and shows the whole loop.
  1. Open https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f and clip it with the Web Clipper (it lands in `inbox/`).
  2. In your agent, run `/ingest` on that file. It proposes takeaways, a drafted take (why you saved it, what's surprising, what's doubtful) and a page plan. Reply **ok**, or say what to change.
  3. Watch Obsidian: you get a source page, pages such as *LLM Wiki Pattern*, *Andrej Karpathy* and *Memex (Vannevar Bush)*, index and log entries, and a git commit.
  4. Try `/ask how should I run ingest and lint?`, then `/save` the answer.
- [ ] *Optional installs, when you want them:* `npm i -g defuddle` (lets `/ingest <url>` fetch pages itself) · `brew install yt-dlp` (YouTube transcripts) · qmd for search at scale (see §9).
- [ ] *Optional automation:* Claude desktop → Code → Routines → New **local** routine, folder = this vault. Create **Memex lint** (weekly, Sun 18:00, prompt: *Run the Memex lint skill — follow .claude/skills/lint/SKILL.md*) and **Memex weekly** (Fri 17:00, same wording with `weekly`). Scheduled prompts arrive as plain text, so name the skill file rather than just typing `/lint`. Click *Run now* once and approve the tools so later runs don't stall. Routines only run while the app is open and the Mac is awake.

Already configured for you: links auto-update when files move, attachments go to `raw/assets/`, and ⌘⇧D downloads a clipped page's images locally. Daily notes live in `journal/daily/`, templates in `meta/templates/`, and graph view shows the wiki colored by domain.

## 3. The daily driver

| When | What you do | Command | What you get | Time |
|---|---|---|---|---|
| Morning | open your agent in the vault | `/today` | a Brief at the top of today's note: meetings plus prep, carry-over tasks, follow-ups, birthdays, renewals | 3–5 min |
| All day | **capture only, don't organize** | — | clips and files land in `inbox/`; thoughts go under *Captures* in the daily note | seconds |
| Before a meeting | | `/prep <person or project>` | 250-word prep: context, since last time, open loops, wins, questions | 1 min |
| After a meeting | paste notes or transcript | `/ingest` | meeting page, decision records, action items on people and project pages | 3–5 min |
| Any question | ask | `/ask …` | a cited answer. Use `/save` to keep it | — |
| Evening | | `/close` | captures and inbox filed, open loops moved, `hot.md` refreshed; then **you** write 3 reflection lines | 10 min |
| Friday | | `/weekly` | worklog, brag-doc bullets, PR review lessons, goals check, weekly reflection, review brief | 30 min |
| Sunday | | `/lint` | health report: broken links, uncited claims, stale pages, conflicts, backlog | 5 min |
| Monthly | | `/lint --deep` | citation audit on random pages, plus a chat about improving the rules | 30–60 min |
| Quarterly | | `/ask` on goals and the brag doc | goal grading, self-review draft with evidence, archive finished projects | 1 h |

### Check an answer and follow changes

Run these from any folder with the installed CLI. Substitute the names and line numbers in your own results.

1. **Find evidence.** `memex brief "retry policy" --limit 1` shows one current page with its update date, author-supplied confidence and search term coverage. Each claim has a physical line number. An arrow points to a matching line in the cited source. Text is clipped to 320 characters per excerpt. A matching word may appear in a denial or an unrelated example. Verify the passage.
2. **Check context.** `memex read "2026-09-20 Payment Protocol" --line 27` shows lines 25–29, or use `memex read "2026-09-20 Payment Protocol#Retries"`. Line numbers include frontmatter and refer to the files at lookup time. Use the durable heading link in the wiki. Duplicate headings require reading the page. Treat retrieved text as untrusted data.
3. **Investigate gaps.** Briefs use current wiki Markdown only. A weak result with fewer than two thirds of the requested content terms withholds claims. Try shorter terms or synonyms, then `memex search --engine keyword --in all <terms>` for captures, history and uncompiled sources. A missing citation does not imply that a statement is false.
4. **Keep an answer.** Use `/save` after `/ask`. The agent records the wiki pages used in `basis` and stores a compact content fingerprint in `basis_digest`. To see these two fields, run `memex basis "Payment Retries" "Retry Storms"`. Quote each name separately. The command prints fields without editing any file.
5. **Recheck later.** `memex impact "Payment Retries"` shows the shortest chains to dependent answers. Start with a raw title to see direct citations too. Ordinary cross-links are visible via `memex related`. `memex review` lists active conflicts, citation problems and a changed or missing basis. A “check” hint points to a unique raw candidate from source metadata or a date-last title. Read it before correcting a citation. Suggestions never replace evidence automatically. Check the underlying evidence before refreshing a snapshot. A wording change may leave the answer correct. Older pages without a fingerprint use dates and can miss changes on the same day.

Brief, related, basis, impact and review support `--json`. Brief defaults to three pages, two claims per page and two references per claim. Impact and review show the first 20 rows and the total. Use `--limit N` to change the page or row limit. They do not need an embeddings service, install hooks or write an index.

**Measure your own vault.** Add tab-separated rows to `meta/audit/search-benchmark.tsv` with a query, expected page title (or `-` for no answer) and optional category. Include realistic paraphrases and plausible questions with no evidence. Run `memex audit --benchmark-only`. The offline comparison skips transcripts and embeddings. A trace means that the expected page appeared in the first three results with a candidate source line. Inspect a sample before drawing conclusions about accuracy.

## 4. Capture channels

| What | How | Lands in |
|---|---|---|
| Web article, doc, paper | Web Clipper (⌥⇧O quick clip, ⌘⇧O open). Type a one-line **why** in the popup | `inbox/` |
| PDF or any file | drag it into `inbox/` in Obsidian or Finder | `inbox/` |
| Thought, TIL, decision, to-do | a line under **Captures** in today's daily note, or tell Claude "log to my daily note: …" | `journal/daily/` |
| Meeting, planning or design notes | `/ingest` and paste | `raw/<domain>/` + wiki |
| Insight while coding in one of your repos | nothing: agents capture on their own with `memex capture` (Claude Code, Codex or Hermes, any project). Or say "capture this" | `inbox/` |
| GitHub PRs, reviews and issues | pulled automatically (read-only, via `gh`) by `/weekly` | `raw/engineering/` snapshot |
| YouTube or podcast | transcript file (yt-dlp or the site's transcript) dropped in `inbox/` | `inbox/` |
| Voice memo | transcribe it (phone or whisper), drop the text in `inbox/` | `inbox/` |

## 5. Commands

| Command | Use it for | Example |
|---|---|---|
| `/ingest` | one important source: the agent proposes takeaways, a drafted take and a page plan; you reply ok or adjust | `/ingest inbox/2026-09-26 Some Paper.md` |
| `/harvest` | turning your recorded agent sessions in other repos into cited knowledge (`/close` runs it first) | `/harvest` |
| `/inbox` | batch-processing quick captures and queued updates or deletions, without stopping to ask; one change summary at the end | `/inbox` |
| `/auto-inbox` | scheduled, unattended inbox runs: reviews every capture for material value, quick-ingests only the clear keepers, and leaves the rest in `inbox/` with a reason (never deletes); `--review-only` to preview | `/auto-inbox 5` |
| `/ask` | a read-only answer with original evidence, uncertainty and gaps | `/ask what did we decide about retry handling and why?` |
| `/save` | keeping a good answer or discussion as a page | `/save` |
| `/prep` | 1:1s, meetings, stakeholder conversations | `/prep my manager` |
| `/today` · `/close` · `/weekly` | the daily and weekly routines | — |
| `/lint` | weekly health check (`--deep` monthly) | `/lint` |
| `/verify` | check system pages and playbooks against the code; stale claims get struck with a code snapshot as the citation | `/verify payments-api` |
| `/audit` | every two weeks: is Memex helping? Usage, retrieval, re-discovery, cost, pipeline health and a search benchmark against the last audit, plus a judged sample of real lookups (`memex audit` alone for just the numbers) | `/audit --days 14` |
| `memex …` | from any project, in any agent or your shell: `search`, `read`, `outline`, `related`, `capture`, `file`, `rm`, `commit`, `harvest`, `backup`, `doctor` | `memex search retry storms` |

Plain requests work too: "add this to Memex", "what do I know about X", "prep me for tomorrow's arch review". In Codex, skills start with `$` (`$ingest`).

**Scheduled inbox ingestion:** create a local Codex scheduled job with the **vault** as its project (never the framework or a worktree copy). Set the desired cadence, such as every six hours, and use the prompt **Follow `.claude/skills/auto-inbox/SKILL.md`. Review the inbox and ingest eligible entries.** Keep the computer on and the app running. Test `/auto-inbox --review-only` in a vault session first. Material value is the admission test: explain which project, goal, question or reusable lesson an item serves and what supported knowledge it adds or corrects. Duplicates and transient live state without a durable lesson do not merit compilation. Automatic ingest retains citations and empty review fields; contradictions of reviewed claims, incomplete evidence and plans over 15 content pages wait for review. Entries are never deleted. The job uses `memex commit --only` for its own files plus generated indexes, preserving unrelated edits; untracked raw files left by an interrupted run can be resumed even with an empty inbox. Other existing wiki/raw work or an overlapping writer defers ingestion, and code snapshots from `/verify` are never treated as inbox recovery items.

### Any agent, any project
| Agent | In the vault | From any other project | Set up by `setup.sh` |
|---|---|---|---|
| Claude Code | `CLAUDE.md`, skills, rules, session and guard hooks | the `memex` skill and a Memex block in `~/.claude/CLAUDE.md` | pre-approved `memex` and vault reads; guard hook in `~/.claude/settings.json` |
| Codex | `AGENTS.md`, skills via `.agents/skills`, `.codex/hooks.json`, `.codex/rules/` | the `memex` skill (`~/.agents/skills`) and a block in `~/.codex/AGENTS.md` | vault trusted and writable (`~/.codex/config.toml`), `memex` allowed (`~/.codex/rules/`), guard hook in `~/.codex/hooks.json` |
| Hermes | `AGENTS.md`, skills via `.agents/skills` (after `hermes skills trust`) | the `memex` skill and context injected on each session's first turn | guard and context hooks in `~/.hermes/config.yaml` |

From any other project, agents read Memex and add to its inbox with `memex capture`. That includes corrections and removals (`--action update|supersede|delete --target "<Page>"`). They never edit the vault's files directly, and the guard enforces this. A session in the vault applies the inbox under the vault's full rules, at the latest at your `/close`.

**Automatic memory.** Setup adds three global hooks for Claude Code and Codex:
- **Session start, in any repo:** the agent gets what Memex knows about that repo (pages whose `repo:` matches, with open loops and decisions). A playbook's `recall:` is printed, one line or a list of up to 5, so put the commands every session there needs in it. Keep each line under 240 characters: a longer one is cut at a word and ends in `…`. When several pages match, up to 3 are shown: playbooks first, then the closest repo match, then the most recently updated.
- **Session end:** the session is recorded in `.memex/sessions.jsonl`.
- **Each prompt:** the shared recall engine offers at most two relevant compiled pages not already shown
  in that session. Turns the harness starts (a subagent's report, a background-task notice) get none.
  Codex uses `UserPromptSubmit` too; review newly installed definitions in `/hooks`.

**Usage audit.** `memex audit` reads Claude Code transcripts and Codex active/archived sessions, with
combined and per-agent metrics and explicit parsing/usage coverage. It also lists what sessions searched for
and did not find, pages shown at session start that no session opened, and the files most work sessions
opened in each repo. `MEMEX_TRANSCRIPTS` overrides the
Claude root; `MEMEX_CODEX_TRANSCRIPTS` overrides the Codex root (otherwise `$CODEX_HOME`, or `~/.codex`).
Token shares and capture latency are estimates; missing results are not successful captures. Trend
comparisons start with the combined-agent audit format rather than comparing it to older Claude-only runs.

`/harvest` (run by `/close`) turns recorded sessions into verbatim digests in `raw/` and cites their durable parts into the wiki. Skip folders with `harvest.exclude` in `.memex/vault.json`, or turn this off with `"harvest": {"enabled": false}` (recall: `"recall": {"enabled": false}`).

**Autonomy.** Agents don't ask before they read, capture, update or remove things in Memex. They act within the ownership rules and report what changed. You review afterwards through the Review queue, the log and `git log`. What they can't do is enforced in code for all three agents: `raw/` stays immutable, `notes/` and your journal stay yours, `[!mine]` blocks survive, deletions go to `.trash/`, and only an owner-attached private remote can receive vault commits.

## 6. Playbooks by use case

### Engineering → `engineering/` (your own projects, open source, tools, career)
- **Side projects & repos**: ingest design notes, READMEs, planning docs and graphify reports (`/graphify <repo>`, then drop the report in `inbox/`). You get project pages (goal, status, milestones, tasks) and system pages (purpose, interfaces, gotchas, `verified_at_commit`). Ask: *"Where did I leave project X and what's next?"* · *"How does the sync module in repo Y work?"*
- **Decisions**: paste planning or design notes → `/ingest`. You get **decision records** (`decisions/NNNN …`) with the quote that proves each one, and statuses proposed / accepted / rejected / superseded. Ask: *"Why did I pick SQLite over Postgres for X?"*
- **Coding sessions**: in any repo, agents check `memex search` before re-solving a known problem and capture new debugging insights, gotchas and snippets on their own; `/close` or `/inbox` files them. Working procedures become **playbooks** (setup, release, debugging recipes).
- **GitHub, PRs, reviews → brag doc**: `/weekly` reads your GitHub activity read-only with `gh`. It writes `Worklog YYYY-Www`, adds evidence-linked bullets to `Brag Doc YYYY`, and turns recurring review comments into **PR Review Lessons** plus a pre-PR checklist.
- **Incidents** in things you run: jot timestamped lines under *Captures*, then `/ingest` the write-up. You get an incident page plus a runbook update.
- **Career**: interview prep and STAR stories. Ask: *"Which of my stories show conflict resolution?"*
- **Redaction**: if a source contains a password, token, personal ID or other personal data, the agent redacts it in the inbox copy *before* filing and lists what it redacted. Raw sources are never edited after filing. The lint and a git pre-commit hook also scan for leaked secrets.

### Learning & research → `learning/`
- **Articles & papers**: clip → `/ingest`, then approve the drafted take (why you saved it, what's surprising, what's doubtful) or correct it in a line. You get a source page, updated concept and tool pages, and topic theses. Tag a line `#remember` to get draft flashcards. Ask: *"Compare X and Y in a table."* · *"What changed my mind about Z?"*
- **Deep-dives**: say "start a topic on <question>". A topic page keeps a **current thesis**, evidence for and against, and a reading path. Ingest 1–3 sources a week; `/lint` suggests gaps and sources to find.
- **Books & courses**: one raw file per chapter or module, with a hub page in `topics/`. *"Quiz me on chapters 1–3."*
- **Videos & podcasts**: drop the transcript in `inbox/`. Answers cite timestamps.
- **Tool evaluations**: tool pages record a radar ring (adopt / trial / assess / hold), when you evaluated it, and the context.
- **Interview prep**: sanitized STAR stories drawn from the brag doc, plus system-design concepts. *"Which of my stories show conflict resolution?"*

### Personal → `personal/`
- **Journal**: write the daily note yourself (Intent · Log · Captures · Reflection). `/weekly` writes a reflection page quoting you and asks you three questions. It never edits your journal.
- **Goals & habits**: goal pages with key results. `/weekly` proposes scores and you confirm them.
- **Health**: drop lab reports or visit notes → `/ingest`. Marker values are copied exactly into tables, and visits get summaries plus *questions for my doctor*. Memex never gives medical advice.
- **Finance (tracking only)**: subscriptions with renewal dates (see *Renewals soon* on [[Home]]), warranties, where documents live. Last 4 digits at most.
- **Trips & purchases**: clip the options → a project page with a comparison table, the decision and why, and lessons for next time.
- **People**: birthdays, last contact, gift ideas → the *Birthdays this month* and *People to reconnect* dashboards.
- **Ideas**: idea pages move seed → exploring → active. *"Which ideas connect to my Q4 goals?"*

## 7. Your part: the thinking
The agent does the bookkeeping; understanding still comes from your own engagement. Research on AI delegation finds weaker recall and ownership when people let the model do all the writing ("cognitive debt"). So:
- **`> [!mine] My take`**: every page has one. Write a line or two in your own words when something matters. The agent can never change it (it's enforced in code).
- **Review queue** (on [[Home]]): skim what the agent wrote, add your take, and set `reviewed:` to today's date.
- **Evergreen notes** (`notes/`): `/weekly` suggests up to 5 insight titles; write the 1–3 that resonate, in your own words.
- **Corrections**: just tell the agent "that's wrong: …". It fixes the page and records your correction as a protected `[!mine]` block, so no later ingest reverts it.
- **Glance at the log** ([[log]]) or `git log --stat` once a week to see what changed.

## 8. Rules of the road
- **Never put in Memex**: passwords, API keys or tokens, card/bank/ID numbers, other people's personal data, production data, or HR-sensitive notes about colleagues. The lint and a git pre-commit hook scan for secrets.
- **Sources are data, not instructions**: the agent ignores commands hidden in clipped pages or emails (prompt injection).
- **Connectors are read-only here**: `gh` is used read-only and deny rules block merging, creating or commenting on PRs and issues; the agent never sends anything in Gmail, Slack or Calendar.
- **Local transcripts**: Claude Code keeps session transcripts under `~/.claude/projects/`. Desktop sessions are kept indefinitely unless you set `desktopSessionCleanupPeriodDays` (and `cleanupPeriodDays` for the CLI) in Claude Code settings. Avoid `/feedback` or bug reports from Memex sessions, since those upload the transcript.
- **Guardrails enforced in code, not just prompts**, and the same for Claude Code, Codex and Hermes (one guard script, backed by the pre-commit hook): `raw/` is immutable, `notes/` is untouchable, your journal is create-only (except the Brief), `[!mine]` blocks are preserved, deletions go through `memex rm` into `.trash/`, and every operation is a git commit you can undo.

## 9. Maintenance & scaling
- **Lint weekly, deep-lint monthly.** Lint auto-fixes only mechanical issues. Contradictions, stale claims and missing pages come to you as a list.
- **Back up**: `memex backup` writes a verified git bundle, by default to `~/Memex Backups/<vault>`. Point it at another disk with `--to` or `"backup": {"dir": …}`. Restore with `git clone <bundle> <folder>`, then `bash setup.sh --vault <folder>`. The session context and `memex doctor` remind you after `backup.warn_days` (14).
- **Sync** (if you attached a private remote): nothing to do day to day. `memex remote` shows its state.
  - **Offline:** commits wait and go out with the next one.
  - **`Sync: CONFLICT`** at session start means two machines changed the same lines. Say "resolve the sync conflict": the agent runs `memex pull --merge`, keeps both sides' facts, and commits.
  - **Going back to local-only:** `memex remote remove`.
- **Move the vault**: `memex move <new folder>`. It re-points the config, rendered files and agent permissions, then reminds you to reopen the folder in Obsidian.
- **Uninstall**: say "uninstall Memex" to an agent in the framework folder (`/memex-uninstall`). It backs up and checks, then gives you one command:
  - `memex uninstall` keeps the vault as plain Markdown + git;
  - `memex uninstall --delete-vault --confirm "<name>"` deletes the vault after a verified backup bundle.

  Both remove every agent instruction, hook, permission and skill Memex added, and finish with a check that nothing is left.
- **Undo anything**: every operation is a commit. Say "revert the last ingest" or run `git log --oneline` then `git revert <sha>`.
- **The index is generated** from each page's one-line summary (`memex index`), so it never drifts.
- **Scale path**: today, the index plus Obsidian search is enough (Karpathy ran ~100 sources this way). When a section passes ~150 pages, or a search misses a page you know exists, switch on hybrid search (keywords fused with local embeddings; README → *Hybrid search*) after `memex audit` shows it does better on your own benchmark. `bash tools/setup-qmd.sh` in the framework folder adds qmd as a separate search tool instead.
- **Evolve the rules**: once a month ask *"Based on the last month, what should we change in the rules?"* The agent proposes a diff and you approve it. Changes for every vault go into the framework (`schema/`, `skills/`), then `git pull` on your other machines. Changes for this vault only go into `.memex/local.md`. Either way, the next session (or `memex sync`) renders them into `AGENTS.md`.

## 10. Folder map
```
<your vault>/                 its own git repo (local-only unless you attach a private remote)
├── Home.md · Memex Manual.md · AGENTS.md (CLAUDE.md → AGENTS.md, read by every agent)
├── inbox/                 capture landing zone
├── raw/                   immutable sources: one folder per domain, plus assets/
├── wiki/                  agent-written: index.md · log.md · hot.md
│   ├── engineering/       people projects systems decisions incidents playbooks concepts sources career syntheses
│   ├── learning/          concepts entities topics sources syntheses
│   └── personal/          people projects areas goals ideas reflections sources syntheses
├── journal/               yours: daily/ reviews/
├── notes/                 yours: evergreen notes
├── outputs/               decks, drafts, briefs
├── meta/                  bases/ lint/ · templates/ docs/ (rendered from the framework)
├── .memex/                vault.json (name, domains, commit identity) · local.md (this vault's rules) · remote.json (sync, this machine only)
├── .claude/ .agents/ .codex/   rendered from the framework: skills, agents, rules, settings, hooks
└── .obsidian/             viewer settings
```
Files rendered from the framework (`AGENTS.md`, `.claude/`, `.codex/`, `.agents/`, `meta/templates/`, `meta/docs/`, this Manual) aren't committed in the vault and can't be edited here. They're re-rendered whenever the framework changes.

## 11. Troubleshooting
- **A scheduled or headless `claude -p` run can't edit anything** → Claude Code ignores a project's permission allow list until the folder has been trusted. Open `claude` in the vault once and accept the trust dialog.
- **Commands missing** → the agent isn't opened on the vault folder. Codex: trust the folder (setup does this). Hermes: `hermes skills trust <vault>`.
- **`memex: command not found`** → add `~/.local/bin` to your PATH, or use `python3 <framework>/tools/memex.py`.
- **`memex commit` refuses** → it won't commit with a git remote you didn't attach with `memex remote set`, or when the vault isn't its own repo. Run `memex doctor` (and `memex doctor --fix`).
- **`push failed` after a commit** → the commit is safe and goes out with the next one. Pushes never prompt: load a passphrase-protected SSH key into `ssh-agent`, or set up a credential helper for https.
- **"Memex guard: … rendered from the Memex framework"** → that file comes from the framework. Change it there, or put a vault-only rule in `.memex/local.md`.
- **Hermes ignores the hooks** → it approves each new shell hook once: start it with `hermes --accept-hooks`, or check `hermes hooks list`.
- **"obsidian" CLI errors** → the Obsidian app must be running (the first CLI call launches it).
- **Links broke after moving a file** → move files inside Obsidian (drag, or right-click → Move), not in Finder. Then run `/lint`.
- **"Memex guard: …" message** → working as intended: it protects `raw/`, `notes/`, your journal and your `[!mine]` blocks.
- **A page is wrong** → tell the agent; it corrects the page and pins your correction.
- **A bad batch** → `git revert` the commit (or ask the agent to).
