---
description: Preview the repository's documentation profile (rigor level, profile inputs, guides, shared guides, exclusions, conflicts). Writes nothing.
argument-hint: "[--level LEVEL] [--group-level GROUP=LEVEL] [--exclude GLOB] [--shared NAME=SOURCE]"
---

# techdocs-authoring init

Run this from the repository, with `python3`, or with `python` where `python3` is not on `PATH`:

```text
python3 "${CLAUDE_PLUGIN_ROOT}/hooks/repo_profile.py" init --data "${CLAUDE_PLUGIN_DATA}" $ARGUMENTS
```

Quote any argument value that holds a space. Show the user the preview it prints, whole. Nothing is written to the repository; the preview is kept in the plugin's own data folder for init-confirm. If the script says the data folder was not passed, stop and tell the user; do not run it another way.

When the user named no level, the preview gives the level it inferred and why. Ask the user to confirm that level or name another of `private-single-operator`, `shared-single-operator` and `open-source`, and run init again with `--level` for another. `organization` and `regulated` are not built; the script refuses them. Each further option repeats:

- `--group-level GROUP=LEVEL` raises one group above the repository's level, for example `assure=open-source`.
- `--exclude GLOB` keeps Markdown that is data out of the audit, beside the built-in exclusions.
- `--shared NAME=SOURCE` records a guide the repository follows from a shared, versioned source, for example `python-style-guide.md=shared-guides@1.2.0`.

Do not ask the user to resolve a conflict between two guides on one topic: the profile records it, and `/techdocs-authoring:audit guides` reports it.

The user writes the previewed profile with `/techdocs-authoring:init-confirm`.
