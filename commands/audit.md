---
description: Report on the repository's documents and change none of them. Sub-commands are guides (the guide audit) and suite (the six-step audit against the profile's rigor level).
argument-hint: "guides | suite"
---

# techdocs-authoring audit

Run the sub-command the user named: `$ARGUMENTS`. With none, say that the sub-commands are `guides` and `suite`, and run `guides`. Each sub-command runs one check and changes no document; the suite keeps its working analysis in `.techdocs-audit/`, which git ignores.

Run the script from the repository, with `python3`, or with `python` where `python3` is not on `PATH`.

## guides

```text
python3 "${CLAUDE_PLUGIN_ROOT}/hooks/repo_profile.py" audit guides
```

Show its output whole: guides on one topic in more than one place, guides the profile lists that no longer exist, and guides found that the profile does not list. Propose no resolution unless the user asks for one.

## suite

The suite codes every section of every in-scope document and ends in a work list. The script scopes, splits sections, hashes them, keeps the analysis, runs the checks that need no reading for meaning, and renders the report. You do the reading, in steps 2 to 5. It needs the profile that `/techdocs-authoring:init-confirm` writes.

1. **Scope.** Run `python3 "${CLAUDE_PLUGIN_ROOT}/hooks/repo_profile.py" audit scan`. It applies the exclusions, reads the profile and its level, and lists the sections to code: those new or changed since the last run. A section it does not list keeps its coding and its findings; do not code it again.
2. **Inventory by section.** Read each listed section and code it with a group, a kind and a mode from the scheme below. Path and headings are hints, never the verdict.
3. **Verify.** Check each fact, control and command a section states against the code, the config and the rest of the page. A value a config file owns and a document repeats is a finding.
4. **Compare.** Find overlap (one topic in two places), overstep (a section doing another kind's job, or a file in the wrong place for its kind), gap (a kind the level requires that nothing provides) and excess (a kind the level does not require). Decision content inside a design or operating document is normal and is no finding. The script already reports mixed pages, standalone decision documents, finished plans, dated reports, gaps against the level, local copies of shared guides, two guides on one topic, and instruction files that restate a guide's rule or link a path that is gone; do not report those again.
5. **Decide.** Give every finding exactly one disposition: keep, correct, replace with a link, delete, move, merge, split or write. Write steps 2 to 5 to `.techdocs-audit/record.json` and run `python3 "${CLAUDE_PLUGIN_ROOT}/hooks/repo_profile.py" audit record .techdocs-audit/record.json`. It refuses the whole file, and records nothing, when a coding or a finding breaks the scheme; fix what it names and run it again.
6. **Report.** Run `python3 "${CLAUDE_PLUGIN_ROOT}/hooks/repo_profile.py" audit report` and show the report whole: current state against target state per group, then the work list, smallest change first, each item naming the skeleton its follow-up write uses. Propose no reorganization beyond the work list.

The record file holds the codings and the findings:

```json
{
  "codings": [
    {"id": "docs/setup.md#Settings", "group": "operate", "kind": "runbook", "mode": "reference"},
    {"id": "docs/plan.md#Plan", "group": "plan", "kind": "plan", "mode": "reference", "finished": true}
  ],
  "findings": [
    {"type": "overstep", "sections": ["docs/setup.md#Settings"], "disposition": "move", "note": "a settings table in a runbook"}
  ]
}
```

- A coding names a section by the id `audit scan` printed. Mark a plan whose every item is done with `"finished": true`.
- Changing the coding of a section that already has one, with unchanged content, needs a `"reason"`; the script records the old value, the new value and the reason.
- A finding's `type` is one of overlap, overstep, gap, excess, mixed, duplicate and incorrect. It names `sections` by id, or `paths`; a gap may instead name only the missing `kind`, and its `group`.

### The coding scheme

Each section takes a group (what it is about) and a mode (how it serves the reader). Short-form and instruction kinds take the mode `none`. A section whose group and mode do not normally pair marks its page as a mixed page; the script reports it.

| Group | Question | Kinds | Normal mode |
| --- | --- | --- | --- |
| Orient | What is this and where do I start? | root README, module README, docs index, codemap, `llms.txt` | how-to, reference |
| Design | How is it built and why? | architecture overview, view, concept or strategy, specification, domain knowledge, decision record | explanation, reference |
| Operate | How do I deploy, change, recover or fix it? | runbook, playbook, deploy workflow, troubleshooting, first-run tutorial | how-to, tutorial |
| Record | What exists, and in what state? | inventory, register, service record, contract, code table | reference |
| Assure | What protects it, and what is exempt? | security policy, control record, exemption register, compliance checklist | reference, how-to |
| Govern | What rules does a change follow? | style guide, standard, contribution guide, workflow, test strategy, policy, licence | reference, how-to |
| Plan | What is intended, and how far along? | requirements, roadmap, plan, option analysis | reference, explanation |
| History | What changed, and when? | changelog, release notes, dated report | reference |
| Agent | How must an agent work here? | root instruction file, path-scoped rule, skill, subagent definition | none |

The modes are tutorial, how-to, reference, explanation and none. Use the kind names in the table where one fits: the script reads `decision record`, `plan`, `dated report` and the kinds the level requires by those names.
