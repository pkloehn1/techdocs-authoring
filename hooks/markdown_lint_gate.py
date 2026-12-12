#!/usr/bin/env python3
"""Hold Markdown prose to the repository's MD013 line length, and answer markdownlint findings.

Three events, one script:

- PreToolUse on Write, Edit and MultiEdit of a ``.md`` or ``.markdown`` file:
  compute the text the call leaves behind and deny it when it adds a line over
  the repository's MD013 limit, listing each line with the fix guidance.
- PostToolUse and PostToolUseFailure on Bash and PowerShell, and PostToolUse on
  the GitLab MCP job-log tool: when the output holds a markdownlint finding
  (``file.md:110:201 error MD013/line-length``), attach the guidance. A failing
  linter exits non-zero, which Claude Code reports as PostToolUseFailure, so
  both events are needed.
- UserPromptSubmit: the same, for linter output the operator pastes.

Markdown written by Bash, PowerShell or a script never reaches the edit gate,
so the short-form hook calls ``staged_findings`` on every ``git commit`` and
holds the Markdown it would record to the same check: the index, plus the
work-tree copies that ``commit -a``, a pathspec on the commit, or an earlier
``git add`` in the same command would take, in the repository that ``cd`` and
``-C`` point the commit at.

The limit comes from the repository's own markdownlint config, found the way
MegaLinter and markdownlint-cli2 find it, and the guidance from this plugin's
style-guide reference at call time. Without a config the gate stays silent.

Every failure path allows the call: no config, an unreadable file, an old
string that does not match, or any exception.

Set TECHDOCS_MARKDOWN_LINT_GATE=remind to turn the edit denial into context, or
=off to silence all three events.

Stdlib only. Self-test::

    python hooks/markdown_lint_gate.py --self-test
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

import short_form_gate
from short_form_gate import _REFERENCES, _SKILL, section

# Rule -> (reference file, heading prefix of its fix section).
_GUIDANCE: dict[str, tuple[str, str]] = {
    "MD013": ("style-guide.md", "Fixing a line-length finding"),
}

_MD_SUFFIXES = (".md", ".markdown")
_NATIVE_CONFIGS = (".markdownlint.jsonc", ".markdownlint.json", ".markdownlint.yaml", ".markdownlint.yml")
_MEGALINTER_CONFIGS = (".mega-linter.yml", ".mega-linter.yaml")

# `file.md:110:201 error MD013/line-length ...` from markdownlint-cli, -cli2 and
# MegaLinter. The location prefix keeps a rule named in prose from matching.
_FINDING = re.compile(r":\d+(?::\d+)?\s+(?:error\s+|warning\s+)?(MD0\d\d)/([a-z][a-z-]*)")

# An inline comment that names MD013 or line-length, or disables every rule.
# shortcut: such a comment silences the gate for the whole file, not only the
# range it covers; model the ranges if a real file needs it.
_INLINE_CONFIG = re.compile(
    r"<!--\s*markdownlint-(?:disable(?:-file|-line|-next-line)?\s*-->|[\w-]+[^>]*?(?:\bMD013\b|line[-_]length))",
    re.IGNORECASE,
)

_STAGED_BUDGET = 5.0  # seconds of git calls, inside the hook's 10-second timeout

# Shell words for commit_scope: a quoted run stays one word, and separators split commands.
_TOKEN = re.compile(r"""&&|\|\||[;|&(){}\n]|(?:"[^"]*"|'[^']*'|[^\s;|&(){}"'])+""")
_SEPARATOR = re.compile(r"&&|\|\||[;|&(){}\n]")
_QUOTED = re.compile(r""""([^"]*)"|'([^']*)'""")
_ASSIGNMENT = re.compile(r"^\w+=")
_WRAPPERS = {"sudo", "env", "time", "xargs", "command", "nohup", "then", "do", "else", "if", "while", "until", "!", "$", "`"}
_COMMIT_LONG_VALUE = {
    "--message", "--file", "--reuse-message", "--reedit-message", "--template",
    "--author", "--date", "--fixup", "--squash", "--cleanup", "--trailer",
}

# From markdownlint's lib/md013.mjs.
_NOT_WRAPPABLE = re.compile(r"^(?:[#>\s]*\s)?\S*$")
_LAST_RUN = re.compile(r"\S*$")

_FENCE = re.compile(r"^\s*(?:>\s*)*(`{3,}|~{3,})(.*)$")
_INDENTED = re.compile(r"^(?: {4}|\t)")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")
_ATX = re.compile(r"^ {0,3}#{1,6}(?:\s|$)")
_SETEXT = re.compile(r"^ {0,3}(?:=+|-+)\s*$")
_TABLE_DELIMITER = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
_DEFINITION = re.compile(r"^ {0,3}\[[^\]]+\]:\s*\S")
# A line holding only a link, image or autolink, optionally in a list item,
# a blockquote or (strong) emphasis.
_LINK_ONLY = re.compile(
    r"^\s*(?:(?:[-*+]|\d+[.)])\s+|>\s*)*[*_]*"
    r"(?:!?\[[^\]]*\](?:\([^)]*\)|\[[^\]]*\])|<[a-z][\w+.-]*:[^>\s]*>|https?://\S+)"
    r"[*_]*\s*$",
    re.IGNORECASE,
)

