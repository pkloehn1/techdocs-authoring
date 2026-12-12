#!/usr/bin/env python3
"""PreToolUse and SubagentStop hook: hold the first write of each kind against its checklist.

A reminder that arrives with the tool call comes after the text is composed, so
it can only change the next write, and a paraphrase of a checklist reads as the
checklist. This hook instead denies the first write of each artifact kind in a
session, and in each subagent of it, with that artifact's skeleton and checklist
as the reason, so the draft
is checked before it ships. Later writes of the kind pass with the checklist
attached. See pkloehn1/techdocs-authoring#7.

Writes to Markdown documents and comments in source files take one of two
routes (pkloehn1/techdocs-authoring#28). A small write takes the lite route:
the checklist for its kind, once per kind. A new document, a new heading or more
added prose lines than the profile's threshold takes the full route: the denial
sends the prose to the technical-writer agent, or to the skill's Full route in
place, and at SubagentStop a result from that route that does not list each
step it ran is sent back once. Only the repository's own files are held: a
write outside a repository, to a path git ignores, or to an excluded file
passes. An Agent launch, by an agent type that can write, whose brief asks for
document work and names neither the skill nor technical-writer is denied once
per session.

The checklists and the route's steps are read from this plugin's own
references at call time and never restated here, so the gate cannot drift
from the skill. Where the repository has a profile, the gate also names the
repository's own template, commit rules or guides.

Every failure path allows the write: no checklist, no session id, unwritable
state, or any exception. Blocking without the rules that justify it would only
cost a round-trip.

Set TECHDOCS_SHORT_FORM_GATE=remind to attach the checklist without denying,
or =off to silence the hook.

Stdlib only. Self-test::

    python hooks/short_form_gate.py --self-test
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

_SKILL = "techdocs-authoring:authoring-reference"
_REFERENCES = Path(__file__).resolve().parent.parent / "skills" / "authoring-reference" / "references"
_STATE_DIR = Path(tempfile.gettempdir()) / "techdocs-authoring-gate"

# Kind -> (label, reference file, heading prefix of its section).
_SECTIONS: dict[str, tuple[str, str, str]] = {
    "commit": ("commit message", "templates-and-checklists.md", "Commit message"),
    "issue": ("issue body", "templates-and-checklists.md", "Issue body"),
    "cr": ("change-request description", "templates-and-checklists.md", "Change-request description"),
    "review": ("review comment", "templates-and-checklists.md", "Review comment"),
    "note": ("issue comment", "writing-process.md", "Short, constrained formats"),
    "comment": ("code comment", "templates-and-checklists.md", "Code comment"),
}

# Markdown documents, by their path in the repository, first match wins: (state key, label, reference file, heading).
_DOC_KINDS: tuple[tuple[re.Pattern[str], tuple[str, str, str, str]], ...] = (
    (re.compile(r"(^|/)(CLAUDE|AGENTS)\.md$|(^|/)\.claude/rules/", re.I),
     ("agent", "agent instruction file", "docs-for-humans-and-agents.md", "Authoring agent-readable docs")),
    (re.compile(r"(^|/)README[^/]*$", re.I), ("readme", "README", "templates-and-checklists.md", "README")),
    (re.compile(r"(^|/)(CHANGELOG|RELEASE[-_ ]?NOTES|RELEASES|HISTORY)[^/]*$", re.I),
     ("changelog", "changelog", "templates-and-checklists.md", "Release notes")),
    (re.compile(r"(^|/)(adr|decisions)/|(^|/)adr[-_]?\d", re.I), ("adr", "ADR", "templates-and-checklists.md", "ADR")),
    (re.compile(r"runbook", re.I), ("runbook", "runbook", "templates-and-checklists.md", "Runbook")),
    (re.compile(r"tutorial|getting[-_]started", re.I), ("tutorial", "tutorial", "templates-and-checklists.md", "Tutorial")),
    (re.compile(r"how[-_]?to", re.I), ("howto", "how-to guide", "templates-and-checklists.md", "How-to guide")),
    (re.compile(r"(^|/)reference", re.I), ("reference", "reference page", "templates-and-checklists.md", "Reference")),
)
_DOC_DEFAULT = ("doc", "Markdown document", "writing-process.md", "A pre-publish self-check")

# Source suffixes -> (a line that is a comment, a marker that starts one after code). An inline marker counts only
# where the quotes before it are balanced. shortcut: an escaped quote, an apostrophe inside a string, a multi-line
# string or a regular-expression literal can still mislead it; parse per language if that denies real writes.
_COMMENTS: tuple[tuple[frozenset[str], re.Pattern[str], re.Pattern[str]], ...] = (
    (frozenset({".py", ".sh", ".bash", ".zsh", ".ps1", ".psm1", ".rb", ".pl", ".r"}),
     re.compile(r"^\s*(?:#(?!!)|<#)"), re.compile(r"\s#\s")),
    (frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".java", ".go",
                ".rs", ".swift", ".kt", ".kts", ".scala", ".php", ".dart"}),
     re.compile(r"^\s*(?://|/\*|\*(?:\s|/|$))"), re.compile(r"\s(?://|/\*)")),
    (frozenset({".sql", ".lua", ".hs"}), re.compile(r"^\s*--"), re.compile(r"\s--\s")),
)

# A brief asks for document work when a writing verb governs a document word: up to six words before it, in the
# same clause, and not negated. A token ending in .md counts as a document word.
_DOC_ASK = re.compile(r"\b(?:write|draft|update|edit|add|create|rewrite|revise|document|restructure|expand)\b(?: \S+){0,6}? "
                      r"(?:readme|runbook|how-?to|tutorial|adr|changelog|release notes|architecture (?:page|doc|document|overview)"
                      r"|style guide|guide|documentation|docs|doc|spec|design doc|contributing|security policy|\S+\.md)(?!\S)")
_NEGATIONS = {"not", "never", "no", "don't", "dont", "without"}
_NAMED = re.compile(r"authoring-reference|technical-writer", re.IGNORECASE)
# Built-in agent types that have no Write or Edit tool.
_READ_ONLY_AGENTS = {"explore", "plan", "claude-code-guide"}
_STEP = re.compile(r"^\d+\.\s+\*\*([^*]+)\*\*", re.MULTILINE)

# GitLab MCP tool suffixes, enumerated: create_issue_link and the emoji tools
# carry no prose and must not match a pattern.
_GITLAB_TOOLS: dict[str, str] = {
    "create_issue": "issue",
    "update_issue": "issue",
    "update_issue_description_patch": "issue",
    "create_merge_request": "cr",
    "update_merge_request": "cr",
    "create_merge_request_note": "review",
    "update_merge_request_note": "review",
    "create_merge_request_thread": "review",
    "create_merge_request_discussion_note": "review",
    "update_merge_request_discussion_note": "review",
    "create_draft_note": "review",
    "update_draft_note": "review",
    "create_issue_note": "note",
    "update_issue_note": "note",
    "create_note": "note",
}

# Kind -> the repository template files that replace its skeleton.
_TEMPLATES: dict[str, tuple[str, ...]] = {
    "issue": (".gitlab/issue_templates/*.md", ".github/ISSUE_TEMPLATE/*"),
    "cr": (".gitlab/merge_request_templates/*.md", ".github/pull_request_template.md", ".github/PULL_REQUEST_TEMPLATE/*"),
}

# An update that sets none of these (labels, state, milestone) writes no prose.
_PROSE_FIELDS = ("title", "description", "body", "patch")

# Commits are often compound (`git add -- a && git commit -F m -- a`), so git is
# matched wherever a command starts: the line start, after ; & | ( { ! or a
# backtick, or after then, do or else, past wrappers (sudo, env, time, xargs,
# command, nohup) and VAR=value prefixes. A quote also starts one, so
# `bash -c 'git commit'` is gated, as `echo 'git commit'` was before this
# pattern existed; an unquoted `echo git commit` is not. git may carry a path
# and .exe, then global options such as -C "a dir" and -c k=v. The lookahead
# keeps commit-tree out.
_ARG = r"""(?:"[^"]*"|'[^']*'|[^\s"';&|]+)"""
_GIT_COMMIT = re.compile(
    r"""(?:^|[;&|({!\n`"']|\b(?:then|do|else)\s)\s*"""
    r"""(?:(?:sudo|env|time|xargs|command|nohup)(?:\s+-\S+)*\s+|\w+=\S*\s+)*"""
    r"""(?:"[^"]*[/\\]git(?:\.exe)?"|'[^']*[/\\]git(?:\.exe)?'|(?:[^\s;&|"'(){}]*[/\\])?git(?:\.exe)?)"""
    rf"""(?:\s+(?:-[Cc]\s+{_ARG}|--?[A-Za-z][\w-]*(?:={_ARG})?))*"""
    r"""\s+commit(?![\w-])"""
)
_NO_EDIT = re.compile(r"\s--no-edit\b")

