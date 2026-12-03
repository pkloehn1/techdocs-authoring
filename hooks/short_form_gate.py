#!/usr/bin/env python3
"""PreToolUse hook: hold the first short-form write of a session against its checklist.

A reminder that arrives with the tool call comes after the text is composed, so
it can only change the next write, and a paraphrase of a checklist reads as the
checklist. This hook instead denies the first write of each artifact kind in a
session, and in each subagent of it, with that artifact's skeleton and checklist
as the reason, so the draft
is checked before it ships. Later writes of the kind pass with the checklist
attached. See pkloehn1/techdocs-authoring#7.

The checklists are read from this plugin's own references at call time and
never restated here, so the gate cannot drift from the skill.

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
}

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


def template_note(kind: str, cwd: str) -> str:
    """Name the headings of each issue or merge-request template in *cwd*'s repository, or empty.

    shortcut: reads the repository the session runs in, which is not always the
    one an MCP call writes to; pass the destination if that misleads in real use.
    """
    if kind not in _TEMPLATES or not cwd:
        return ""
    try:
        start = Path(cwd)
        root = next((d for d in (start, *start.parents) if (d / ".git").exists()), None)
        notes = []
        for pattern in _TEMPLATES[kind] if root else ():
            for path in sorted(root.glob(pattern)):
                headings = _headings(path.read_text(encoding="utf-8")) if path.is_file() else []
                if headings:
                    notes.append(
                        f"This repository's template {path.name} defines: {', '.join(headings)}. "
                        "Use those sections, not the skeleton below."
                    )
        return "\n".join(notes)
    except (OSError, ValueError):
        return ""


def first_of_kind(session_id: str, kind: str, state_dir: Path = _STATE_DIR) -> bool:
    """Record *kind* for *session_id*; True only when this is its first write and the record stuck."""
    if not session_id:
        return False
    path = state_dir / (re.sub(r"[^A-Za-z0-9_-]", "_", session_id) + ".json")
    try:
        seen = set(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        seen = set()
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
    note = template_note(kind, str(payload.get("cwd", "")))
    prefix = f"{note}\n\n" if note else ""
    # A subagent composes its own text, so it gets its own first write; agent_id is absent in the main session.
    session, agent = str(payload.get("session_id", "")), str(payload.get("agent_id") or "")
    if mode != "remind" and first_of_kind(f"{session}__{agent}" if session and agent else session, kind, state_dir):
        hold = True
        return respond(
            f"{prefix}First {label} this session. Check the draft line by line against this checklist "
            f"from {_SKILL}, revise every line it fails, then send the call again. Later "
            f"{label}s pass with the checklist attached.\n\n{checklist}"
        )
    return respond(f"{prefix}{label.capitalize()} checklist ({_SKILL}):\n\n{checklist}")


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
    """Answer one PreToolUse call on stdin; exit 0 whatever happens."""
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