_JSONC_NOISE = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*[\s\S]*?\*/')


def _scalar(value: str) -> Any:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    if value in ("true", "false"):
        return value == "true"
    try:
        return int(value)
    except ValueError:
        return value


def _yaml(text: str) -> dict[str, Any]:
    """Top-level keys of a markdownlint or MegaLinter YAML file, one mapping level deep.

    shortcut: covers the block and flow mappings these configs use, not YAML;
    move to a real parser if a config needs anchors, lists of maps or multi-line scalars.
    """
    out: dict[str, Any] = {}
    parent: dict[str, Any] | None = None
    for raw in text.splitlines():
        line = re.sub(r"(?:^|\s)#.*$", "", raw).rstrip()
        if line.strip() in ("", "---", "..."):
            continue
        m = re.match(r"^(\s*)(\"[^\"]*\"|'[^']*'|[^\s:]+)\s*:(?:\s+(.*))?$", line)
        if not m:
            continue
        key, value = m[2].strip("\"'"), (m[3] or "").strip()
        if m[1]:
            if parent is not None and value:
                parent[key] = _scalar(value)
        elif not value:
            parent = out[key] = {}
        elif value.startswith("{") and value.endswith("}"):
            pairs = (p.partition(":") for p in value[1:-1].split(",") if ":" in p)
            out[key], parent = {k.strip().strip("\"'"): _scalar(v) for k, _, v in pairs}, None
        else:
            out[key], parent = _scalar(value), None
    return out


def _jsonc(text: str) -> dict[str, Any]:
    text = _JSONC_NOISE.sub(lambda m: m[1] or "", text)
    data = json.loads(re.sub(r",(\s*[}\]])", r"\1", text))
    return data if isinstance(data, dict) else {}


def load_config(path: Path, depth: int = 0) -> dict[str, Any]:
    """A markdownlint config file, with `extends` merged shallowly as markdownlint does."""
    text = path.read_text(encoding="utf-8")
    config = _jsonc(text) if path.suffix in (".json", ".jsonc") else _yaml(text)
    base = config.pop("extends", None)
    if isinstance(base, str) and depth < 5:
        config = {**load_config(path.parent / base, depth + 1), **config}
    return config


def find_config(md_file: Path) -> Path | None:
    """The markdownlint config that governs *md_file*, or None.

    MegaLinter first, when the repository runs it: its config file name in the
    root, then under its rules path. Otherwise markdownlint-cli2's search: a
    `.markdownlint.*` file in the file's directory or any parent up to the root.
    shortcut: `.markdownlint-cli2.*` and `.markdownlintrc` are not read; add them
    if a repository keeps its MD013 settings there.
    """
    root = next((d for d in md_file.parents if (d / ".git").exists()), None)
    if root is None:
        return None
    for name in _MEGALINTER_CONFIGS:
        if (root / name).is_file():
            mega = _yaml((root / name).read_text(encoding="utf-8"))
            filename = str(mega.get("MARKDOWN_MARKDOWNLINT_CONFIG_FILE") or ".markdownlint.json")
            if filename != "LINTER_DEFAULT":
                rules = str(mega.get("MARKDOWN_MARKDOWNLINT_RULES_PATH") or mega.get("LINTER_RULES_PATH") or ".github/linters")
                for candidate in (root / filename, root / rules / filename):
                    if candidate.is_file():
                        return candidate
            break
    for directory in md_file.parents:
        for name in _NATIVE_CONFIGS:
            if (directory / name).is_file():
                return directory / name
        if directory == root:
            break
    return None


def md013_options(config: dict[str, Any]) -> dict[str, Any] | None:
    """MD013's parameters under *config*, or None when the rule is off."""
    upper = {str(k).upper(): v for k, v in config.items()}
    value = upper.get("MD013", upper.get("LINE-LENGTH", upper.get("LINE_LENGTH", upper.get("DEFAULT", True))))
    if isinstance(value, dict):
        return value
    return {} if value else None


def _classify(lines: list[str]) -> list[str]:
    """Per line: front, code, table, heading, definition or text."""
    kinds = ["text"] * len(lines)
    start = 0
    if lines and lines[0].strip() == "---":
        end = next((j for j in range(1, len(lines)) if lines[j].strip() in ("---", "...")), 0)
        if end:
            kinds[: end + 1] = ["front"] * (end + 1)
            start = end + 1
    fence, in_table, in_list = "", False, False
    for j in range(start, len(lines)):
        line = lines[j]
        m = _FENCE.match(line)
        if line.strip() and not _INDENTED.match(line):
            in_list = bool(_LIST_ITEM.match(line))
        if fence:
            kinds[j] = "code"
            if m and m[1][0] == fence[0] and len(m[1]) >= len(fence) and not m[2].strip():
                fence = ""
        elif m and not (m[1][0] == "`" and "`" in m[2]):
            fence, in_table, kinds[j] = m[1], False, "code"
        elif not line.strip():
            in_table = False
        elif _INDENTED.match(line) and not in_list and (j == start or kinds[j - 1] == "code" or not lines[j - 1].strip()):
            kinds[j] = "code"  # an indented code block cannot interrupt a paragraph; in a list it is item text
        elif in_table or ("|" in line and j + 1 < len(lines) and "-" in lines[j + 1] and _TABLE_DELIMITER.match(lines[j + 1])):
            in_table, kinds[j] = True, "table"
        elif _ATX.match(line):
            kinds[j] = "heading"
        elif _SETEXT.match(line) and j > start and kinds[j - 1] == "text" and lines[j - 1].strip():
            kinds[j] = kinds[j - 1] = "heading"
        elif _DEFINITION.match(line):
            kinds[j] = "definition"
    return kinds