_CLI_ALWAYS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bgh\s+issue\s+create\b"), "issue"),
    (re.compile(r"\bgh\s+pr\s+create\b"), "cr"),
    (re.compile(r"\bgh\s+issue\s+comment\b"), "note"),
    (re.compile(r"\bgh\s+pr\s+comment\b"), "review"),
    (re.compile(r"\bglab\s+issue\s+create\b"), "issue"),
    (re.compile(r"\bglab\s+mr\s+create\b"), "cr"),
    (re.compile(r"\bglab\s+issue\s+note\b"), "note"),
    (re.compile(r"\bglab\s+mr\s+note\b"), "review"),
)
# These subcommands also change labels, state, or a verdict with no prose, so
# they count only with a flag that carries prose.
_GH_PROSE_FLAG = re.compile(r"\s(?:-b|--body|-F|--body-file|-t|--title)(?=[\s=])")
_GLAB_PROSE_FLAG = re.compile(r"\s(?:-t|--title|-d|--description)(?=[\s=])")
_CLI_IF_PROSE: tuple[tuple[re.Pattern[str], str, re.Pattern[str]], ...] = (
    (re.compile(r"\bgh\s+issue\s+edit\b"), "issue", _GH_PROSE_FLAG),
    (re.compile(r"\bgh\s+pr\s+edit\b"), "cr", _GH_PROSE_FLAG),
    (re.compile(r"\bgh\s+pr\s+review\b"), "review", _GH_PROSE_FLAG),
    (re.compile(r"\bglab\s+issue\s+update\b"), "issue", _GLAB_PROSE_FLAG),
    (re.compile(r"\bglab\s+mr\s+update\b"), "cr", _GLAB_PROSE_FLAG),
)


def section(filename: str, heading: str, references: Path = _REFERENCES) -> str:
    """The `## <heading>...` section of *filename*, up to the next `## `, or empty."""
    try:
        lines = (references / filename).read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    out: list[str] = []
    fenced = False
    for line in lines:
        if line.startswith("```"):
            fenced = not fenced
        # The issue skeleton's `## Problem` sits inside a fence and is not a heading.
        if line.startswith("## ") and not fenced:
            if out:
                break
            if line[3:].startswith(heading):
                out.append(line)
        elif out:
            out.append(line)
    return "\n".join(out).strip()


def _command_kind(command: str) -> str:
    if _GIT_COMMIT.search(command):
        return "" if _NO_EDIT.search(command) else "commit"
    for pattern, kind in _CLI_ALWAYS:
        if pattern.search(command):
            return kind
    for pattern, kind, prose_flag in _CLI_IF_PROSE:
        if pattern.search(command) and prose_flag.search(command):
            return kind
    return ""


def artifact_kind(tool_name: str, tool_input: dict[str, Any]) -> str:
    """The short-form artifact this call writes, or empty when it writes none."""
    if tool_name in {"Bash", "PowerShell"}:
        return _command_kind(str(tool_input.get("command", "")))
    parts = tool_name.split("__")
    if len(parts) != 3 or parts[0] != "mcp" or "gitlab" not in parts[1].lower():
        return ""
    kind = _GITLAB_TOOLS.get(parts[2], "")
    if not kind or tool_input.get("dry_run"):
        return ""
    if parts[2].startswith("update_") and not any(tool_input.get(f) for f in _PROSE_FIELDS):
        return ""
    return kind


def repo_root(start: Path) -> Path | None:
    """The nearest directory from *start* upward that holds .git, or None."""
    return next((d for d in (start, *start.parents) if (d / ".git").exists()), None)


def template_sentence(name: str, headings: list[str]) -> str:
    return f"This repository's template {name} defines: {', '.join(headings)}. Use those sections, not the skeleton below."


