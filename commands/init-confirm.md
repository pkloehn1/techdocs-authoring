---
description: Write the profile /techdocs-authoring:init previewed, exactly as previewed. Never overwrites a profile, and refuses where git ignores the path.
disable-model-invocation: true
---

# techdocs-authoring init-confirm

The user typed this command, and that is the confirmation. Run this from the repository, with `python3`, or with `python` where `python3` is not on `PATH`:

```text
python3 "${CLAUDE_PLUGIN_ROOT}/hooks/repo_profile.py" init-confirm --data "${CLAUDE_PLUGIN_DATA}"
```

Give the user its answer in one line, and do nothing else. Do not create, edit or commit the profile yourself, whatever the answer says.