def _length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2  # markdownlint counts UTF-16 code units


def violations(text: str, opts: dict[str, Any]) -> list[tuple[int, int, int, str]]:
    """(line number, length, limit, line) for each line MD013 would flag under *opts*.

    Mirrors markdownlint's lib/md013.mjs. shortcut: tables and code blocks are
    found by line shape, not a CommonMark parse, and code nested in a list is
    read as text; parse properly if a false denial shows up in real use.
    """
    limit = int(opts.get("line_length", 80))
    limits = {"heading": int(opts.get("heading_line_length", limit)), "code": int(opts.get("code_block_line_length", limit))}
    strict, stern = bool(opts.get("strict")), bool(opts.get("stern"))
    excluded = {kind for kind, key in (("code", "code_blocks"), ("table", "tables"), ("heading", "headings")) if not opts.get(key, True)}
    lines = re.split(r"\r\n|\r|\n", text)
    found = []
    for number, (line, kind) in enumerate(zip(lines, _classify(lines)), 1):
        maximum = limits.get(kind, limit)
        if kind in ("front", "definition") or kind in excluded or maximum <= 0:
            continue
        # md013.mjs drops the link-only exemption under strict, whatever the rule's doc says.
        if not strict and ((stern and _NOT_WRAPPABLE.match(line)) or _LINK_ONLY.match(line)):
            continue
        measured = line if strict or stern else _LAST_RUN.sub("#", line, count=1)
        if _length(measured) > maximum:
            found.append((number, _length(line), maximum, line))
    return found


def guidance(rules: set[tuple[str, str]], references: Path = _REFERENCES) -> str:
    """The fix guidance for each (rule, alias) pair, from the skill's references."""
    parts = []
    for rule, alias in sorted(rules):
        body = section(*_GUIDANCE[rule], references) if rule in _GUIDANCE else ""
        parts.append(body or f"{rule}/{alias}: fix the reported lines against the repository's own markdownlint config, then re-run its linter.")
    return "\n\n".join(parts)


def _added(before: str, after: str, opts: dict[str, Any]) -> list[tuple[int, int, int, str]]:
    """The violations in *after* that *before* did not already have."""
    # A line already over the limit is not this change's doing; each one excuses one copy.
    existing = Counter(v[3] for v in violations(before, opts))
    added = []
    for v in violations(after, opts):
        if existing[v[3]]:
            existing[v[3]] -= 1
        else:
            added.append(v)
    return added


def _listing(added: list[tuple[int, int, int, str]]) -> str:
    return "\n".join(f"- line {n}: {length} characters (limit {limit})" for n, length, limit, _ in added)


def _changed(raw: str) -> list[tuple[str, str]]:
    """(old path, path) per entry of `git diff --name-status -z`; a rename or copy has two paths."""
    fields, out, i = raw.split("\0"), [], 0
    while i + 1 < len(fields) and fields[i]:
        if fields[i][0] in "RC":
            out.append((fields[i + 1], fields[i + 2]))
            i += 3
        else:
            out.append((fields[i + 1], fields[i + 1]))
            i += 2
    return out


def _path(base: Path, arg: str) -> Path:
    """*arg* resolved against *base*; Git Bash's /c/... form becomes C:/... on Windows."""
    if os.name == "nt":
        arg = re.sub(r"^/([A-Za-z])(?=/|$)", r"\1:", arg)
    return base / os.path.expanduser(arg)