def template_note(kind: str, cwd: str) -> str:
    """Name the headings of each issue or merge-request template in *cwd*'s repository, or empty.

    shortcut: reads the repository the session runs in, which is not always the
    one an MCP call writes to; pass the destination if that misleads in real use.
    """
    if kind not in _TEMPLATES or not cwd:
        return ""
    try:
        root = repo_root(Path(cwd))
        notes = []
        for pattern in _TEMPLATES[kind] if root else ():
            for path in sorted(root.glob(pattern)):
                headings = _headings(path.read_text(encoding="utf-8")) if path.is_file() else []
                if headings:
                    notes.append(template_sentence(path.name, headings))
        return "\n".join(notes)
    except (OSError, ValueError):
        return ""


def _session_key(payload: dict[str, Any]) -> str:
    """The session, or the subagent within it: a subagent composes its own text; agent_id is absent in the main session."""
    session, agent = str(payload.get("session_id", "")), str(payload.get("agent_id") or "")
    return f"{session}__{agent}" if session and agent else session


def _state_path(session_id: str, state_dir: Path) -> Path:
    return state_dir / (re.sub(r"[^A-Za-z0-9_-]", "_", session_id) + ".json")


def _seen(session_id: str, state_dir: Path = _STATE_DIR) -> set[str]:
    try:
        return set(json.loads(_state_path(session_id, state_dir).read_text(encoding="utf-8"))) if session_id else set()
    except (OSError, ValueError, TypeError):
        return set()


def first_of_kind(session_id: str, kind: str, state_dir: Path = _STATE_DIR) -> bool:
    """Record *kind* for *session_id*; True only when this is its first write and the record stuck."""
    if not session_id:
        return False
    path = _state_path(session_id, state_dir)
    seen = _seen(session_id, state_dir)
    if kind in seen:
        return False
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sorted(seen | {kind})), encoding="utf-8")
    except OSError:
        return False  # Without a record the retry would be denied too.
    return True


def decide(payload: dict[str, Any], references: Path = _REFERENCES, state_dir: Path = _STATE_DIR) -> dict[str, Any] | None:
    """The hook response for *payload*, or None to stay silent."""
    mode = os.environ.get("TECHDOCS_SHORT_FORM_GATE", "").strip().lower()
    tool_name, tool_input = str(payload.get("tool_name", "")), payload.get("tool_input")
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    if payload.get("hook_event_name") == "SubagentStop":
        return None if mode == "off" else _steps_check(payload, references, state_dir)
    if tool_name in {"Write", "Edit", "MultiEdit"}:
        return None if mode == "off" else _write_gate(payload, tool_name, tool_input, references, state_dir, mode)
    if tool_name == "Agent":
        return None if mode == "off" else _launch_gate(payload, tool_input, state_dir, mode)
    kind = "" if mode == "off" else artifact_kind(tool_name, tool_input)
    # Markdown written by a shell or a script reaches no edit gate; the commit is the last place to hold it.
    staged, command = "", str(tool_input.get("command", ""))
    if tool_name in {"Bash", "PowerShell"} and _GIT_COMMIT.search(command):
        staged = _staged_markdown(str(payload.get("cwd", "")), references, command)
    hold = bool(staged) and os.environ.get("TECHDOCS_MARKDOWN_LINT_GATE", "").strip().lower() != "remind"

    def respond(text: str) -> dict[str, Any]:
        text = "\n\n".join(t for t in (staged, text) if t)
        return _deny(text) if hold else _context(text)

    if not kind:
        return respond("") if staged else None
    label, filename, heading = _SECTIONS[kind]
    checklist = section(filename, heading, references)
    if not checklist:
        return respond(f"Before sending a {label}, check it against its checklist in {_SKILL}.")
    cwd = str(payload.get("cwd", ""))
    note = _profile_note(kind, cwd) or template_note(kind, cwd)
    prefix = f"{note}\n\n" if note else ""
    if mode != "remind" and first_of_kind(_session_key(payload), kind, state_dir):
        hold = True
        return respond(
            f"{prefix}First {label} this session. Check the draft line by line against this checklist "
            f"from {_SKILL}, revise every line it fails, then send the call again. Later "
            f"{label}s pass with the checklist attached.\n\n{checklist}"
        )
    return respond(f"{prefix}{label.capitalize()} checklist ({_SKILL}):\n\n{checklist}")


def full_route_steps(references: Path = _REFERENCES) -> list[str]:
    """The full route's step names, in order, from the skill's own Full route section."""
    return [m.rstrip(".") for m in _STEP.findall(section("../SKILL.md", "Full route", references))]


def _doc_kind(path: Path) -> tuple[str, str, str, str]:
    """(state key, label, reference file, heading) for a Markdown document, from its path in the repository."""
    root = repo_root(path.parent)
    rel = path.relative_to(root).as_posix() if root else path.name
    return next((kind for pattern, kind in _DOC_KINDS if pattern.search(rel)), _DOC_DEFAULT)


def _comment_lines(text: str, suffix: str) -> Counter[str]:
    style = next(((full, inline) for suffixes, full, inline in _COMMENTS if suffix in suffixes), None)
    if not style:
        return Counter()
    full, inline = style

    def balanced(prefix: str) -> bool:
        return all(prefix.count(q) % 2 == 0 for q in "'\"`")

    return Counter(line.strip() for line in text.splitlines()
                   if full.search(line) or any(balanced(line[:m.start()]) for m in inline.finditer(line)))


def _write_view(path: Path, kind: str) -> tuple[bool, int, str, str]:
    """(held, threshold, where it is set, the repository's note) from one read of the profile; any failure leaves the write alone."""
    try:
        from repo_profile import write_view

        return write_view(path, kind)
    except Exception:  # noqa: BLE001 -- a scope bug must never block a write
        return False, 10, "the plugin's default", ""


def _prose(text: str) -> tuple[Counter[str], Counter[str]]:
    """(text lines, heading lines) of Markdown, as the line-length gate classifies them."""
    from markdown_lint_gate import _classify

    lines = text.split("\n")
    pairs = list(zip(lines, _classify(lines)))
    return (Counter(line for line, kind in pairs if kind == "text" and line.strip()),
            Counter(line for line, kind in pairs if kind == "heading" and line.strip()))


def _profile_note(kind: str, cwd: str) -> str:
    """The repository profile's template, commit rules or guides for *kind*, or empty; repo_profile imports this module."""
    try:
        from repo_profile import profile_note

        return profile_note(kind, cwd)
    except Exception:  # noqa: BLE001 -- a profile bug must never block a write
        return ""


