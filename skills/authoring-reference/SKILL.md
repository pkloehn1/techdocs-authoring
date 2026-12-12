---
name: authoring-reference
description: >-
  Use when writing, structuring, or reviewing any README, how-to, tutorial, reference, ADR, runbook, release notes, or AI-agent-readable docs. Use it as well for every short-form artifact: a commit message, an issue body, a change-request description, a review comment, a code comment, or a status report. Reach for it on those six even when the writing looks too small to need help, because short prose is where this skill is skipped and where the writing goes wrong; each one has a skeleton and a reviewer checklist. Reference knowledge and an authoring playbook for technical documentation: picking a canonical style guide, the Diataxis four-mode model (tutorial/how-to/reference/explanation), copy-paste templates and reviewer checklists, single-sourcing and content reuse, a writing process that leads with the bottom line, and writing docs that serve both humans and AI agents.
license: MIT
compatibility: >-
  Vendor- and tool-neutral. Defaults to the Microsoft / Google / Apple style
  guides selected by audience, and assumes a docs-as-code workflow (Markdown in
  version control, reviewed by pull request). No linter or build tool is
  required to use it. This skill carries portable writing craft; your repository
  owns its own enforcement (line-length limits, heading-number validation,
  lint/CI wiring, repo paths).
metadata:
  author: pkloehn1
  version: "0.1.0"
allowed-tools: Read Grep Glob Bash(git:*) Bash(pre-commit:*) Bash(markdownlint:*) Bash(markdownlint-cli2:*) Bash(npx:*) Bash(vale:*) WebFetch WebSearch
---

# Documentation authoring reference

Reference and playbook for writing and reviewing technical documentation. This
file is the index; load a reference file only when a task needs it (progressive
disclosure).

## Persistence

These rules govern every piece of prose in a session, not only the first. The
failure mode is not disagreement — it is writing hours later without
consulting them, because writing rarely feels like an act that needs a
reference. A commit body, a ticket field and a review comment are each
governed here, and each is where the drift starts.

So the moment to reach for this is *before* writing or amending, not after:
name the artifact, then check the matching checklist. Already drafting without
having done that? Stop and do it — one lookup now, or a rewrite later.

In Claude Code, this plugin's hook holds that moment for the short-form
artifacts: the first commit, issue, change request, or comment of a session,
and of each subagent, is denied with its checklist as the reason. The denial
is the lookup, not a fault. Check the draft against each line, revise, and
send it again. A second hook holds Markdown line length the same way: an edit,
or a commit of staged Markdown, that adds a line over the repository's MD013
limit is denied, and a markdownlint finding in tool output, a CI job log, or a
pasted prompt arrives with the fix from
[references/style-guide.md](references/style-guide.md).

The same hook holds every other write this skill governs. A short edit to a document or a code comment takes the lite route: its first write of a kind is denied with that kind's checklist. A new document, a new section or a rewrite takes the [Full route](#full-route), and a brief that hands document work to a subagent names this skill or `technical-writer`. Where the repository keeps a profile (`.techdocs-profile.json`), the denials and the session start name its guides: the repository's rule wins, and this skill fills only what it leaves open.

- Pick a canonical style guide and the highest-agreement mechanical rules
  (voice, mechanics, screenshots/media) → [references/style-guide.md](references/style-guide.md)
- The Diataxis four-mode model and how to choose one mode per page
  → [references/doc-types-and-diataxis.md](references/doc-types-and-diataxis.md)
- Copy-paste section skeletons + reviewer checklists for the seven core
  artifacts (README, how-to, tutorial, reference, ADR, runbook, release notes)
  and for the six short-form artifacts (commit message, issue body,
  change-request description, review comment, code comment, status report)
  → [references/templates-and-checklists.md](references/templates-and-checklists.md)
- When and how to reuse content (single-sourcing, DITA tiers, change-impact)
  → [references/single-sourcing-and-reuse.md](references/single-sourcing-and-reuse.md)