def commit_scope(command: str, cwd: str) -> tuple[Path, list[tuple[Path, list[str]]], list[tuple[Path, list[str]]]]:
    """Where the git commit in *command* runs, and what it takes from the work tree.

    Returns (directory, tracked, untracked). The directory is *cwd* after each
    earlier `cd`, then each `-C` on the commit. tracked and untracked hold
    (directory, pathspec) pairs, from `commit -a` or a pathspec on the commit and
    from an earlier `git add`, whose files the commit records from the work tree
    rather than the index; an empty pathspec is the whole repository.
    shortcut: reads one level of shell, so a commit inside bash -c '...' runs
    in *cwd* with the index only; recurse into such strings if that misleads.
    """
    here, tracked, untracked, words = Path(cwd), [], [], []
    for token in _TOKEN.findall(command) + [";"]:
        if not _SEPARATOR.fullmatch(token):
            words.append(_QUOTED.sub(lambda m: m[1] if m[1] is not None else m[2], token))
            continue
        words, simple = [], words
        while simple and (simple[0] in _WRAPPERS or _ASSIGNMENT.match(simple[0]) or simple[0].startswith("-")):
            simple.pop(0)
        if not simple:
            continue
        name, args = simple[0], simple[1:]
        if name.lower() in ("cd", "pushd", "set-location", "sl"):
            target = next((a for a in args if not a.startswith("-")), "")
            here = _path(here, target) if target else here
            continue
        if re.sub(r"\.exe$", "", re.split(r"[/\\]", name)[-1].lower()) != "git":
            continue
        where, i = here, 0
        while i < len(args) and args[i].startswith("-"):
            if args[i] in ("-C", "-c") and i + 1 < len(args):
                where = _path(where, args[i + 1]) if args[i] == "-C" else where
                i += 1
            i += 1
        sub, rest = (args[i], args[i + 1:]) if i < len(args) else ("", [])
        every, update, skip, paths = False, False, False, []
        for k, a in enumerate(rest):
            if skip:  # the value of -m, -F, --author and the like
                skip = False
            elif a == "--":
                paths += rest[k + 1:]
                break
            elif a.startswith("--"):
                every |= a == "--all"
                update |= a == "--update"
                skip = sub == "commit" and a in _COMMIT_LONG_VALUE
            elif a.startswith("-") and sub == "commit":
                # A cluster such as -am: flags up to the first one that takes a value.
                flags, value, attached = re.match(r"([^mFCctS]*)([mFCctS]?)(.*)", a[1:]).groups()
                every |= "a" in flags
                skip = value in tuple("mFCct") and not attached
            elif a.startswith("-"):
                every |= "A" in a
                update |= "u" in a
            else:
                paths.append(a)
        if sub == "add":
            if paths or every or update:
                tracked.append((where, paths))
            if not update and (paths or every):
                untracked.append((where, paths))
        elif sub == "commit":
            if every or paths:
                tracked.append((where, [] if every else paths))
            return where, tracked, untracked
    return Path(cwd), [], []