def _write_gate(payload: dict[str, Any], tool: str, tool_input: dict[str, Any], references: Path, state_dir: Path, mode: str) -> dict[str, Any] | None:
    """Hold a Markdown document or code-comment write on its route: lite inline, full by step-in."""
    from markdown_lint_gate import proposed_text

    path = Path(str(tool_input.get("file_path", "")))
    suffix, markdown = path.suffix.lower(), path.suffix.lower() in (".md", ".markdown")
    if not (markdown or any(suffix in s for s, _, _ in _COMMENTS)):
        return None
    key, label, filename, heading = _doc_kind(path) if markdown else ("comment", *_SECTIONS["comment"])
    held, threshold, source, note = _write_view(path, key)
    if not held:
        return None  # plan, memory and scratch files, fixtures, and files outside a repository are not the repository's documents
    texts = proposed_text(tool, tool_input)
    if texts is None:
        return None
    before, after = texts
    if markdown:
        (text_after, heads_after), (text_before, heads_before) = _prose(after), _prose(before)
        prose, headings = list((text_after - text_before).elements()), list((heads_after - heads_before).elements())
        if not prose and not headings:
            return None
        if "technical-writer" in str(payload.get("agent_type", "")):
            route, why = "lite", "the technical-writer agent is itself the full route"
        elif not before and not path.exists():
            route, why = "full", "it writes a new document"
        elif headings:
            route, why = "full", f"it adds the heading {headings[0].strip()!r}"
        elif len(prose) > threshold:
            route, why = "full", f"it adds {len(prose)} prose lines, over the threshold of {threshold} set in {source}"
        else:
            route, why = "lite", f"it adds {len(prose)} prose lines and no heading, within the threshold of {threshold} set in {source}"
    elif _comment_lines(after, suffix) - _comment_lines(before, suffix):
        route, why = "lite", "it adds or changes a code comment"
    else:
        return None
    checklist = section(filename, heading, references)
    if not checklist:
        return _context(f"Before writing this {label}, check it against its checklist in {_SKILL}.")
    body = f"{note}\n\n{checklist}" if note else checklist
    session = _session_key(payload)
    first = mode != "remind" and first_of_kind(session, f"{route}:{key}", state_dir)
    if route == "full" and first:
        first_of_kind(session, f"lite:{key}", state_dir)  # the denial carries the checklist too
    if not first:
        return _context(f"{route.capitalize()} route for this {label}: {why}. Checklist ({_SKILL}):\n\n{body}")
    if route == "lite":
        return _deny(f"Lite route for this {label}: {why}. First {label} write this session. Check the draft line by line "
                     f"against this checklist from {_SKILL}, revise every line it fails, then send the call again. Later "
                     f"{label} writes pass with the checklist attached.\n\n{body}")
    steps = ", ".join(full_route_steps(references)) or "the steps in SKILL.md"
    return _deny(f"Full route for this {label}: {why}. Hand the prose to the technical-writer agent. A subagent, which cannot "
                 f"launch one, runs the full route from {_SKILL} (SKILL.md, Full route) in place and keeps its code work: {steps}. "
                 f"Either way the result ends with a 'Steps run:' line per step. Then send the call again.\n\n{body}")


def _asks_for_docs(brief: str) -> bool:
    """Whether a writing verb governs a document word in some clause of *brief*, not negated."""
    # A clause ends at punctuation followed by a space or the end, so the dot in a file name does not end one.
    for clause in re.split(r"[.;:!?]+(?=\s|$)|\n", brief.lower()):
        words = " ".join(re.findall(r"[a-z0-9'./_-]*[a-z0-9]", clause))
        for m in _DOC_ASK.finditer(words):
            if not _NEGATIONS & set(words[:m.start()].split()[-3:]):
                return True
    return False


def _cannot_write(agent_type: str, cwd: str) -> bool:
    """Whether the agent type has no Write or Edit tool: a built-in reader, or a definition whose tools leave both out."""
    name = agent_type.rsplit(":", 1)[-1]
    if name.lower() in _READ_ONLY_AGENTS:
        return True
    root = repo_root(Path(cwd)) if cwd else None
    for folder in ([root / ".claude" / "agents"] if root else []) + [Path.home() / ".claude" / "agents"]:
        try:
            text = (folder / f"{name}.md").read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        front = text.split("---", 2)[1] if text.startswith("---") and text.count("---") >= 2 else ""
        tools = re.search(r"^tools:(.*(?:\n[ \t]+-.*)*)", front, re.MULTILINE)
        # No tools line means the agent inherits every tool; `*` means every tool only as a whole entry, not inside Bash(git:*).
        entries = [e.strip(" \t-[]'\"") for e in re.split(r"[,\n]", tools[1])] if tools else []
        return bool(tools) and not any(e == "*" or e.split("(")[0] in ("Write", "Edit", "MultiEdit", "NotebookEdit") for e in entries)
    return False


def _launch_gate(payload: dict[str, Any], tool_input: dict[str, Any], state_dir: Path, mode: str) -> dict[str, Any] | None:
    """Answer, once per session, a launch whose brief asks for document work and names neither the skill nor technical-writer."""
    brief = " ".join(str(tool_input.get(k, "")) for k in ("description", "prompt"))
    agent_type = str(tool_input.get("subagent_type", ""))
    if _NAMED.search(f"{brief} {agent_type}") or not _asks_for_docs(brief) or _cannot_write(agent_type, str(payload.get("cwd", ""))):
        return None
    reason = (f"This brief asks for document work and names neither the {_SKILL} skill nor the technical-writer agent, so the "
              "subagent would write without the plugin. Launch technical-writer for the prose, or name the skill in the brief. "
              "A unit that pairs a document with the tests that enforce it stays in one general agent: name the skill, and "
              "that agent takes the full route for the prose and keeps the code work.")
    first = mode != "remind" and first_of_kind(_session_key(payload), "launch", state_dir)
    return _deny(reason) if first else _context(reason)