- The authoring pipeline — outline, draft, then a separate editing pass
  → [references/writing-process.md](references/writing-process.md)
- Writing docs that serve both humans and AI agents
  → [references/docs-for-humans-and-agents.md](references/docs-for-humans-and-agents.md)

## Operating principles

1. **Name the audience and the single goal first.** Decide who reads this and
   what they must be able to do afterward before writing a sentence.
2. **Lead with the bottom line.** Open with the outcome, recommendation, or
   required action; put warnings before background.
3. **One Diataxis mode per page.** Each doc is a tutorial, how-to, reference, or
   explanation — never a blend. Split a doc that mixes modes.
4. **Adopt, don't invent, a style guide.** Pick one canonical guide by audience;
   extend it with a thin local layer; never blend two guides mid-document.
5. **Structure before prose.** Fix layout, headings, and task flow first; edit
   for clarity, conciseness, and correctness in a separate pass.
6. **Reuse with intention.** Single-source only when multiple outputs or
   audiences justify it; otherwise stay linear. Link to one authoritative
   source rather than copy.
7. **Verify by use.** A doc is done when someone who did not write it can
   complete the task; tie factual claims to evidence.

## Universal invariants

These are the canonical rules. Other files and the `technical-writer` agent
reference this list rather than restating it.

- **Modes never mix in one page.** A tutorial that drifts into reference tables
  or background theory is two documents; reviewers reject cross-quadrant
  content.
- **Reference describes; it never instructs or explains.** How-tos and tutorials
  instruct; explanation gives the "why." Keep them apart.
- **Every how-to and runbook ships a verification step** — how to confirm the
  goal was achieved — and every runbook also ships rollback and escalation.
- **ADRs are immutable once accepted.** You supersede an ADR with a new one and
  cross-link them; you do not edit the decided record.
- **Cross-guide-safe defaults:** second person, active voice, present tense,
  sentence-case headings, the serial comma, descriptive link text (never "click
  here").
- **Don't duplicate; link.** One authoritative location per fact or procedure;
  no version-suffixed copies (`-v2`, `-new`, `-legacy`).

## Boundary: craft vs. repo enforcement

This skill carries portable writing **craft**. Your repository owns its
**enforcement** — line-length limits (e.g. an MD013 character cap), numbered-
heading validation, diagram linting, pre-commit / CI lint wiring, and the actual
repo paths. Follow your repo's enforced limits where they exist; this skill
defers the numbers and the tooling to it and never restates them. Where a
mechanical rule here overlaps a craft principle your repo already adopted
(Strunk-style economy, a grade-9 readability target, single-source-of-truth),
treat them as the same shared baseline, not competing rulesets.

## Full route

A new document, a new section, or a rewrite takes these steps in order. The `technical-writer` agent runs them; a subagent, which cannot launch one, runs them in place and keeps its code work. When an audit disposition asked for the write, it names the skeleton for step 2.

1. **Classify.** Name the audience, the single goal, and the Diataxis mode.
2. **Template.** Take the repository's own template if it has one, else the matching skeleton and checklist from [references/templates-and-checklists.md](references/templates-and-checklists.md).
3. **Draft.** Outline, then draft; do not edit yet.
4. **Edit.** Run the editing pass (clarity, conciseness, correctness) from [references/writing-process.md](references/writing-process.md) as a separate step.
5. **Check.** Hold the draft to the checklist line by line, and to the repository's guides where the profile names them; revise every line that fails.
6. **Lint.** Run the repository's Markdown linters (`pre-commit`, `markdownlint`, or `vale`) and fix what they report; confirm every link resolves and the page holds one mode.

The result ends with one line per step, so the caller can see what ran:

```text
Steps run:
- Classify: <mode, audience, goal>
- Template: <skeleton or template used>
- Draft: <what was drafted>
- Edit: <what the pass changed>
- Check: <checklist and guides applied>
- Lint: <command run and its result, or why none ran>
```

A small write (a code comment, or a short edit to an existing document) takes the lite route instead: check it against its checklist and send it.