def staged_findings(cwd: str, references: Path = _REFERENCES, command: str = "") -> str:
    """Why the Markdown the git commit in *command* would record cannot be committed, or empty.

    The backstop for Markdown written by a shell or a script, which the edit
    gate never sees. Reads the index, and the work-tree copies the commit or an
    earlier `git add` in the same command would record, in the repository the
    commit runs in. Judges only lines added over HEAD, with the edit gate's
    config discovery and exemptions. Empty on any error.
    """
    if not cwd or os.environ.get("TECHDOCS_MARKDOWN_LINT_GATE", "").strip().lower() == "off":
        return ""
    deadline = time.monotonic() + _STAGED_BUDGET

    def git(where: Path | str, *args: str) -> subprocess.CompletedProcess[bytes]:
        timeout = max(0.1, deadline - time.monotonic())
        return subprocess.run(["git", "-C", str(where), *args], capture_output=True, timeout=timeout, check=False)

    def text(raw: bytes) -> str:
        return raw.decode("utf-8", errors="replace").replace("\r\n", "\n")

    def names(raw: bytes) -> list[tuple[str, str]]:
        return [(n, n) for n in text(raw).split("\0") if n]

    parts, reported = [], set()
    try:
        where, tracked, untracked = commit_scope(command, cwd)
        top = git(where, "rev-parse", "--show-toplevel")
        if top.returncode:
            return ""
        root = Path(text(top.stdout).strip())
        index = git(root, "diff", "--cached", "--name-status", "--diff-filter=AMR", "-z", "--", "*.md", "*.markdown")
        candidates = [(old, new, False) for old, new in _changed(text(index.stdout))]
        for directory, spec in tracked:
            diff = git(directory, "diff", "HEAD", "--name-status", "--diff-filter=AMR", "-z", "--", *(spec or [":/"]))
            # Before the first commit there is no HEAD, and every tracked file is new.
            pairs = _changed(text(diff.stdout)) if diff.returncode == 0 else names(
                git(directory, "ls-files", "-z", "--full-name", "--", *(spec or [":/"])).stdout)
            candidates += [(old, new, True) for old, new in pairs]
        for directory, spec in untracked:
            listed = git(directory, "ls-files", "--others", "--exclude-standard", "-z", "--full-name", "--", *(spec or [":/"]))
            candidates += [(old, new, True) for old, new in names(listed.stdout)]
        for old, name, from_disk in candidates:
            if name in reported or not name.lower().endswith(_MD_SUFFIXES):
                continue
            config = find_config(root / name)
            opts = md013_options(load_config(config)) if config else None
            if from_disk:
                body = (root / name).read_bytes() if (root / name).is_file() else None
            else:
                staged = git(root, "show", f":{name}")
                body = None if staged.returncode else staged.stdout
            if opts is None or body is None or _INLINE_CONFIG.search(text(body)):
                continue
            head = git(root, "show", f"HEAD:{old}")
            added = _added(text(head.stdout) if head.returncode == 0 else "", text(body), opts)
            if added:
                reported.add(name)
                parts.append(f"{name} (limit set in {config}):\n{_listing(added)}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    if not parts:
        return ""
    return (
        "The Markdown this commit would record adds lines over the repository's MD013 line length. "
        "Rewrite them, stage the files again, then send the commit again:\n\n"
        + "\n\n".join(parts)
        + f"\n\nFrom {_SKILL}:\n\n{guidance({('MD013', 'line-length')}, references)}"
    )


def proposed_text(tool: str, tool_input: dict[str, Any]) -> tuple[str, str] | None:
    """(before, after) for a Write, Edit or MultiEdit of tool_input's file, or None when an edit cannot apply."""
    path = Path(str(tool_input.get("file_path", "")))
    try:
        before = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    except (OSError, ValueError):
        before = ""
    if tool == "Write":
        return before, str(tool_input.get("content", ""))
    edits = tool_input.get("edits") if tool == "MultiEdit" else [tool_input]
    if not isinstance(edits, list):
        return None
    after = before
    for e in edits:  # MultiEdit applies each edit to the result of the last
        old, new = (str(e.get(k, "")) for k in ("old_string", "new_string")) if isinstance(e, dict) else ("", "")
        if not old or old not in after:
            return None
        after = after.replace(old, new) if e.get("replace_all") else after.replace(old, new, 1)
    return before, after


def _edit_gate(payload: dict[str, Any], mode: str, references: Path) -> dict[str, Any] | None:
    tool_input = payload.get("tool_input")
    tool = payload.get("tool_name")
    if not isinstance(tool_input, dict) or tool not in ("Write", "Edit", "MultiEdit"):
        return None
    path = Path(str(tool_input.get("file_path", "")))
    if path.suffix.lower() not in _MD_SUFFIXES:
        return None
    texts = proposed_text(tool, tool_input)
    if texts is None:
        return None
    before, after = texts
    config = find_config(path)
    opts = md013_options(load_config(config)) if config else None
    if opts is None or _INLINE_CONFIG.search(after):
        return None
    added = _added(before, after, opts)
    if not added:
        return None
    listing = _listing(added)
    message = (
        f"This {tool} leaves {path.name} with lines over the MD013 line length set in {config}. "
        f"Rewrite them, then send the call again:\n{listing}\n\n"
        f"From {_SKILL}:\n\n{guidance({('MD013', 'line-length')}, references)}"
    )
    if mode == "remind":
        return _context("PreToolUse", message)
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": message}}


def decide(payload: dict[str, Any], references: Path = _REFERENCES) -> dict[str, Any] | None:
    """The hook response for *payload*, or None to stay silent."""
    mode = os.environ.get("TECHDOCS_MARKDOWN_LINT_GATE", "").strip().lower()
    event = str(payload.get("hook_event_name", ""))
    if mode == "off":
        return None
    if event == "PreToolUse":
        return _edit_gate(payload, mode, references)
    if event in ("PostToolUse", "PostToolUseFailure"):
        text = json.dumps(payload.get("tool_response"), ensure_ascii=False) + str(payload.get("error", ""))
    elif event == "UserPromptSubmit":
        text = str(payload.get("prompt", ""))
    else:
        return None
    rules = {(m[1], m[2]) for m in _FINDING.finditer(text)}
    if not rules:
        return None
    names = ", ".join(f"{r}/{a}" for r, a in sorted(rules))
    return _context(event, f"markdownlint findings: {names}. Fix guidance from {_SKILL}:\n\n{guidance(rules, references)}")


def _context(event: str, text: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def _self_test() -> int:
    """Run the built-in cases against scratch repositories; non-zero on any failure."""
    failures: list[str] = []

    def check(name: str, ok: Any) -> None:
        if not ok:
            failures.append(name)

    def out(r: Any) -> dict[str, Any]:
        return r["hookSpecificOutput"] if r else {}

    def denied(r: Any) -> bool:
        return out(r).get("permissionDecision") == "deny"

    def text(r: Any) -> str:
        return out(r).get("permissionDecisionReason", "") + out(r).get("additionalContext", "")

    # The live reference: a renamed heading must fail here, not silently drop the guidance.
    for rule, (filename, heading) in _GUIDANCE.items():
        check(f"live guidance for {rule} found", section(filename, heading).startswith(f"## {heading}"))

    prose = " ".join(["word"] * 60)[:271]  # 271 characters with spaces past any limit
    check("fixture prose is 271 characters", len(prose) == 271)
    url_line = "See " + "https://example.com/" + "a" * 250
    os.environ.pop("TECHDOCS_MARKDOWN_LINT_GATE", None)

    with tempfile.TemporaryDirectory() as scratch:
        base = Path(scratch)

        def repo(name: str, files: dict[str, str]) -> Path:
            root = base / name
            (root / ".git").mkdir(parents=True)
            for rel, body in files.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(body, encoding="utf-8")
            return root

        mega = {
            ".mega-linter.yml": "---\nLINTER_RULES_PATH: .linters\nMARKDOWN_MARKDOWNLINT_CONFIG_FILE: .markdownlint.yml\n",
            ".linters/.markdownlint.yml": "---\n# comment\nMD013:\n  line_length: 200\n  tables: false\n",
        }
        ml = repo("mega", mega)

        def write(root: Path, body: str, name: str = "README.md", event: str = "PreToolUse") -> Any:
            payload = {
                "hook_event_name": event,
                "tool_name": "Write",
                "tool_input": {"file_path": str(root / name), "content": body},
            }
            return decide(payload)

        # Discovery and config parsing.
        check("MegaLinter rules path found", find_config(ml / "docs" / "a.md") == ml / ".linters" / ".markdownlint.yml")
        check("YAML MD013 options read", (md013_options(load_config(ml / ".linters" / ".markdownlint.yml")) or {}).get("line_length") == 200)
        check("no .git means no config", find_config(base / "loose" / "a.md") is None)
        check("MD013 false disables", md013_options({"MD013": False}) is None)
        check("alias line-length read", md013_options({"line-length": {"line_length": 9}}) == {"line_length": 9})
        check("default false without MD013 disables", md013_options({"default": False}) is None)
        check("rule absent defaults on", md013_options({"MD033": False}) == {})

        # The edit gate.
        r = write(ml, f"# Title\n\n{prose}\n")
        check("271-char prose denied under 200", denied(r))
        check("denial names line, length and limit", "line 3: 271 characters (limit 200)" in text(r))
        check("denial carries the live guidance", "one paragraph per line" in text(r))
        check("prose within limit passes", write(ml, "# Title\n\nShort line.\n") is None)
        check("table exempt when tables false", write(ml, f"| a | b |\n| --- | --- |\n| {prose} | x |\n") is None)
        check("long trailing URL passes by default", write(ml, url_line + "\n") is None)
        check("link-only line passes", write(ml, f"[{prose}](https://example.com)\n") is None)
        check("reference definition passes", write(ml, f"[ref]: https://example.com/{'a' * 300} \"t\"\n") is None)
        check("front matter skipped", write(ml, f"---\ntitle: {prose}\n---\n\nok\n") is None)
        check("inline disable fails open", write(ml, f"<!-- markdownlint-disable MD013 -->\n{prose}\n") is None)
        check("inline line-length alias fails open", write(ml, f"<!-- markdownlint-disable-next-line line-length -->\n{prose}\n") is None)
        check("bare inline disable fails open", write(ml, f"<!-- markdownlint-disable -->\n{prose}\n") is None)
        check("unrelated inline disable still gates", denied(write(ml, f"<!-- markdownlint-disable MD033 -->\n{prose}\n")))
        check("non-Markdown file silent", write(ml, prose, name="notes.txt") is None)
        check("code block checked by default", denied(write(ml, f"```text\n{prose}\n```\n")))

        plain = repo("plain", {".markdownlint.jsonc": '// c\n{ "MD013": { "line_length": 80, "code_blocks": false, "headings": false, }, }\n'})
        check("native JSONC config found", find_config(plain / "a.md") == plain / ".markdownlint.jsonc")
        check("code block exempt when code_blocks false", write(plain, f"```text\n{prose}\n```\n") is None)
        check("tilde fence exempt too", write(plain, f"~~~\n{prose}\n~~~\n") is None)
        check("indented code exempt too", write(plain, f"Text.\n\n    {prose}\n") is None)
        check("indented list text still checked", denied(write(plain, f"- item\n\n    {prose}\n")))
        check("indented line inside a paragraph still checked", denied(write(plain, f"Text\n    {prose}\n")))
        check("heading exempt when headings false", write(plain, f"# {prose}\n") is None)
        check("setext heading exempt too", write(plain, f"{prose}\n===\n") is None)
        check("table checked when tables included", denied(write(plain, f"| a |\n| --- |\n| {prose} |\n")))
        check("default limit 80 applies", denied(write(plain, " ".join(["word"] * 20) + "\n")))

        strict = repo("strict", {".markdownlint.yaml": "MD013: {line_length: 40, strict: true}\n"})
        check("flow mapping read", (md013_options(load_config(strict / ".markdownlint.yaml")) or {}).get("strict") is True)
        check("strict flags a trailing URL", denied(write(strict, url_line + "\n")))
        stern = repo("stern", {".markdownlint.yml": "MD013:\n  line_length: 40\n  stern: true\n"})
        check("stern allows an unbroken line", write(stern, "x" * 60 + "\n") is None)
        check("stern flags a trailing URL", denied(write(stern, url_line + "\n")))
        ext = repo("ext", {".markdownlint.yml": "extends: base.yml\nMD033: false\n", "base.yml": "MD013: false\n"})
        check("extends inherits MD013 false", write(ext, prose + "\n") is None)
        off = repo("off", {".markdownlint.json": '{"MD013": false}'})
        check("MD013 false repo silent", write(off, prose + "\n") is None)
        check("repo without config silent", write(repo("none", {}), prose + "\n") is None)
        check("emoji count as two characters", violations("\U0001F600" * 41 + " x\n", {"line_length": 80}) != [])

        # Edit: applies old -> new to the current file and judges only lines it adds.
        doc = ml / "doc.md"
        doc.write_bytes(f"# Doc\r\n\r\n{prose}\r\n\r\nold\r\n".encode())

        def edit(old: str, new: str, replace_all: bool = False) -> Any:
            tool_input = {"file_path": str(doc), "old_string": old, "new_string": new, "replace_all": replace_all}
            return decide({"hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": tool_input})

        check("edit beside an existing long line passes", edit("old", "new") is None)
        r = edit("old", prose)
        check("edit adding a long line denied", denied(r) and "line 5: 271" in text(r))
        check("edit with unmatched old string silent", edit("absent", prose) is None)
        doc.write_text("a\n\na\n", encoding="utf-8")
        check("replace_all reaches every match", "line 3:" in text(edit("a", prose, replace_all=True)))
        check("replace once reaches only the first", "line 3:" not in text(edit("a", prose)))

        def multi(*edits: tuple[str, str]) -> Any:
            tool_input = {"file_path": str(doc), "edits": [{"old_string": o, "new_string": n} for o, n in edits]}
            return decide({"hook_event_name": "PreToolUse", "tool_name": "MultiEdit", "tool_input": tool_input})

        r = multi(("a", "b"), ("b", prose))
        check("MultiEdit applies edits in order and denies a long line", denied(r) and "line 1: 271" in text(r))
        check("MultiEdit within the limit passes", multi(("a", "b"), ("b", "c")) is None)
        check("MultiEdit with an unmatched edit silent", multi(("a", "b"), ("absent", prose)) is None)

        # The commit-time backstop for Markdown written by a shell or a script.
        os.environ["TECHDOCS_SHORT_FORM_GATE"] = "off"  # leave only this gate's answer
        staged_repo = base / "staged"
        staged_repo.mkdir()

        def git(*args: str) -> None:
            subprocess.run(["git", "-C", str(staged_repo), *args], check=True, capture_output=True)

        def commit_call(cwd: Path = staged_repo, command: str = "git commit -m x") -> Any:
            payload = {"tool_name": "Bash", "tool_input": {"command": command}, "session_id": "md", "cwd": str(cwd)}
            return short_form_gate.decide(payload)

        git("init", "-q")
        (staged_repo / ".markdownlint.json").write_text('{"MD013": {"line_length": 80}}', encoding="utf-8")
        (staged_repo / "docs").mkdir()
        (staged_repo / "docs" / "shell.md").write_text(f"# Shell\n\n{prose}\n", encoding="utf-8")
        check("unstaged long line not judged", commit_call() is None)
        git("add", "--", "docs/shell.md")
        r = commit_call(staged_repo / "docs")
        check("staged long line denied at commit", denied(r) and "docs/shell.md" in text(r) and "line 3: 271" in text(r))
        check("commit denial carries the guidance", "one paragraph per line" in text(r))
        os.environ.pop("TECHDOCS_SHORT_FORM_GATE", None)
        payload = {"tool_name": "Bash", "tool_input": {"command": "git commit -m x"}, "session_id": "md", "cwd": str(staged_repo)}
        r = short_form_gate.decide(payload, state_dir=base / "state")
        check("first commit denial carries both the staged lines and the checklist",
              denied(r) and "docs/shell.md" in text(r) and "Commit message" in text(r))
        os.environ["TECHDOCS_SHORT_FORM_GATE"] = "off"
        check("non-commit command skips the staged check", short_form_gate.decide(
            {"tool_name": "Bash", "tool_input": {"command": "git status"}, "cwd": str(staged_repo)}) is None)
        os.environ["TECHDOCS_MARKDOWN_LINT_GATE"] = "remind"
        check("remind mode attaches the staged finding", not denied(commit_call()) and "docs/shell.md" in text(commit_call()))
        os.environ["TECHDOCS_MARKDOWN_LINT_GATE"] = "off"
        check("off mode skips the staged check", commit_call() is None)
        os.environ.pop("TECHDOCS_MARKDOWN_LINT_GATE", None)
        (staged_repo / "docs" / "shell.md").write_text("# Shell\n\nShort.\n", encoding="utf-8")
        git("add", "--", "docs/shell.md")
        check("staged file within the limit passes", commit_call() is None)
        check("cwd outside a repository fails open", commit_call(base / "nowhere") is None)
        check("a rename is read from its old and new paths",
              _changed("R087\0old.md\0new.md\0M\0b.md\0A\0c.md\0") == [("old.md", "new.md"), ("b.md", "b.md"), ("c.md", "c.md")])

        # PreToolUse runs before the command, so what a commit records can still be in the work tree.
        # The scratch repository has no commit: every tracked file counts as new against HEAD.
        shell_md = staged_repo / "docs" / "shell.md"
        shell_md.write_text(f"# Shell\n\n{prose}\n", encoding="utf-8")  # the index keeps the short copy
        check("plain commit reads the index, not the work tree", commit_call() is None)
        for command in ("git commit -am x", "git commit --all -m x", "git commit -m x -- docs/shell.md",
                        "git commit -m x docs/shell.md", "git add docs/shell.md && git commit -m x",
                        "git add -u && git commit -m x"):
            r = commit_call(command=command)
            check(f"{command!r} checks the work-tree copy", denied(r) and "docs/shell.md" in text(r) and "line 3: 271" in text(r))
        check("commit -m value is not a pathspec", commit_call(command="git commit -m docs/shell.md") is None)
        check("commit pathspec elsewhere skips the file", commit_call(command="git commit -m x -- other.md") is None)
        shell_md.write_text("# Shell\n\nShort.\n", encoding="utf-8")
        new_md = staged_repo / "docs" / "new.md"
        new_md.write_text(f"# New\n\n{prose}\n", encoding="utf-8")  # untracked
        for command, cwd in (("git add -A && git commit -m x", staged_repo), ("git add --all; git commit -m x", staged_repo),
                             ("git add . && git commit -m x", staged_repo / "docs"),
                             ("git add docs/new.md && git commit -m x", staged_repo)):
            r = commit_call(cwd, command)
            check(f"{command!r} checks untracked files it adds", denied(r) and "docs/new.md" in text(r))
        for command in ("git commit -am x", "git add -u && git commit -m x", "git add docs/shell.md && git commit -m x"):
            check(f"{command!r} leaves untracked files out", commit_call(command=command) is None)

        # The commit's repository: the last -C, else an earlier cd, else cwd.
        git("add", "--", "docs/new.md")
        outside = base / "elsewhere"
        outside.mkdir()
        check("cwd outside the repository alone fails open", commit_call(outside) is None)
        r = commit_call(outside, f'git -C "{staged_repo}" commit -m x')
        check("git -C names the repository", denied(r) and "docs/new.md" in text(r))
        r = commit_call(outside, f'git -C "{base}" -C staged commit -m x')
        check("repeated -C resolve in turn", denied(r) and "docs/new.md" in text(r))
        r = commit_call(base, "cd staged && git commit -m x")
        check("cd before the commit names the repository, relative to cwd", denied(r) and "docs/new.md" in text(r))
        check("cd after the commit does not count", commit_call(outside, f'git commit -m x; cd "{staged_repo}"') is None)
        git("rm", "-q", "--cached", "--", "docs/new.md")
        new_md.unlink()
        os.environ.pop("TECHDOCS_SHORT_FORM_GATE", None)

        os.environ["TECHDOCS_MARKDOWN_LINT_GATE"] = "remind"
        r = write(ml, prose + "\n")
        check("remind mode attaches without denying", not denied(r) and "line 1: 271" in text(r))
        os.environ["TECHDOCS_MARKDOWN_LINT_GATE"] = "off"
        check("off mode silent", write(ml, prose + "\n") is None)
        os.environ.pop("TECHDOCS_MARKDOWN_LINT_GATE", None)

        # Findings in tool output and in the prompt.
        finding = "README.md:110:201 error MD013/line-length Line length [Expected: 200; Actual: 271]"

        def shell(event: str, response: Any, extra: dict[str, Any] | None = None) -> Any:
            payload = {"hook_event_name": event, "tool_name": "Bash", "tool_input": {"command": "git push"}, "tool_response": response}
            return decide({**payload, **(extra or {})})

        def matchers(event: str) -> list[str]:
            config = json.loads((Path(__file__).resolve().parent / "hooks.json").read_text(encoding="utf-8"))
            return [m.get("matcher", "") for m in config["hooks"][event] if any("markdown_lint_gate.py" in h["command"] for h in m["hooks"])]

        check("hooks.json routes MultiEdit to the edit gate", any(re.search(m, "MultiEdit") for m in matchers("PreToolUse")))
        job_log = "mcp__gitlab-local__get_pipeline_job_output"
        check("hooks.json routes GitLab job logs to the findings check", any(re.search(m, job_log) for m in matchers("PostToolUse")))
        r = decide({"hook_event_name": "PostToolUse", "tool_name": job_log, "tool_input": {}, "tool_response": [{"type": "text", "text": "$ lint\n" + finding}]})
        check("job-log finding attaches guidance", "one paragraph per line" in text(r))

        r = shell("PostToolUse", {"stdout": finding, "stderr": "", "interrupted": False})
        check("PostToolUse attaches MD013 guidance", out(r).get("hookEventName") == "PostToolUse" and "one paragraph per line" in text(r))
        r = shell("PostToolUseFailure", None, {"error": "Exit code 1\n" + finding})
        check("PostToolUseFailure attaches guidance", out(r).get("hookEventName") == "PostToolUseFailure" and "one paragraph per line" in text(r))
        check("clean output silent", shell("PostToolUse", {"stdout": "all good"}) is None)
        check("rule name in prose silent", shell("PostToolUse", {"stdout": "see MD013/line-length docs"}) is None)
        r = shell("PostToolUse", {"stdout": "a.md:3 MD009/no-trailing-spaces Trailing spaces"})
        check("other rule gets the generic pointer", "MD009/no-trailing-spaces" in text(r) and "one paragraph per line" not in text(r))
        r = decide({"hook_event_name": "UserPromptSubmit", "prompt": "push failed:\n" + finding})
        check("pasted finding attaches guidance", out(r).get("hookEventName") == "UserPromptSubmit" and "one paragraph per line" in text(r))
        check("plain prompt silent", decide({"hook_event_name": "UserPromptSubmit", "prompt": "hello"}) is None)
        r = decide({"hook_event_name": "UserPromptSubmit", "prompt": finding}, base / "nowhere")
        check("missing guidance still points at the skill", _SKILL in text(r))
        os.environ["TECHDOCS_MARKDOWN_LINT_GATE"] = "off"
        check("off mode silences findings", decide({"hook_event_name": "UserPromptSubmit", "prompt": finding}) is None)
        os.environ.pop("TECHDOCS_MARKDOWN_LINT_GATE", None)

    for name in failures:
        print(f"FAIL {name}")
    print(f"{len(failures)} failed" if failures else "all checks passed")
    return 1 if failures else 0


def main(argv: list[str]) -> int:
    """Answer one hook call on stdin; exit 0 whatever happens."""
    if "--self-test" in argv:
        return _self_test()
    try:
        # Bytes, because Windows would decode stdin with the ANSI code page.
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        response = decide(payload) if isinstance(payload, dict) else None
    except Exception:  # noqa: BLE001 -- a hook bug must never block an edit
        return 0
    if response:
        sys.stdout.write(json.dumps(response))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