def _steps_check(payload: dict[str, Any], references: Path, state_dir: Path) -> dict[str, Any] | None:
    """Send back, once, a full-route result that does not list each step that ran."""
    if payload.get("stop_hook_active"):
        return None
    seen = _seen(_session_key(payload), state_dir)
    wrote = "technical-writer" in str(payload.get("agent_type", "")) and any(k.startswith(("lite:", "full:")) and k != "lite:comment" for k in seen)
    if not wrote and not any(k.startswith("full:") for k in seen):
        return None
    steps = full_route_steps(references)
    message = str(payload.get("last_assistant_message") or "")
    if not steps or not message:
        return None
    tail = message.lower().rpartition("steps run")[2] if "steps run" in message.lower() else ""
    missing = [s for s in steps if not re.search(rf"^\s*[-*]\s*{re.escape(s.lower())}\b", tail, re.MULTILINE)]
    if not missing:
        return None
    block = "\n".join(f"- {s}: <what it did, or why it was skipped>" for s in steps)
    return {"decision": "block", "reason": f"This result took the full route but does not list each step that ran; missing: "
                                           f"{', '.join(missing)}. End it with:\n\nSteps run:\n{block}"}


def _staged_markdown(cwd: str, references: Path, command: str) -> str:
    """The Markdown gate's finding on what *command* commits, or empty; it imports this module, so it loads late."""
    try:
        from markdown_lint_gate import staged_findings

        return staged_findings(cwd, references, command)
    except Exception:  # noqa: BLE001 -- a backstop bug must never block a commit
        return ""


def _context(text: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}}


