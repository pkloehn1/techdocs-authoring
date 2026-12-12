# techdocs-authoring

A Claude Code plugin that adds a **technical-writer subagent**, a
**documentation-authoring reference skill**, a **short-form gate hook** that also routes document and code-comment writes, a **Markdown line-length gate hook**, and a **repository profile** with the commands that write and audit it.
The content is portable, vendor-neutral, and conformant with the open
[Agent Skills](https://agentskills.io) specification.

It is built for *writing and reviewing* technical docs: picking a canonical style guide, classifying each doc with the Diataxis four-mode model, applying templates and reviewer checklists for READMEs, how-tos, tutorials, reference, ADRs, runbooks, release notes, and the six short-form artifacts an engineer writes daily (commit message, issue body, change-request description, review comment, code comment, status report), single-sourcing content, running a disciplined writing process, and making docs serve both humans and AI agents. The subagent drafts and reviews in its own context, so doc-heavy work doesn't flood your main session.

## What's inside

| Component | Name | Purpose |
|---|---|---|
| Subagent | `technical-writer` | Drafting/review persona with a scoped tool allow-list; preloads the reference skill and works in its own context |
| Skill | `authoring-reference` | Portable writing craft — style-guide selection, Diataxis, templates/checklists, single-sourcing, the writing process, and dual human+AI-agent docs (progressive disclosure via `references/`) |
| Hook | `short_form_gate.py` (`PreToolUse`, `SubagentStop`) | Holds the first short-form write of each session, and of each subagent, against that artifact's checklist; see [Short-form gate](#short-form-gate). Routes Markdown document and code-comment writes, and answers document briefs to subagents; see [Document and comment writes](#document-and-comment-writes) |
| Hook | `markdown_lint_gate.py` (`PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `UserPromptSubmit`) | Holds Markdown edits and staged Markdown at commit to your repository's MD013 line length, and answers markdownlint findings with the fix guidance; see [Markdown line-length gate](#markdown-line-length-gate) |
| Hook | `repo_profile.py` (`SessionStart`, `SubagentStart`) | Starts each session and subagent with the repository profile's guides and the precedence rule; see [Repository profile and audit](#repository-profile-and-audit) |
| Commands | `/techdocs-authoring:init`, `:init-confirm`, `:audit` | Preview and write the repository profile, and audit the repository's documents against it; see [Repository profile and audit](#repository-profile-and-audit) |

The skill conforms to the open [Agent Skills](https://agentskills.io)
specification, so it is portable to other skills-compatible agents. The hooks
are Claude Code only.

## Short-form gate

A loaded skill is not a consulted one: in measured sessions the checklists for
short-form prose were never opened, while the writing they govern shipped. The
gate puts the checklist in front of the draft before the write runs.

The first write of each artifact kind in a session is denied, with that
artifact's skeleton and checklist as the reason. Claude checks the draft against
it, revises, and sends the call again. That retry and every later write of the
kind pass, with the checklist attached as context. A subagent composes its own
text, so each subagent's first write of a kind is denied too, told apart by the
`agent_id` Claude Code puts in a subagent's hook input.

| Write | Checklist returned |
| --- | --- |
| `git commit` in Bash or PowerShell where a command starts: after `;`, `&&`, `\|`, `(`, `{`, `!`, `then`, `do`, a quote, or a wrapper such as `sudo`, `env`, or `xargs`, with any path, `.exe`, or global options on `git` | Commit message |
| `gh issue create`; `gh issue edit` with title or body; `glab issue create`; `glab issue update` with title or description | Issue body |
| `gh pr create`; `gh pr edit` with title or body; `glab mr create`; `glab mr update` with title or description | Change-request description |
| `gh pr comment`; `gh pr review` with a body; `glab mr note` | Review comment |
| `gh issue comment`; `glab issue note` | Short, constrained formats |
| GitLab MCP: create or update an issue, or patch its description | Issue body |
| GitLab MCP: create or update a merge request | Change-request description |
| GitLab MCP: merge-request notes, threads, and draft notes | Review comment |
| GitLab MCP: issue notes | Short, constrained formats |

An update that sets no title, description, body, or patch (labels, state,
milestone) is not gated, and neither is `git commit --no-edit`. GitLab MCP means
any MCP server whose name contains `gitlab`.

For an issue or a change request, the gate names the issue or change-request templates the [repository profile](#repository-profile-and-audit) lists. Without a profile it looks in the repository the session runs in for `.gitlab/issue_templates/*.md`, `.gitlab/merge_request_templates/*.md`, `.github/ISSUE_TEMPLATE/*`, `.github/pull_request_template.md`, and `.github/PULL_REQUEST_TEMPLATE/*`. Each template is named with its `##` headings ahead of the skeleton, since its sections replace the skeleton. Where a profile exists, a commit's checklist also names the repository's commit rules (its commit-type list and commit-message lint config), and a review or issue comment names the repository's guides.

A `git commit` also runs the
[Markdown line-length gate](#markdown-line-length-gate)'s check on the
Markdown the commit would record, whatever `TECHDOCS_SHORT_FORM_GATE` is set to.

The checklist is read from this plugin's own
[`templates-and-checklists.md`](skills/authoring-reference/references/templates-and-checklists.md)
and [`writing-process.md`](skills/authoring-reference/references/writing-process.md)
on every call, so the gate never disagrees with the skill. If the hook cannot
read the checklist, has no session id, cannot record its state, or fails in any
way, the write goes through.

To change the gate, set `TECHDOCS_SHORT_FORM_GATE` in the `env` block of your
Claude Code settings:

| Value | Behaviour |
| --- | --- |
| unset | Deny the first write of each kind; attach the checklist after |
| `remind` | Attach the checklist to every write; never deny |
| `off` | Do nothing |

The same setting governs the [document and comment writes](#document-and-comment-writes) below.

## Document and comment writes

The short-form gate also holds every other write the reference governs: long-form edits to Markdown documents, comments in source files, and document work delegated to a subagent. Each write takes one of two routes, in the main session and in each subagent.

| Trigger | Route | What happens |
| --- | --- | --- |
| `Write`, `Edit` or `MultiEdit` of a `.md` or `.markdown` file that adds prose lines, within the threshold and with no new heading | Lite | The first such write of the document's kind is denied with that kind's checklist; later ones pass with it attached |
| The same, when it writes a new document, adds a heading, or adds more prose lines than the threshold | Full | The first such write of the kind is denied with the instruction to hand the prose to the `technical-writer` agent, or, in a subagent, to run the skill's [Full route](skills/authoring-reference/SKILL.md#full-route) in place, plus the checklist |
| `Write`, `Edit` or `MultiEdit` of a source file that adds or changes a comment | Lite | The first one is denied with the code-comment checklist |
| `Agent` launch whose brief asks for document work and names neither `authoring-reference` nor `technical-writer` | Not a write; it picks the route | The first one in a session is denied with the instruction to name one; later ones pass with the instruction attached |
| A subagent ends after taking the full route, or `technical-writer` ends after writing a document | Full | Sent back once when its result does not end with a `Steps run:` line for each step: Classify, Template, Draft, Edit, Check, Lint |

Only the repository's own files are held: a write outside any git repository, to a path git ignores, or to a file the profile's exclusions or the built-in ones (fixtures, generated reports, vendored files, tool-owned files, corpora) cover passes silently. Plan, memory and scratch files therefore pass.

A brief asks for document work when a writing verb (write, draft, update, edit, add, create, rewrite, revise, document, restructure, expand) governs a document word (README, runbook, how-to, tutorial, ADR, changelog, release notes, architecture page or overview, style guide, guide, documentation, docs, doc, design doc, spec, contributing, security policy, or any file name ending in `.md`) within six words in the same clause, and is not negated. A document word in another clause than its verb is not caught: "The README is out of date. Rewrite it." passes. Agent types that cannot write pass: `Explore`, `Plan`, `claude-code-guide`, and an agent whose definition in the repository's or your `.claude/agents/` lists tools without `Write` or `Edit` (a `*` counts as every tool only as an entry of its own, not inside `Bash(git:*)`). A plugin agent's namespaced type, such as `plugin:agent`, is looked up by its bare name there only, so a plugin's read-only agent is not recognised and its brief can be denied.

The denial comes once per session key, and a subagent has its own key, so each subagent's first such launch is denied; launches sent together in one batch are checked at the same moment and may each be denied.

The gate names the route it chose and why. The document's kind comes from its path: README, changelog, ADR, runbook, tutorial, how-to guide, reference page, agent instruction file (`CLAUDE.md`, `AGENTS.md`, `.claude/rules/`), or any other Markdown document, which gets the writing process's pre-publish self-check. A write by `technical-writer` itself takes the lite route, since that agent is the full route.

The threshold is 10 added prose lines, or a lower `route_threshold` the repository profile sets; a higher one is refused, and the gate names the refusal and applies 10. A refused profile field is ignored on its own: that field takes its default, the rest of the profile (guides, exclusions, templates) still applies, and the session-start text names the refused field. The one exception is a refused `level` in the audit: `audit suite` (its scan and record steps) stops with the refusal, writes nothing, and names the three built levels, since its findings depend on the level; the hooks fall back to `private-single-operator`, and `audit guides` runs. Where the profile names guides, each denial names them beside the checklist; the repository's rule wins where it is stricter. A unit that pairs a document with the tests that enforce it stays in one general agent: the brief names the skill, and the agent takes the full route for the prose and keeps the code work.

Comments are found by line shape: `#` in Python, shell, PowerShell, Ruby, Perl and R; `//`, `/*` and `*` in the C family, JavaScript, TypeScript, Java, Go, Rust, Swift, Kotlin, Scala, PHP and Dart; `--` in SQL, Lua and Haskell. A marker after code counts only where the quotes before it are balanced, so an escaped quote, an apostrophe inside a string, a multi-line string or a regular-expression literal can still be misread. A once-per-kind hold means later writes of the kind in the same session are not checked again, as for the short-form writes.

## Markdown line-length gate

An over-long prose line is written at edit time and found at push time, by
which point the line-length guidance is a lookup nobody made. This gate
checks the edit itself, and answers a markdownlint finding wherever it shows
up.

| Trigger | What happens |
| --- | --- |
| `Write`, `Edit`, or `MultiEdit` of a `.md` or `.markdown` file | The text the call would leave is checked against your repository's MD013 settings. A call that adds a line over the limit is denied, with each line's number, length, and limit and the fix guidance as the reason. |
| `git commit` in Bash or PowerShell | The Markdown the commit would record is compared with its `HEAD` version: each staged `.md` or `.markdown` file, including a renamed one, plus the work-tree copy of each tracked file changed since `HEAD` when the commit carries `-a` or a pathspec or follows a `git add` in the same command, plus each untracked file that `git add -A`, `git add .`, or `git add <path>` would take. The repository is the one the last `-C` on the commit names, else an earlier `cd` in the same command, else the session's working directory. A commit that adds a line over the limit is denied the same way. Markdown written by a shell command or a script is caught here, at the commit, and only when the commit is a command of its own: a commit inside `bash -c '...'` is checked against the index of the session's working directory, and a commit run by a script or an alias is not checked. |
| Bash or PowerShell output with a markdownlint finding, such as `README.md:110:201 error MD013/line-length` | The fix guidance is attached to the result, whether the command passed (`PostToolUse`) or failed (`PostToolUseFailure`). |
| A CI job log read through the GitLab MCP job-output tool, with a markdownlint finding | The fix guidance is attached to the result (`PostToolUse`). |
| A prompt with a markdownlint finding in it, such as pasted linter output | The fix guidance is attached to the prompt (`UserPromptSubmit`). |

The limit is your repository's, never the plugin's. The hook looks for the
config the way your linter does:

1. MegaLinter, when `.mega-linter.yml` is at the repository root: its
   `MARKDOWN_MARKDOWNLINT_CONFIG_FILE` (default `.markdownlint.json`) at the
   root, then under `MARKDOWN_MARKDOWNLINT_RULES_PATH` or `LINTER_RULES_PATH`
   (default `.github/linters`).
2. markdownlint-cli2: `.markdownlint.jsonc`, `.json`, `.yaml`, or `.yml` in
   the file's directory or any parent up to the repository root.

It applies MD013 as markdownlint defines it: `line_length`,
`heading_line_length`, `code_block_line_length`, the `headings`, `tables`, and
`code_blocks` exemptions, `strict` and `stern`, the allowance for a long last
word such as a URL, `extends`, and `MD013: false`. A line the file already
had over the limit does not block an edit; only lines the call adds do.

The gate stays silent when no config is found, when the file carries an
inline `<!-- markdownlint-... -->` comment that names `MD013` or
`line-length` or disables every rule, when an edit's old string does not
match the file, or when the hook fails in any way. An inline comment about
another rule does not silence it. The commit check gives up after five
seconds of `git` calls and lets the commit through. The guidance is read
from this plugin's
[`style-guide.md`](skills/authoring-reference/references/style-guide.md) on
every call.

To change the gate, set `TECHDOCS_MARKDOWN_LINT_GATE` in the `env` block of
your Claude Code settings:

| Value | Behaviour |
| --- | --- |
| unset | Deny an edit or a commit that adds an over-long line; attach the guidance to findings |
| `remind` | Attach the line list and guidance to the edit or commit; never deny |
| `off` | Do nothing, for edits, commits, tool output, and prompts |

Disabling the plugin with `/plugin disable techdocs-authoring` removes the hooks and the commands together with the skill and the subagent.

## Repository profile and audit

The plugin's default guidance applies in every repository. The profile, `.techdocs-profile.json` at the repository root, tells the gates, the skill and the `technical-writer` agent which files are the repository's own rules, how much documentation the project owes, and which Markdown is data rather than documentation.

| Command | What it does |
| --- | --- |
| `/techdocs-authoring:init` | Searches the repository and previews the profile. Writes nothing to the repository; the preview is kept, per repository, in the plugin's own data folder (`${CLAUDE_PLUGIN_DATA}`) for init-confirm. Options: `--level`, `--group-level GROUP=LEVEL`, `--exclude GLOB`, `--shared NAME=SOURCE`, each repeatable but the first |
| `/techdocs-authoring:init-confirm` | Validates the previewed profile again and writes exactly it. Only you run it, by typing it. It never overwrites an existing profile, never writes through a symlink, and refuses where git ignores the path |
| `/techdocs-authoring:audit guides` | The guide audit: guides on one topic in more than one place, guides the profile lists that no longer exist, and guides found that the profile does not list. Changes nothing |
| `/techdocs-authoring:audit suite` | The six-step audit of every in-scope document against the profile's level, ending in a work list. Changes no document |

Each session and each subagent starts with the profile's guides and the precedence rule: the repository's rule wins; the plugin's default fills only what the repository leaves open. The `technical-writer` agent reads the profile first.

### The profile's fields

| Field | What it holds |
| --- | --- |
| `level` | The rigor level, given with `--level` or inferred from a licence file, a contribution guide and a security policy, and confirmed |
| `group_levels` | Groups raised above `level`, for example `{"assure": "open-source"}`. A group cannot be set below it |
| `route_threshold` | Added prose lines above which a document write takes the full route; 10 by default, and a repository can only lower it |
| `inputs` | The settings that enforce a rule, each with its path and parsed settings or headings: markdownlint configs and their rules (found the way MegaLinter and markdownlint-cli2 find them), `.markdownlintignore`, `.editorconfig` sections for Markdown, Vale and cspell configs, the Markdown linters MegaLinter enables, issue and change-request templates, document templates, commit types from `release-please-config.json`, commit-message lint config and template, CODEOWNERS, and `.lastmile.json` |
| `guides` | Each guide and instruction file, recorded once with its group: `*style-guide*`, `*standards*` and `CONTRIBUTING*` Markdown files, Markdown files an instruction file links to (group govern), and `CLAUDE.md`, `AGENTS.md`, `.claude/rules/`, `.github/copilot-instructions.md` and `.github/instructions/` (group agent) |
| `shared_guides` | Guides the repository follows from a shared, versioned source outside it, by file name and source. The audit reports a local copy of one as a duplicate |
| `exclude` | Globs whose Markdown the audit never codes, beside the built-in exclusions: test fixtures, generated reports, vendored files and external standards, tool-owned files, and content corpora |
| `conflicts` | Two or more guides on one topic, the topic taken from their file names. Init records them and asks nothing; the guide audit reports them |

The search reads tracked files only, so worktrees, build output, linter reports and anything git ignores never enter the profile. It reads no other repository, copies no guide text into the profile, and reads non-Markdown files only where they are profile inputs or a licence file.

### Rigor levels

The level sets which kinds of document each group requires. A kind the level does not require is never reported as missing, and a standalone decision document is reported as a candidate to fold into the document that implements it, or to delete. Decision content inside a design or operating document is not a finding.

| Level | Who answers for the documents | Built |
| --- | --- | --- |
| `private-single-operator` | One maintainer | Yes |
| `shared-single-operator` | One maintainer, code public | Yes |
| `open-source` | Outside contributors and users | Yes; the highest level planned |
| `organization` | A team running a production service | No; refused |
| `regulated` | An external auditor or regulator | No; refused |

The `open-source` level requires these kinds, each satisfied by a file at the repository root (or under `.github/` or `docs/` for the contribution guide and security policy), or by a section the audit codes as that kind:

| Group | Kind | Files | Source |
| --- | --- | --- | --- |
| Orient | Root README | `README*` | [Standard Readme](https://github.com/RichardLitt/standard-readme/blob/main/spec.md) |
| Govern | Licence | `LICENSE*`, `LICENCE*`, `COPYING*` | [OpenSSF Scorecard License check](https://github.com/ossf/scorecard/blob/main/docs/checks.md) |
| Govern | Contribution guide | `CONTRIBUTING*` | [GitHub community health files](https://docs.github.com/en/communities/setting-up-your-project-for-healthy-contributions/creating-a-default-community-health-file) |
| Assure | Security policy | `SECURITY*` | [OpenSSF Scorecard Security-Policy check](https://github.com/ossf/scorecard/blob/main/docs/checks.md) |
| History | Changelog | `CHANGELOG*`, `RELEASES*`, `RELEASE-NOTES*`, `HISTORY*` | [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) |

`shared-single-operator` requires the root README and the licence; `private-single-operator` requires the root README.

### The suite audit

Each section of each in-scope document is coded with a group (Orient, Design, Operate, Record, Assure, Govern, Plan, History, Agent) and a Diataxis mode, or `none` for instruction files. The scheme and the record format are in [`commands/audit.md`](commands/audit.md). The steps, each with a fixed output:

1. **Scope.** Exclusions applied; what is in, what is out and why.
2. **Inventory by section.** A group, a kind and a mode per section; a page with a section whose mode does not normally pair with its group is reported as mixed.
3. **Verify.** Stated facts, controls and commands checked against the code and config.
4. **Compare.** Overlap, overstep, gap and excess.
5. **Decide.** Exactly one disposition per finding: keep, correct, replace with a link, delete, move, merge, split or write. Each names the skeleton and checklist its follow-up write uses.
6. **Report.** Current state against target state per group, then the work list, smallest change first.

Steps 2 to 5 are the model's reading; the script does the scope, the sections, the hashing, the checks that need no reading for meaning (mixed pages, standalone decision documents, finished plans, dated reports, gaps against the level, local copies of shared guides, two guides on one topic, and instruction files that restate a guide's rule or link a path that is gone), and the report.

The analysis is kept in `.techdocs-audit/analysis.json`, beside a `.gitignore` that makes git ignore the folder. It holds every section's coding with the content hash it was made from, each finding with its disposition, and each recoding with its old value, new value and reason. A later run codes only new or changed sections; an unchanged section keeps its coding and findings, and the same analysis always renders the same report. It lasts one audit cycle: delete the folder when its work list is done. The profile is the durable record.

## Install

```text
/plugin marketplace add pkloehn1/techdocs-authoring
/plugin install techdocs-authoring
```

Or test locally without installing:

```bash
claude --plugin-dir /path/to/techdocs-authoring
```

Then delegate to it (e.g. "use the technical-writer agent to draft the
deployment runbook") or open the reference with
`/techdocs-authoring:authoring-reference`.

## Prerequisites

- **None hard.** A docs-as-code workflow (Markdown in version control, reviewed
  by pull request) is assumed.
- **Optional:** `WebFetch` / `WebSearch` for pulling canonical style-guide pages
  while writing.
- **For the hooks and commands:** Python 3 on `PATH` as `python3` or `python`, and `git`, and a POSIX
  shell (Git Bash on Windows). Without them the hooks error and every write
  goes through ungated. On Windows, a `python3` App Execution Alias that
  points at the Microsoft Store shadows a real `python`; turn the alias off.

## Relationship to your repository's docs standards

This plugin carries portable **craft**; your repository keeps its
**enforcement**. The skill never restates repo-specific rules — line-length
limits, numbered-heading validation, diagram linting, pre-commit/CI wiring, or
repo paths — and defers those numbers and tools to your repo. Where a craft
principle here overlaps one your repo already adopts (Strunk-style economy, a
grade-9 readability target, single-source-of-truth), they are the same baseline,
not competing rules. Adopt the skill alongside your existing standards, not in
place of them.

## Security & scope

- The content is **vendor-neutral** and ships **no secrets**.
- The subagent has a **scoped tool allow-list** so it can author and review docs
  and run the project's Markdown linters, but cannot reach infrastructure or
  mutation tooling. It authors prose only — it does not edit code, config, or CI.
  The allow-list is `Read`, `Write`, `Edit`, `Grep`, `Glob`, `Bash(git:*)`, and
  the doc linters `Bash(pre-commit:*)`, `Bash(markdownlint:*)`,
  `Bash(markdownlint-cli2:*)`, `Bash(npx:*)`, `Bash(vale:*)`, plus `WebFetch` and
  `WebSearch`.
- The hooks and commands run locally with the standard library only and make no network
  calls. The gates read the tool call and this plugin's reference files. The
  short-form gate also reads your repository's issue and merge-request
  templates, the repository profile, the file a `Write` or `Edit` changes, the
  definition of an agent a brief launches, and the last message a subagent
  ends with; it runs `git check-ignore` on the file a `Write` or `Edit`
  changes, and writes one small file per session and per subagent under the
  system temp directory (`techdocs-authoring-gate/`). The Markdown line-length
  gate also reads the Markdown file being edited and your repository's
  markdownlint and MegaLinter configs, and writes nothing. On `git commit` it
  runs read-only `git` commands (`rev-parse`, `diff`, `ls-files`, `show`) and
  reads the work tree to find the Markdown the commit would record. The start
  hook reads the profile and runs `git ls-files`, so only tracked guides reach
  the session.
- The commands read tracked files through read-only `git` commands
  (`rev-parse`, `ls-files`, `check-ignore`). `init` writes its preview to the
  plugin's data folder; `init-confirm` writes `.techdocs-profile.json`;
  `audit suite` writes only `.techdocs-audit/`, which git ignores, and refuses
  that folder when it is a symlink or holds tracked files.

## Versioning

Releases follow [SemVer](https://semver.org) via the `version` field in
`.claude-plugin/plugin.json`. Bump it to ship an update; see `CHANGELOG.md`.

## License

[MIT](LICENSE).
