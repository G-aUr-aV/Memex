---
name: save
description: File the latest answer or the current conversation's conclusions into Memex as a wiki page (synthesis by default; concept or playbook when that fits better), link it from the pages it draws on, regenerate the index, log and commit. Use when the owner says save this, file this, keep this, add this to Memex after an answer or discussion.
argument-hint: "[title] [domain]"
---
# /save — make explorations compound

Target: $ARGUMENTS

1. **Classify** the content:
   - `synthesis`: an answer, comparison, analysis or decision rationale drawn from existing pages. This is the default.
   - `concept`: a genuinely new, reusable idea. It still needs raw citations; if there aren't any, it's a synthesis.
   - `playbook`: a procedure that **actually worked** in this conversation.
   Never classify it as a source.
2. **Domain**: one of this vault's domains (AGENTS.md → Domains). With the default set: engineering for your own projects, repos, tools and career; learning for transferable knowledge; personal otherwise.
3. **Find the canonical page.** Search the title, aliases and question first. Update an existing answer with targeted edits when it covers the same question. Verify factual statements against the original raw or journal sections. Keep gaps explicit.
   **Write** `wiki/<domain>/syntheses/<Title>.md` (or `concepts/` or `playbooks/`) from the matching template:
   - frontmatter: `question`, `basis` (the wiki pages used), `sources` (raw files cited), `filed` date, `reviewed:` empty on creation. Preserve existing owner review dates and takes
   - `> [!summary]` with the answer
   - the body with citations as in the original answer, keeping the reasoning path for long threads rather than just the last reply
   - `## Gaps & confidence`
   - `Origin: filed from conversation on YYYY-MM-DD`
   Link only pages that exist.
4. **Back-link**: add one line under `## Connections` on the 1-3 most relevant basis pages pointing to the new page. If this question took many searches, update or create a hub or topic page that collects the members.
5. **Record the basis** after editing the linked pages. Run `memex basis "First Page" "Second Page"` with one argument per wiki page used. Put its two lines in the answer frontmatter. Never include the answer itself. Omit the digest when there are no wiki inputs. On updates, replace the snapshot only after checking the answer against the changed evidence. Run `memex review` and inspect warnings for the answer.
6. **Finish**: append `## [YYYY-MM-DD] save | <Title>` with bullets, then `memex commit "save: <Title>"`. Reply with the page link in one line.