def _deny(reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def _headings(body: str) -> list[str]:
    """The `## ` headings of *body* outside code fences, in order."""
    out, fenced = [], False
    for line in body.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        elif line.startswith("## ") and not fenced:
            out.append(line[3:].strip())
    return out


def _self_test() -> int:
    """Run the built-in cases against scratch state; non-zero on any failure."""
    failures: list[str] = []

    def check(name: str, ok: bool) -> None:
        if not ok:
            failures.append(name)

    def denied(r: Any) -> bool:
        return bool(r) and r["hookSpecificOutput"].get("permissionDecision") == "deny"

    def text(r: Any) -> str:
        out = r["hookSpecificOutput"] if r else {}
        return out.get("permissionDecisionReason", "") + out.get("additionalContext", "")

    # The live references: a renamed heading must fail here, not silently fail open.
    for kind, (_, filename, heading) in _SECTIONS.items():
        body = section(filename, heading)
        check(f"live section for {kind} found", body.startswith(f"## {heading}"))
        check(f"live section for {kind} holds one heading", len(_headings(body)) == 1)
    check("issue section reaches past its fenced skeleton", "Checklist:" in section("templates-and-checklists.md", "Issue body"))

    os.environ.pop("TECHDOCS_SHORT_FORM_GATE", None)
    with tempfile.TemporaryDirectory() as scratch:
        state = Path(scratch) / "state"

        def run(tool: str, tool_input: dict[str, Any], session: str = "s1", refs: Path = _REFERENCES, agent: str = "") -> Any:
            payload = {"tool_name": tool, "tool_input": tool_input, "session_id": session}
            return decide({**payload, "agent_id": agent} if agent else payload, refs, state)

        commit = {"command": "git add -- a.md && git commit -F m.txt -- a.md"}
        first = run("Bash", commit)
        check("first commit denied", denied(first))
        check("denial carries the commit checklist", "Says in the body what the diff cannot show" in text(first))
        check("commit denial asks for evidence", "States only what was run or read" in text(first))
        second = run("Bash", commit)
        check("second commit passes with the checklist", not denied(second) and "why the change exists" in text(second))
        check("another session is gated separately", denied(run("Bash", commit, session="s2")))
        check("a subagent is gated separately from its parent", denied(run("Bash", commit, agent="a1")))
        check("the same subagent's retry passes", not denied(run("Bash", commit, agent="a1")))
        sub = run("Bash", commit, session="s4", agent="a2")
        check("main session unaffected by a subagent's denial", denied(sub) and denied(run("Bash", commit, session="s4")))
        check("PowerShell commit gated", denied(run("PowerShell", {"command": "git -C repo commit -m x"}, session="s3")))
        check("git add alone silent", run("Bash", {"command": "git add -- a.md"}) is None)
        check("commit-tree silent", run("Bash", {"command": "git commit-tree HEAD^{tree}"}) is None)
        check("commit --no-edit silent", run("Bash", {"command": "git commit --amend --no-edit"}) is None)
        check("commitment in prose silent", run("Bash", {"command": "echo 'git commitment'"}) is None)
        check("git -C path commit gated", denied(run("Bash", {"command": "git -C path commit -m x"}, session="s5")))
        check("git commit after && gated", denied(run("Bash", {"command": "cd repo && git commit -m x"}, session="s6")))
        for command in (
            "if true; then git commit -m x; fi",
            "for f in a; do git commit -m x; done",
            "git diff --quiet || git commit -m x",
            "sudo git commit -m x",
            "sudo -E git commit -m x",
            "git.exe commit -m x",
            "time git commit -m x",
            "env X=1 git commit -m x",
            "X=1 Y=2 git commit -m x",
            "ls | xargs git commit -m x",
            "{ git commit -m x; }",
            "(git commit -m x)",
            "! git commit -m x",
            "command git commit -m x",
            "nohup git commit -m x",
            "/usr/bin/git commit -m x",
            "C:\\Git\\cmd\\git.exe commit -m x",
            '& "C:/Program Files/Git/cmd/git.exe" commit -m x',
            'git -C "C:/My Repo" commit -m x',
            "git -C 'a dir' -c user.name=x commit -m x",
            "git --no-pager commit -m x",
            "echo `git commit -m x`",
            "a\ngit commit -m x",
            "bash -c 'git commit -m x'",
            "echo 'git commit' > notes.txt",  # quoted text matched on main too; kept for parity
        ):
            check(f"{command!r} is a commit", _command_kind(command) == "commit")
        for command in (
            "git commit-tree HEAD^{tree}",
            "echo 'git commitment'",
            "echo git commit",
            "legit commit",
            "gitk commit",
            "git log --grep commit",
            "git show commit",
            "mygit.exe commit",
        ):
            check(f"{command!r} is not a commit", _command_kind(command) == "")

        for i, (command, kind) in enumerate((
            ("glab issue create -t t -d d", "Opens with the problem"),
            ("glab mr create --fill", "Names what reviewers must check"),
            ("glab issue note 3 -m x", "bottom line, then impact"),
            ("glab mr note 3 -m x", "Marks itself blocking or optional"),
            ("glab issue update 3 -d x", "Opens with the problem"),
            ("glab issue update 3 --title x", "Opens with the problem"),
            ("glab mr update 3 -t x", "Names what reviewers must check"),
            ("glab mr update 3 --description=x", "Names what reviewers must check"),
        )):
            r = run("Bash", {"command": command}, session=f"glab{i}")
            check(f"{command} gated", denied(r) and kind in text(r))
        check("glab mr update with labels only silent", run("Bash", {"command": "glab mr update 3 --label x"}) is None)

        check("gh pr create gated", denied(run("Bash", {"command": "gh pr create --fill"}, session="gh")))
        check("gh issue create gated", denied(run("Bash", {"command": "gh issue create -t t -b b"}, session="gh")))
        check("gh pr edit with labels only silent", run("Bash", {"command": "gh pr edit 3 --add-label x"}) is None)
        check("gh pr review approve silent", run("Bash", {"command": "gh pr review 3 --approve"}) is None)
        check("gh pr review with body gated", denied(run("Bash", {"command": "gh pr review 3 --request-changes --body x"}, session="gh")))

        gl = "mcp__gitlab-local__"
        check("first issue body denied", denied(run(gl + "create_issue", {"title": "t", "description": "d"})))
        check("issue checklist attached later", "Opens with the problem" in text(run(gl + "update_issue", {"description": "d"})))
        check("state-only issue update silent", run(gl + "update_issue", {"state_event": "close"}) is None)
        check("milestone-only issue update silent", run(gl + "update_issue", {"milestone_id": "30"}) is None)
        check("description patch is prose", "Opens with the problem" in text(run(gl + "update_issue_description_patch", {"patch": "p"})))
        check("dry-run patch silent", run(gl + "update_issue_description_patch", {"patch": "p", "dry_run": True}) is None)
        cr = run(gl + "create_merge_request", {"title": "t", "description": "d"})
        check("first MR denied with the change-request checklist", denied(cr) and "Names what reviewers must check" in text(cr))
        check("labels-only MR update silent", run(gl + "update_merge_request", {"labels": ["a"]}) is None)
        thread = run(gl + "create_merge_request_thread", {"body": "b"})
        check("MR thread uses the review checklist", denied(thread) and "Marks itself blocking or optional" in text(thread))
        note = run(gl + "create_issue_note", {"body": "b"})
        check("issue note uses the short-format section", denied(note) and "bottom line, then impact" in text(note))
        check("short-format section stops at the next heading", "The editing pass" not in text(note))
        check("other server's create_issue silent", run("mcp__jira__create_issue", {"title": "t"}) is None)
        check("prose-free GitLab tool silent", run(gl + "create_issue_link", {"target": "x"}) is None)
        check("read tool silent", run(gl + "get_issue", {}) is None)

        repo = Path(scratch) / "repo"
        (repo / ".git").mkdir(parents=True)
        (repo / "src").mkdir()
        (repo / ".gitlab" / "issue_templates").mkdir(parents=True)
        (repo / ".gitlab" / "issue_templates" / "Bug.md").write_text(
            "## Summary\n\n```text\n## Not a heading\n```\n\n## Steps to reproduce\n", encoding="utf-8"
        )
        (repo / ".github").mkdir()
        (repo / ".github" / "pull_request_template.md").write_text("## What\n## Why\n", encoding="utf-8")

        def in_repo(tool: str, tool_input: dict[str, Any], session: str) -> Any:
            return decide({"tool_name": tool, "tool_input": tool_input, "session_id": session, "cwd": str(repo / "src")}, _REFERENCES, state)

        r = in_repo(gl + "create_issue", {"title": "t", "description": "d"}, "tpl")
        check("issue denial names the repository's template headings",
              denied(r) and "template Bug.md defines: Summary, Steps to reproduce. Use those sections" in text(r))
        check("template note comes before the skeleton", 0 <= text(r).find("Bug.md") < text(r).find("## Problem"))
        r = in_repo("Bash", {"command": "gh pr create --fill"}, "tpl")
        check("change-request denial names the PR template", denied(r) and "pull_request_template.md defines: What, Why." in text(r))
        check("commit gets no template note", "defines:" not in text(in_repo("Bash", commit, "tpl")))
        check("no template, no note", "defines:" not in text(run(gl + "create_issue", {"title": "t"}, session="tpl2")))

        missing = run("Bash", commit, session="s9", refs=Path(scratch) / "nowhere")
        check("missing checklist never denies", not denied(missing) and _SKILL in text(missing))
        check("no session id never denies", not denied(run("Bash", commit, session="")))
        blocked = Path(scratch) / "file"
        blocked.write_text("", encoding="utf-8")
        check("unwritable state never denies", not first_of_kind("s10", "commit", blocked))

        # Document and comment writes, and the routes they take, in real repositories so git can say what it ignores.
        import subprocess

        def git_repo(path: Path, files: dict[str, str]) -> Path:
            path.mkdir(parents=True)
            subprocess.run(["git", "-C", str(path), "init", "-q"], check=True, capture_output=True)
            for rel, body in files.items():
                (path / rel).parent.mkdir(parents=True, exist_ok=True)
                (path / rel).write_text(body, encoding="utf-8")
            subprocess.run(["git", "-C", str(path), "add", "--", *files], check=True, capture_output=True)
            return path

        docs = git_repo(Path(scratch) / "docs-repo", {
            "README.md": "# Tool\n\nWhat it does.\n", ".gitignore": "tmp/\n",
            ".claude/agents/reader.md": "---\nname: reader\ndescription: Reads.\ntools: Read, Grep, Glob\n---\nRead only.\n",
            ".claude/agents/gitter.md": "---\nname: gitter\ndescription: Reads git.\ntools: Read, Grep, Bash(git:*)\n---\nGit only.\n",
            ".claude/agents/anything.md": "---\nname: anything\ndescription: All tools.\ntools: Read, *\n---\nAll.\n",
        })
        readme = docs / "README.md"

        def write_call(tool_input: dict[str, Any], session: str, tool: str = "Write", **extra: str) -> Any:
            payload = {"tool_name": tool, "tool_input": tool_input, "session_id": session, "cwd": str(docs), **extra}
            return decide(payload, _REFERENCES, state)

        def fresh(path: Path, body: str = "# Notes\n\nA new document with prose.\n") -> dict[str, str]:
            path.parent.mkdir(parents=True, exist_ok=True)
            return {"file_path": str(path), "content": body}

        loose = Path(scratch) / "no-repo" / "plan.md"
        check("a Markdown plan file outside any repository is silent", write_call(fresh(loose), "r1") is None)
        check("a Markdown file git ignores is silent", write_call(fresh(docs / "tmp" / "scratch.md"), "r1") is None)
        check("a fixture Markdown file is silent", write_call(fresh(docs / "tests" / "fixtures" / "sample.md"), "r1") is None)
        (docs / ".techdocs-profile.json").write_text(json.dumps({"version": 1, "level": "open-source", "exclude": ["archive/**"]}), encoding="utf-8")
        check("a Markdown file the profile excludes is silent", write_call(fresh(docs / "archive" / "old.md"), "r1") is None)
        (docs / ".techdocs-profile.json").unlink()
        check("a comment in a source file git ignores is silent",
              write_call(fresh(docs / "tmp" / "probe.py", "# A scratch note.\nx = 1\n"), "r1") is None)
        write_call(fresh(docs / "tmp" / "brief.md"), "r2", agent_id="scratcher")
        check("a subagent that wrote only ignored scratch is not held at its stop", decide(
            {"hook_event_name": "SubagentStop", "session_id": "r2", "agent_id": "scratcher", "agent_type": "general-purpose",
             "last_assistant_message": "Done."}, _REFERENCES, state) is None)
        check("every document kind's heading is a live section",
              all(section(f, h) for _, (_, _, f, h) in _DOC_KINDS) and section(_DOC_DEFAULT[2], _DOC_DEFAULT[3]))

        for suffix, line in ((".ts", "const files = glob('src/**/*.ts');"), (".c", "*p = 1;"), (".py", "x = 'a # b'"),
                             (".js", 'const url = "https://example.com";')):
            target = docs / f"probe{suffix}"
            target.write_text("start\n", encoding="utf-8")
            edit = {"file_path": str(target), "old_string": "start", "new_string": f"start\n{line}"}
            check(f"{line!r} in {suffix} is not a comment", write_call(edit, f"fp{suffix}", tool="Edit") is None)
        target = docs / "probe.py"
        inline = {"file_path": str(target), "old_string": "start", "new_string": "start\nx = 1  # The caller reads 1 as success."}
        check("an inline comment after code is still a comment", denied(write_call(inline, "fp-inline", tool="Edit")))

        section_write = {"file_path": str(readme), "content": "# Tool\n\nWhat it does.\n\n## Usage\n\nRun the tool with one argument.\n"}
        r = write_call(section_write, "w1")
        check("a Write adding a prose section is denied with the README checklist", denied(r) and "Prerequisites are explicit" in text(r))
        check("the same Write passes on retry", not denied(write_call(section_write, "w1")))
        r = write_call(section_write, "w1", agent_id="sub1")
        check("a subagent's same Write is denied once for that subagent", denied(r) and "Prerequisites are explicit" in text(r))
        check("the subagent's retry passes", not denied(write_call(section_write, "w1", agent_id="sub1")))

        source = docs / "tool.py"
        source.write_text("def run():\n    return 1\n", encoding="utf-8")
        comment_edit = {"file_path": str(source), "old_string": "    return 1", "new_string": "    # The caller reads 1 as success.\n    return 1"}
        r = write_call(comment_edit, "c1", tool="Edit")
        check("an Edit adding a source comment is denied with the code-comment checklist",
              denied(r) and "A paraphrase of the code is deleted" in text(r))
        check("the comment Edit passes on retry", not denied(write_call(comment_edit, "c1", tool="Edit")))
        plain_edit = {"file_path": str(source), "old_string": "return 1", "new_string": "return 2"}
        check("an Edit that adds no comment is silent", write_call(plain_edit, "c2", tool="Edit") is None)

        small = {"file_path": str(readme), "old_string": "What it does.", "new_string": "What it does.\nIt reads one file.\nIt writes one report."}
        r = write_call(small, "t1", tool="Edit")
        check("a write below the threshold takes the lite route", denied(r) and "Lite route" in text(r) and "technical-writer" not in text(r))
        big = {"file_path": str(readme), "old_string": "What it does.", "new_string": "\n".join(f"Line {i} of the new text." for i in range(12))}
        r = write_call(big, "t2", tool="Edit")
        check("a write above the threshold is told to take the full route", denied(r) and "Full route" in text(r) and "technical-writer" in text(r))
        profile_file = docs / ".techdocs-profile.json"
        profile_file.write_text(json.dumps({"version": 1, "level": "open-source", "route_threshold": 1}), encoding="utf-8")
        r = write_call(small, "t3", tool="Edit")
        check("the threshold is read from the repository profile", "Full route" in text(r) and ".techdocs-profile.json" in text(r))
        profile_file.write_text(json.dumps({"version": 1, "level": "open-source", "route_threshold": 50}), encoding="utf-8")
        r = write_call(big, "t4", tool="Edit")
        check("a profile threshold above the default is refused and the default applies",
              denied(r) and "Full route" in text(r) and "only lower" in text(r))
        profile_file.write_text(json.dumps({"version": 1, "level": "open-source", "route_threshold": 50, "exclude": ["archive/**"],
                                            "guides": [{"path": "README.md", "group": "govern", "topic": "x"}]}), encoding="utf-8")
        r = write_call(big, "t5", tool="Edit")
        check("a refused field leaves the rest of the profile in force: its guides",
              "This repository's guides: README.md" in text(r) and "only lower" in text(r))
        check("a refused field leaves the rest of the profile in force: its exclusions",
              write_call(fresh(docs / "archive" / "kept.md"), "t5") is None)
        profile_file.unlink()
        r = write_call(section_write, "tw", agent_id="w", agent_type="techdocs-authoring:technical-writer")
        check("technical-writer's own write takes the lite route", denied(r) and "Lite route" in text(r) and "Full route" not in text(r))

        steps = full_route_steps()
        check("the live Full route section lists six steps", len(steps) == 6)
        stop = {"hook_event_name": "SubagentStop", "session_id": "w1", "agent_id": "sub1", "agent_type": "general-purpose"}
        r = decide({**stop, "last_assistant_message": "Done."}, _REFERENCES, state)
        check("a full-route result without its steps is sent back naming each",
              bool(r) and r.get("decision") == "block" and all(s in r.get("reason", "") for s in steps))
        listed = "Done.\n\nSteps run:\n" + "\n".join(f"- {s}: ran" for s in steps)
        check("a full-route result that lists each step passes", decide({**stop, "last_assistant_message": listed}, _REFERENCES, state) is None)
        check("a subagent that took no full route is not checked",
              decide({**stop, "agent_id": "other", "last_assistant_message": "Done."}, _REFERENCES, state) is None)
        writer_stop = {**stop, "session_id": "tw", "agent_id": "w", "agent_type": "techdocs-authoring:technical-writer"}
        r = decide({**writer_stop, "last_assistant_message": "Done."}, _REFERENCES, state)
        check("technical-writer that wrote a document is held to the steps", bool(r) and r.get("decision") == "block")
        check("technical-writer that wrote nothing is not checked",
              decide({**writer_stop, "agent_id": "w2", "last_assistant_message": "Review done."}, _REFERENCES, state) is None)

        def launch(tool_input: dict[str, Any], session: str) -> Any:
            return decide({"tool_name": "Agent", "tool_input": tool_input, "session_id": session, "cwd": str(docs)}, _REFERENCES, state)

        brief = {"description": "Draft runbook", "prompt": "Write the deployment runbook for the service.", "subagent_type": "general-purpose"}
        r = launch(brief, "ag")
        check("a document brief naming neither the skill nor technical-writer is denied", denied(r) and "technical-writer" in text(r))
        r = launch(brief, "ag")
        check("the launch gate denies once per session, then reminds", not denied(r) and "technical-writer" in text(r))
        for i, ask in enumerate(("Update the README install section.", "Draft a style guide for shell scripts.",
                                 "Write the architecture page for the parser.")):
            check(f"{ask!r} is document work", denied(launch({"prompt": ask, "subagent_type": "general-purpose"}, f"ask{i}")))
        named = {**brief, "prompt": brief["prompt"] + " Use the techdocs-authoring:authoring-reference skill."}
        check("a launch that names the skill passes", launch(named, "ag2") is None)
        check("a launch of technical-writer passes", launch({**brief, "subagent_type": "techdocs-authoring:technical-writer"}, "ag2") is None)
        for i, ask in enumerate(("Fix the parser bug in tool.py.", "Add a unit test for the parser; the docs say it returns None.",
                                 "Find where the README is generated and how to update it.",
                                 "Review the diff. Do not write anything. Check the README for drift.",
                                 "Fix the bug described in the guide at docs/x.md and add a test.",
                                 "Do not update the README.")):
            for agent in ("Explore", "general-purpose"):
                check(f"{ask!r} for {agent} is not document work", launch({"prompt": ask, "subagent_type": agent}, f"neg{i}{agent}") is None)
        for agent in ("Explore", "Plan", "claude-code-guide", "reader", "gitter"):
            check(f"{agent}, which cannot write, is exempt", launch({**brief, "subagent_type": agent}, f"ro-{agent}") is None)
        check("an agent whose tools hold a whole '*' entry can write", denied(launch({**brief, "subagent_type": "anything"}, "ro-anything")))
        for i, ask in enumerate(("Document how the deploy works in the README.", "Add a section to the architecture overview about caching.",
                                 "Write a design doc for the cache layer.", "Write a spec for the importer in docs/importer.md.",
                                 "Create CONTRIBUTING.md and SECURITY.md for the project.", "Expand the getting started tutorial.")):
            check(f"{ask!r} is document work", denied(launch({"prompt": ask, "subagent_type": "general-purpose"}, f"pos{i}")))
        check("a document word in another clause stays unheld, as the README states",
              launch({"prompt": "The README is out of date. Rewrite it.", "subagent_type": "general-purpose"}, "limit") is None)

        # The repository profile, where one exists, names the repository's own template and guides.
        profiled = git_repo(Path(scratch) / "profiled", {
            "docs/python-style-guide.md": "# Python\n", ".github/ISSUE_TEMPLATE/feature.md": "## Goal\n## Acceptance\n"})
        (profiled / ".techdocs-profile.json").write_text(json.dumps({
            "version": 1, "level": "open-source",
            "inputs": [{"input": "issue template", "path": ".github/ISSUE_TEMPLATE/feature.md", "headings": ["Goal", "Acceptance"]}],
            "guides": [{"path": "docs/python-style-guide.md", "group": "govern", "topic": "python"}],
        }), encoding="utf-8")
        r = decide({"tool_name": gl + "create_issue", "tool_input": {"title": "t"}, "session_id": "pt", "cwd": str(profiled)}, _REFERENCES, state)
        check("the issue gate names the profile's issue template sections", denied(r) and "feature.md defines: Goal, Acceptance" in text(r))
        (profiled / "notes.md").write_text("# Notes\n", encoding="utf-8")
        r = decide({"tool_name": "Write", "tool_input": {"file_path": str(profiled / "notes.md"), "content": "# Notes\n\nOne line.\n"},
                    "session_id": "pt", "cwd": str(profiled)}, _REFERENCES, state)
        check("a document gate cites the profile's guides and the precedence",
              "docs/python-style-guide.md" in text(r) and "repository's rule wins" in text(r))

        config = json.loads((Path(__file__).resolve().parent / "hooks.json").read_text(encoding="utf-8"))

        def routed(event: str, tool: str = "") -> bool:
            return any("short_form_gate.py" in h["command"] and re.search(m.get("matcher", ""), tool)
                       for m in config["hooks"].get(event, []) for h in m["hooks"])

        check("hooks.json routes Write, Edit, MultiEdit and Agent here, and no Task tool",
              all(routed("PreToolUse", t) for t in ("Write", "Edit", "MultiEdit", "Agent")) and not routed("PreToolUse", "Task"))
        check("hooks.json routes SubagentStop here", routed("SubagentStop"))

        os.environ["TECHDOCS_SHORT_FORM_GATE"] = "remind"
        reminded = run("Bash", commit, session="s11")
        check("remind mode attaches without denying", not denied(reminded) and "why the change exists" in text(reminded))
        os.environ["TECHDOCS_SHORT_FORM_GATE"] = "off"
        check("off mode silent", run("Bash", commit, session="s12") is None)
        os.environ.pop("TECHDOCS_SHORT_FORM_GATE", None)

    for name in failures:
        print(f"FAIL {name}")
    print(f"{len(failures)} failed" if failures else "all checks passed")
    return 1 if failures else 0


def main(argv: list[str]) -> int:
    """Answer one PreToolUse or SubagentStop call on stdin; exit 0 whatever happens."""
    if "--self-test" in argv:
        return _self_test()
    try:
        # Bytes, because Windows would decode stdin with the ANSI code page.
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        response = decide(payload) if isinstance(payload, dict) else None
    except Exception:  # noqa: BLE001 -- a hook bug must never block a write
        return 0
    if response:
        sys.stdout.write(json.dumps(response))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
