#!/usr/bin/env python3
"""The repository's documentation profile, and the audit that reads it.

The plugin's default guidance applies everywhere; the profile tells the gates,
the skill and the technical-writer agent which of a repository's files are its
own rules, how much documentation it owes, and what is not documentation at
all. See pkloehn1/techdocs-authoring#29.

Run by the plugin's commands, from the repository::

    repo_profile.py init [--level L] [--group-level GROUP=L] [--exclude GLOB] [--shared NAME=SOURCE]
    repo_profile.py init-confirm
    repo_profile.py audit guides | scan | record FILE | report

With no arguments it answers a SessionStart or SubagentStart hook on stdin
with the profile's guides and the precedence rule, and stays silent without
a profile or on any failure.

The profile is built from tracked files only and copies no guide text. The
audit's classification (steps 2 to 5) is the model's: this module scopes,
splits sections, hashes them, keeps the analysis, checks what can be checked
without reading for meaning, and renders the report from the kept analysis.

Stdlib only. Self-test::

    python hooks/repo_profile.py --self-test
"""

from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import re
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from markdown_lint_gate import _MEGALINTER_CONFIGS, _NATIVE_CONFIGS, find_config, load_config
from short_form_gate import _STATE_DIR, _TEMPLATES, _headings, section

PROFILE = ".techdocs-profile.json"
AUDIT_DIR = ".techdocs-audit"
ARTIFACT = f"{AUDIT_DIR}/analysis.json"
_PLUGIN = Path(__file__).resolve().parent.parent
DEFAULT_ROUTE_THRESHOLD = 10
PRECEDENCE = "Precedence: the repository's rule wins; the plugin's default fills only what the repository leaves open."

# Lowest rigor first. Organization and regulated are the design's extension point and are not built.
LEVELS = ("private-single-operator", "shared-single-operator", "open-source")
GROUPS = ("orient", "design", "operate", "record", "assure", "govern", "plan", "history", "agent")
MODES = ("tutorial", "how-to", "reference", "explanation", "none")
# Smallest change first: the work list's order.
DISPOSITIONS = ("keep", "correct", "replace with a link", "delete", "move", "merge", "split", "write")
FINDING_TYPES = ("overlap", "overstep", "gap", "excess", "mixed", "duplicate", "incorrect")

# (lowest level that requires it, group, kind, files that satisfy it at the root, source).
_REQUIRED: tuple[tuple[int, str, str, tuple[str, ...], str], ...] = (
    (0, "orient", "root README", ("README*",), "Standard Readme"),
    (1, "govern", "licence", ("LICENSE*", "LICENCE*", "COPYING*"), "OpenSSF Scorecard License check"),
    (2, "govern", "contribution guide", ("CONTRIBUTING*", ".github/CONTRIBUTING*", "docs/CONTRIBUTING*"), "GitHub community health files"),
    (2, "assure", "security policy", ("SECURITY*", ".github/SECURITY*", "docs/SECURITY*"), "OpenSSF Scorecard Security-Policy check"),
    (2, "history", "changelog", ("CHANGELOG*", "RELEASES*", "RELEASE-NOTES*", "HISTORY*"), "Keep a Changelog"),
)

# Built-in exclusions: Markdown that is data, not documentation. A pattern without / matches the file name at any depth.
_EXCLUDE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("test fixture", ("**/fixtures/**", "**/__fixtures__/**", "**/testdata/**", "**/evals/files/**", "*.old.md", "*.new.md")),
    ("generated report", ("**/generated/**", "**/reports/**")),
    ("vendored", ("**/vendor/**", "**/vendored/**", "**/third_party/**", "**/node_modules/**")),
    ("tool-owned file", ("AnalyzerReleases.*.md", "**/.changeset/**")),
    ("content corpus", ("**/corpus/**",)),
)
_VENDORED_LINES = 2000

_MD = (".md", ".markdown")
_GUIDE_NAMES = ("*style-guide*", "*standards*", "CONTRIBUTING*")
_INSTRUCTION_FILES = ("CLAUDE.md", "AGENTS.md", ".claude/rules/**/*.md", ".github/copilot-instructions.md", ".github/instructions/**/*.md")
_TOPIC_NOISE = {"style", "guide", "guides", "standard", "standards"}
_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_SECTION_HEADING = re.compile(r"^ {0,3}#{1,2}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_RULE_WORDS = 6

# Kind -> the skeleton heading its follow-up write uses; otherwise the mode's, then the writing process.
_KIND_SKELETONS = {
    "root readme": "README", "readme": "README", "module readme": "README", "how-to": "How-to guide",
    "tutorial": "Tutorial", "reference": "Reference", "decision record": "ADR", "adr": "ADR", "runbook": "Runbook",
    "playbook": "Runbook", "changelog": "Release notes", "release notes": "Release notes",
    "contribution guide": "How-to guide", "security policy": "Reference",
}
_MODE_SKELETONS = {"tutorial": "Tutorial", "how-to": "How-to guide", "reference": "Reference"}

_INPUT_FILES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("markdownlint ignore file", (".markdownlintignore",)),
    ("Vale config", (".vale.ini", "_vale.ini")),
    ("cspell config", ("cspell.json", ".cspell.json", "cspell.config.*", "cspell.yaml", ".cspell.yaml")),
    ("commit-message lint config", ("commitlint.config.*", ".commitlintrc*")),
    ("commit-message template", (".gitmessage",)),
    ("CODEOWNERS", ("CODEOWNERS", ".github/CODEOWNERS", ".gitlab/CODEOWNERS", "docs/CODEOWNERS")),
    ("tool profile", (".lastmile.json",)),
)


def _glob(pattern: str) -> re.Pattern[str]:
    """A path glob: ** crosses directories, * and ? do not; case-insensitive."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        else:
            out, i = out + {"*": "[^/]*", "?": "[^/]"}.get(pattern[i], re.escape(pattern[i])), i + 1
    return re.compile(out + r"\Z", re.IGNORECASE)


def _matches(path: str, pattern: str) -> bool:
    return bool(_glob(pattern).match(path if "/" in pattern else path.rsplit("/", 1)[-1]))


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=30, check=False)


def tracked(root: Path) -> list[str]:
    """Tracked paths, so worktrees, build output and linter reports never enter the profile."""
    return sorted(p for p in _git(root, "ls-files", "-z").stdout.split("\0") if p)


def _read(root: Path, rel: str) -> str:
    try:
        return (root / rel).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    except OSError:
        return ""


def _root_of(cwd: str) -> Path | None:
    start = Path(cwd) if cwd else None
    return next((d for d in (start, *start.parents) if (d / ".git").exists()), None) if start else None


def validate(profile: dict[str, Any]) -> None:
    """Refuse a level that is not built, and a group level below the repository's; ValueError names why."""
    built = ", ".join(LEVELS)
    level = profile.get("level")
    if level not in LEVELS:
        what = "is an extension point and is not built" if level in ("organization", "regulated") else "is not a built level"
        raise ValueError(f"Level {level!r} {what}. Built levels: {built}.")
    for group, raised in (profile.get("group_levels") or {}).items():
        if group not in GROUPS:
            raise ValueError(f"Group {group!r} is not one of: {', '.join(GROUPS)}.")
        if raised not in LEVELS:
            raise ValueError(f"Level {raised!r} for {group} is not built. Built levels: {built}.")
        if LEVELS.index(raised) < LEVELS.index(level):
            raise ValueError(f"Level {raised} for {group} is below the repository's level {level}; a group's level can only be raised.")


def exclusion(root: Path, path: str, globs: list[str]) -> str:
    """The rule that keeps *path* out of the audit, or empty."""
    for pattern in globs:
        if _matches(path, pattern):
            return f"profile exclusion glob {pattern}"
    for rule, patterns in _EXCLUDE_RULES:
        if any(_matches(path, p) for p in patterns):
            return rule
    text = _read(root, path)
    if text.count("\n") > _VENDORED_LINES and "terms of use" in text.lower():
        return "vendored external standard"
    return ""


def scope(root: Path, files: list[str], profile: dict[str, Any]) -> tuple[list[str], list[tuple[str, str]]]:
    """(documents in scope, [(excluded path, rule)]) among the tracked Markdown."""
    inputs = {i["path"] for i in profile.get("inputs", [])}
    docs, out = [], []
    for path in files:
        if not path.lower().endswith(_MD):
            continue
        rule = exclusion(root, path, list(profile.get("exclude", []))) or ("profile input" if path in inputs else "")
        if rule:
            out.append((path, rule))
        else:
            docs.append(path)
    return docs, out


def topic(path: str) -> str:
    stem = re.sub(r"\.(md|markdown)$", "", path.rsplit("/", 1)[-1].lower())
    return "-".join(w for w in re.split(r"[^a-z0-9]+", stem) if w and w not in _TOPIC_NOISE) or "general"


def _links(root: Path, path: str) -> list[tuple[str, str]]:
    """(link as written, repository path) for each relative link in *path*."""
    out = []
    for raw in _LINK.findall(_read(root, path)):
        target = raw.split("#", 1)[0]
        if not target or "://" in target or target.startswith("mailto:"):
            continue
        resolved = target.lstrip("/") if target.startswith("/") else posixpath.join(posixpath.dirname(path), target)
        out.append((raw, posixpath.normpath(resolved)))
    return out


def find_guides(root: Path, docs: list[str]) -> list[dict[str, Any]]:
    """Instruction files (group agent), and guides by name or linked from an instruction file (group govern)."""
    found: dict[str, dict[str, Any]] = {}
    for path in docs:
        if any(_matches(path, p) for p in _INSTRUCTION_FILES):
            found[path] = {"path": path, "group": "agent"}
        elif any(_matches(path, p) for p in _GUIDE_NAMES):
            found[path] = {"path": path, "group": "govern", "topic": topic(path)}
    in_scope = set(docs)
    for path in [p for p, g in found.items() if g["group"] == "agent"]:
        for _, target in _links(root, path):
            if target in in_scope and target not in found:
                found[target] = {"path": target, "group": "govern", "topic": topic(target)}
    return [found[p] for p in sorted(found)]


def conflicts(guides: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_topic: dict[str, list[str]] = defaultdict(list)
    for g in guides:
        if g["group"] == "govern":
            by_topic[g["topic"]].append(g["path"])
    return [{"topic": t, "paths": sorted(p)} for t, p in sorted(by_topic.items()) if len(p) > 1]


def _editorconfig(text: str) -> dict[str, dict[str, str]]:
    """The sections of an .editorconfig that reach Markdown."""
    out: dict[str, dict[str, str]] = {}
    current: dict[str, str] | None = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            pattern = line[1:-1]
            current = out.setdefault(pattern, {}) if pattern == "*" or "md" in pattern.lower() else None
        elif current is not None and "=" in line and not line.startswith(("#", ";")):
            key, _, value = line.partition("=")
            current[key.strip()] = value.strip()
    return out


def _enabled_markdown_linters(text: str) -> list[str] | str:
    block = re.search(r"^ENABLE_LINTERS:[ \t]*(\[[^\]]*\]|(?:\n[ \t]*-[ \t]*\S+)+)", text, re.MULTILINE)
    if not block:
        return "all that apply (ENABLE_LINTERS is not set)"
    return [n for n in re.findall(r"[A-Z][A-Z0-9_]+", block[1]) if n.startswith("MARKDOWN_")]


def find_inputs(root: Path, files: list[str]) -> list[dict[str, Any]]:
    """The settings that enforce the repository's rules: path plus parsed settings or headings, never prose."""
    tracked_set, out = set(files), []
    configs = {p for p in files if p.rsplit("/", 1)[-1] in _NATIVE_CONFIGS}
    governing = find_config(root / "README.md")  # the config MegaLinter or markdownlint-cli2 applies at the root
    if governing:
        rel = governing.resolve().relative_to(root.resolve()).as_posix()
        configs |= {rel} & tracked_set
    for path in sorted(configs):
        try:
            settings = load_config(root / path)
        except (OSError, ValueError):
            settings = {}
        out.append({"input": "markdownlint config", "path": path, "settings": settings})
    for path in files:
        if path in _MEGALINTER_CONFIGS:
            out.append({"input": "MegaLinter config", "path": path, "markdown_linters": _enabled_markdown_linters(_read(root, path))})
        elif path == ".editorconfig":
            out.append({"input": "EditorConfig", "path": path, "settings": _editorconfig(_read(root, path))})
        elif path == "release-please-config.json":
            try:
                packages = json.loads(_read(root, path)).get("packages", {}).values()
                types = sorted({s["type"] for p in packages for s in p.get("changelog-sections", []) if "type" in s})
            except (ValueError, AttributeError, TypeError, KeyError):
                types = []
            out.append({"input": "commit types", "path": path, "types": types})
        for label, patterns in _INPUT_FILES:
            if any(_glob(p).match(path) for p in patterns):
                out.append({"input": label, "path": path})
    templates = set()
    for kind, label in (("issue", "issue template"), ("cr", "change-request template")):
        for path in files:
            if any(_glob(p).match(path) for p in _TEMPLATES[kind]):
                templates.add(path)
                out.append({"input": label, "path": path, "headings": _headings(_read(root, path))})
    for path in files:
        words = re.split(r"[^a-z0-9]+", path.rsplit("/", 1)[-1].lower())
        if path.lower().endswith(_MD) and "template" in words and path not in templates and not exclusion(root, path, []):
            out.append({"input": "document template", "path": path, "headings": _headings(_read(root, path))})
    return out


def infer_level(files: list[str]) -> tuple[str, str]:
    """(level, why) from the files a public project carries."""
    def first(patterns: tuple[str, ...]) -> str:
        return next((f for f in files for p in patterns if _glob(p).match(f)), "")

    licence = first(_REQUIRED[1][3])
    community = first(_REQUIRED[2][3] + _REQUIRED[3][3])
    if licence and community:
        return "open-source", f"inferred from {licence} and {community}"
    if licence:
        return "shared-single-operator", f"inferred from {licence}, with no contribution guide or security policy"
    return "private-single-operator", "inferred: no licence file"


def build_profile(root: Path, level: str | None = None, group_levels: dict[str, str] | None = None,
                  exclude: list[str] | tuple[str, ...] = (), shared: list[tuple[str, str]] | tuple[()] = ()) -> tuple[dict[str, Any], list[tuple[str, str]], str]:
    """(profile, excluded files with their rules, how the level was chosen); ValueError for a level not built."""
    files = tracked(root)
    inputs = find_inputs(root, files)
    why = "given"
    if level is None:
        level, why = infer_level(files)
    profile: dict[str, Any] = {"version": 1, "level": level, "group_levels": dict(group_levels or {})}
    validate(profile)
    docs, excluded = scope(root, files, {"inputs": inputs, "exclude": list(exclude)})
    guides = find_guides(root, docs)
    profile.update({
        "route_threshold": DEFAULT_ROUTE_THRESHOLD,
        "inputs": inputs,
        "guides": guides,
        "shared_guides": [{"name": name, "source": source} for name, source in shared],
        "exclude": list(exclude),
        "conflicts": conflicts(guides),
    })
    return profile, excluded, why


def _pending(root: Path, state_dir: Path) -> Path:
    return state_dir / f"init-{hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]}.json"


def preview(root: Path, state_dir: Path = _STATE_DIR, **options: Any) -> str:
    """The profile init-confirm would write, kept outside the repository so init-confirm writes exactly it."""
    profile, excluded, why = build_profile(root, **options)
    content = json.dumps(profile, indent=2, ensure_ascii=False) + "\n"
    state_dir.mkdir(parents=True, exist_ok=True)
    _pending(root, state_dir).write_text(json.dumps({"root": str(root.resolve()), "content": content}), encoding="utf-8")
    lines = [
        f"Nothing written. /techdocs-authoring:init-confirm writes exactly this to {PROFILE} in {root}:", "",
        "```json", content.rstrip(), "```", "",
        f"Level: {profile['level']}, {why}. To choose another, run init again with --level and one of: {', '.join(LEVELS)}.",
        "", "Excluded from the audit, never coded:",
    ]
    lines += [f"- {path}: {rule}" for path, rule in excluded] or ["- none"]
    lines += ["", "Guides on one topic in more than one place, recorded as conflicts for /techdocs-authoring:audit guides:"]
    lines += [f"- {c['topic']}: {', '.join(c['paths'])}" for c in profile["conflicts"]] or ["- none"]
    return "\n".join(lines) + "\n"


def confirm(root: Path, state_dir: Path = _STATE_DIR) -> tuple[bool, str]:
    """Write the previewed profile; never over an existing one, never where git ignores it."""
    pending = _pending(root, state_dir)
    try:
        data = json.loads(pending.read_text(encoding="utf-8"))
        content = data["content"] if data.get("root") == str(root.resolve()) else None
    except (OSError, ValueError, KeyError):
        content = None
    if not content:
        return False, f"Nothing written: nothing was previewed for {root}. Run /techdocs-authoring:init first."
    if (root / PROFILE).exists():
        return False, f"Nothing written: {PROFILE} already exists in {root}, and init-confirm never overwrites it."
    if _git(root, "check-ignore", "-q", "--", PROFILE).returncode == 0:
        return False, f"Nothing written: git ignores {PROFILE} in {root}, and the profile is a record to commit. Remove the ignore rule first."
    (root / PROFILE).write_text(content, encoding="utf-8", newline="\n")
    pending.unlink(missing_ok=True)
    return True, f"Wrote {PROFILE} in {root}, exactly as previewed. Commit it to keep it."


def load_profile(root: Path) -> dict[str, Any] | None:
    """The profile, or None when there is none; ValueError when it is unreadable or names a level not built."""
    try:
        text = (root / PROFILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ValueError(f"{PROFILE} cannot be read: {error}") from error
    profile = json.loads(text)
    if not isinstance(profile, dict):
        raise ValueError(f"{PROFILE} is not a JSON object.")
    validate(profile)
    return profile


def _profile_at(cwd: str) -> dict[str, Any] | None:
    """The profile for *cwd*, or None on any failure: hooks fail open."""
    try:
        root = _root_of(cwd)
        return load_profile(root) if root else None
    except (OSError, ValueError):
        return None


def start_text(cwd: str) -> str | None:
    """What a session or subagent starts with: the profile's guides and the precedence rule."""
    profile = _profile_at(cwd)
    if not profile:
        return None
    parts = [f"techdocs-authoring: this repository's documentation profile is {PROFILE}, at level {profile['level']}."]
    guides = [g["path"] for g in profile.get("guides", [])]
    if guides:
        parts.append(f"Its guides and instruction files: {', '.join(guides)}.")
    shared = [f"{s['name']} ({s['source']})" for s in profile.get("shared_guides", [])]
    if shared:
        parts.append(f"Shared guides it follows from outside the repository: {', '.join(shared)}.")
    parts.append(PRECEDENCE)
    return " ".join(parts)


def profile_note(kind: str, cwd: str) -> str:
    """The repository's own template, commit rules or guides for a gated write of *kind*, or empty."""
    profile = _profile_at(cwd)
    if not profile:
        return ""
    inputs = profile.get("inputs", [])
    if kind in ("issue", "cr"):
        label = "issue template" if kind == "issue" else "change-request template"
        return "\n".join(
            f"This repository's template {Path(i['path']).name} defines: {', '.join(i['headings'])}. Use those sections, not the skeleton below."
            for i in inputs if i.get("input") == label and i.get("headings"))
    if kind == "commit":
        rules = [i["path"] + (f" (types: {', '.join(i['types'])})" if i.get("types") else "")
                 for i in inputs if i.get("input") in ("commit types", "commit-message lint config", "commit-message template")]
        return f"This repository's commit rules: {', '.join(rules)}. {PRECEDENCE}" if rules else ""
    guides = [g["path"] for g in profile.get("guides", []) if g.get("group") == "govern"]
    return f"This repository's guides: {', '.join(guides)}. {PRECEDENCE}" if guides else ""


def route_threshold(cwd: str) -> tuple[int, str]:
    """(added prose lines above which a document write takes the full route, where that number is set)."""
    value = (_profile_at(cwd) or {}).get("route_threshold")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value, PROFILE
    return DEFAULT_ROUTE_THRESHOLD, "the plugin's default"


def hook_response(payload: dict[str, Any]) -> dict[str, Any] | None:
    event = str(payload.get("hook_event_name", ""))
    text = start_text(str(payload.get("cwd", ""))) if event in ("SessionStart", "SubagentStart") else None
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}} if text else None


def sections_of(text: str) -> list[tuple[str, int, int, str]]:
    """(heading, first line, last line, text) per section: split at # and ## headings outside code fences."""
    lines = text.replace("\r\n", "\n").split("\n")
    out: list[tuple[str, int, int, str]] = []
    fence, start, heading = "", 0, "(top)"
    for i, line in enumerate([*lines, None]):
        if line is not None:
            m = _FENCE.match(line)
            if m:
                fence = m[1] if not fence else ("" if m[1][0] == fence[0] and len(m[1]) >= len(fence) else fence)
                continue
            h = None if fence else _SECTION_HEADING.match(line)
            if not h:
                continue
        body = "\n".join(lines[start:i])
        if body.strip():
            out.append((heading, start + 1, i, body))
        if line is not None:
            start, heading = i, (h[1] if h else "") or "(untitled)"
    return out


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def load_artifact(root: Path) -> dict[str, Any]:
    try:
        art = json.loads((root / ARTIFACT).read_text(encoding="utf-8"))
        return art if isinstance(art, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_artifact(root: Path, art: dict[str, Any]) -> None:
    directory = root / AUDIT_DIR
    directory.mkdir(exist_ok=True)
    ignore = directory / ".gitignore"
    if not ignore.exists():
        ignore.write_text("# techdocs-authoring's audit working files: kept for one audit cycle, never committed.\n*\n", encoding="utf-8")
    (root / ARTIFACT).write_text(json.dumps(art, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def _require_profile(root: Path) -> dict[str, Any]:
    profile = load_profile(root)
    if profile is None:
        raise ValueError(f"No {PROFILE} in {root}. Run /techdocs-authoring:init, then /techdocs-authoring:init-confirm, first.")
    return profile


def skeleton_for(disposition: str, kind: str = "", mode: str = "", group: str = "") -> str:
    """The skeleton and checklist the write that works off a finding uses."""
    if disposition == "keep":
        return "none: keep writes nothing"
    if disposition == "delete":
        return "templates-and-checklists.md: Commit message"
    heading = _KIND_SKELETONS.get(kind.lower()) or (None if group == "agent" else _MODE_SKELETONS.get(mode))
    if heading:
        return f"templates-and-checklists.md: {heading}"
    if group == "agent":
        return "docs-for-humans-and-agents.md: Authoring agent-readable docs"
    return "writing-process.md: The editing pass"


def _skeleton_live(skeleton: str) -> bool:
    """Whether each skeleton named (a split names one per page) is a section of the skill's references."""
    parts = [part.partition(": ") for part in skeleton.split(" + ")]
    return all(filename == "none" or bool(section(filename, heading)) for filename, _, heading in parts)


def _finding(finding_type: str, disposition: str, paths: list[str], note: str, **coding: str) -> dict[str, Any]:
    return {"type": finding_type, "disposition": disposition, "paths": paths, "sections": [], "note": note,
            "kind": coding.get("kind", ""), "group": coding.get("group", ""),
            "skeleton": coding.get("skeleton") or skeleton_for(disposition, coding.get("kind", ""), coding.get("mode", ""), coding.get("group", ""))}


def _rule_lines(text: str) -> set[str]:
    """The normalized prose lines of *text* long enough to be a rule, outside code fences."""
    out, fenced = set(), False
    for line in text.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        words = re.sub(r"[*_`]", "", re.sub(r"^\s*(?:[-*+]|\d+[.)]|>)\s+", "", line)).lower().split()
        if not fenced and not line.lstrip().startswith(("#", "|")) and len(words) >= _RULE_WORDS:
            out.add(" ".join(words))
    return out


def derive(root: Path, profile: dict[str, Any], art: dict[str, Any], files: list[str]) -> list[dict[str, Any]]:
    """The findings that need no reading for meaning: from the codings, the level, the profile and the files."""
    out: list[dict[str, Any]] = []
    by_path: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for sid in sorted(art["sections"]):
        entry = art["sections"][sid]
        if entry.get("coding"):
            by_path[entry["path"]].append(entry["coding"])
    for path, coded in sorted(by_path.items()):
        modes = sorted({c["mode"] for c in coded if c["mode"] != "none"})
        if len(modes) > 1:
            skeleton = " + ".join(skeleton_for("split", mode=m) for m in modes)
            out.append(_finding("mixed", "split", [path], f"its sections carry {len(modes)} modes: {', '.join(modes)}", skeleton=skeleton))
        kinds = {c["kind"].lower() for c in coded}
        if kinds == {"decision record"}:
            out.append(_finding("excess", "merge", [path], "a standalone decision document: fold it into the document that "
                                "implements the decision, or delete it if none does", group=coded[0]["group"]))
        if any(c["group"] == "plan" and c.get("finished") for c in coded):
            out.append(_finding("excess", "delete", [path], "a finished plan"))
        elif "dated report" in kinds:
            out.append(_finding("excess", "delete", [path], "a dated report"))
    level = LEVELS.index(profile["level"])
    coded_kinds = {c["kind"].lower() for cs in by_path.values() for c in cs}
    for needed, group, kind, patterns, source in _REQUIRED:
        raised = LEVELS.index(profile.get("group_levels", {}).get(group, profile["level"]))
        effective = max(level, raised)
        if needed > effective or kind.lower() in coded_kinds or any(_glob(p).match(f) for f in files for p in patterns):
            continue
        out.append(_finding("gap", "write", [], f"no {kind}, which the {LEVELS[effective]} level requires for {group} ({source})", kind=kind, group=group))
    for shared in profile.get("shared_guides", []):
        for path in files:
            if path.rsplit("/", 1)[-1].lower() == shared["name"].lower():
                out.append(_finding("duplicate", "replace with a link", [path],
                                    f"a local copy of the shared guide {shared['name']} from {shared['source']}", group="govern"))
    rules: dict[str, str] = {}
    for guide in profile.get("guides", []):
        if guide["group"] == "govern":
            for line in _rule_lines(_read(root, guide["path"])):
                rules.setdefault(line, guide["path"])
    for guide in profile.get("guides", []):
        if guide["group"] != "agent":
            continue
        restated: dict[str, list[str]] = defaultdict(list)
        for line in sorted(_rule_lines(_read(root, guide["path"]))):
            if line in rules:
                restated[rules[line]].append(line)
        for source_path, lines in sorted(restated.items()):
            out.append(_finding("duplicate", "replace with a link", [guide["path"]],
                                f"restates {len(lines)} rule line(s) of {source_path} instead of linking it, first: \"{lines[0]}\"", group="agent"))
        for raw, target in _links(root, guide["path"]):
            if not (root / target).exists():
                out.append(_finding("incorrect", "correct", [guide["path"]], f"links {raw}, which does not exist", group="agent"))
    for conflict in profile.get("conflicts", []):
        out.append(_finding("overlap", "merge", conflict["paths"], f"two guides on the topic {conflict['topic']}", group="govern"))
    return out


def scan(root: Path) -> str:
    """Steps 1 and 2: scope the documents, split them into sections, and keep the analysis; list what needs coding."""
    profile = _require_profile(root)
    files = tracked(root)
    docs, excluded = scope(root, files, profile)
    art = load_artifact(root)
    old = art.get("sections", {})
    sections: dict[str, dict[str, Any]] = {}
    pending = []
    for path in docs:
        seen: Counter[str] = Counter()
        for heading, first, last, body in sections_of(_read(root, path)):
            seen[heading] += 1
            sid = f"{path}#{heading}" + (f" ({seen[heading]})" if seen[heading] > 1 else "")
            digest, prev = _hash(body), old.get(sid)
            if prev and prev.get("hash") == digest:
                sections[sid] = {**prev, "lines": [first, last]}
            else:
                sections[sid] = {"path": path, "heading": heading, "lines": [first, last], "hash": digest, "coding": None}
                if prev and prev.get("coding"):
                    sections[sid]["previous"] = prev["coding"]
            if not sections[sid]["coding"]:
                pending.append(sid)
    # A finding stands while every section it was made from is unchanged.
    kept = [f for f in art.get("findings", []) if all(sections.get(s, {}).get("hash") == h for s, h in f.get("hashes", {}).items())]
    art.update({"version": 1, "level": profile["level"], "group_levels": profile.get("group_levels", {}),
                "scope": {"in": docs, "out": [{"path": p, "rule": r} for p, r in excluded]},
                "sections": sections, "findings": kept, "recodings": art.get("recodings", [])})
    art["derived"] = derive(root, profile, art, files)
    _save_artifact(root, art)
    lines = [f"Step 1, scope. Level: {profile['level']}" + _group_levels(art) + f". In scope: {len(docs)} documents. Out of scope:"]
    lines += [f"- {p}: {r}" for p, r in excluded] or ["- none"]
    lines += ["", f"The analysis is kept in {ARTIFACT}, which git ignores.", ""]
    if pending:
        lines.append(f"Step 2. Sections to code ({len(pending)}), new or changed since the last run:")
        lines += [f"- `{sid}` (lines {sections[sid]['lines'][0]}-{sections[sid]['lines'][1]})" for sid in pending]
    else:
        lines.append("Step 2. No section is new or changed since the last run: nothing to code.")
    return "\n".join(lines) + "\n"


def _group_levels(art: dict[str, Any]) -> str:
    raised = art.get("group_levels") or {}
    return f" (raised for {', '.join(f'{g}: {lv}' for g, lv in sorted(raised.items()))})" if raised else ""


def record(root: Path, source: Path) -> tuple[bool, str]:
    """Steps 2 to 5: keep the model's codings and findings, after checking each against the scheme."""
    profile = _require_profile(root)
    art = load_artifact(root)
    if not art.get("sections"):
        return False, "Nothing recorded: no analysis yet. Run audit scan first."
    data = json.loads(source.read_text(encoding="utf-8"))
    sections, errors, staged, recodings = art["sections"], [], {}, []
    for c in data.get("codings", []):
        sid = c.get("id")
        if sid not in sections:
            errors.append(f"coding for unknown section {sid!r}")
            continue
        coding = {"group": c.get("group"), "kind": str(c.get("kind", "")).strip(), "mode": c.get("mode")}
        if c.get("finished"):
            coding["finished"] = True
        problems = [p for p, bad in ((f"group {coding['group']!r}", coding["group"] not in GROUPS),
                                     (f"mode {coding['mode']!r}", coding["mode"] not in MODES),
                                     ("no kind", not coding["kind"])) if bad]
        if problems:
            errors.append(f"{sid}: {', '.join(problems)}; groups are {', '.join(GROUPS)}, modes {', '.join(MODES)}")
            continue
        old = sections[sid].get("coding")
        if old and old != coding:
            reason = str(c.get("reason", "")).strip()
            if not reason:
                errors.append(f"{sid}: changing an existing coding needs a reason")
                continue
            recodings += [{"id": sid, "field": f, "old": old.get(f), "new": coding.get(f), "reason": reason}
                          for f in sorted(set(old) | set(coding)) if old.get(f) != coding.get(f)]
        staged[sid] = coding
    added = []
    for f in data.get("findings", []):
        disposition, ids = f.get("disposition"), f.get("sections", [])
        if not isinstance(disposition, str) or disposition not in DISPOSITIONS:
            errors.append(f"finding {f.get('note', '')!r}: give exactly one disposition, one of: {', '.join(DISPOSITIONS)}")
            continue
        if f.get("type") not in FINDING_TYPES:
            errors.append(f"finding {f.get('note', '')!r}: type is one of: {', '.join(FINDING_TYPES)}")
            continue
        unknown = [s for s in ids if s not in sections]
        paths = sorted({sections[s]["path"] for s in ids if s in sections} | set(f.get("paths", [])))
        if unknown or not paths:
            errors.append(f"finding {f.get('note', '')!r}: names {'unknown sections ' + ', '.join(unknown) if unknown else 'no section or path'}")
            continue
        coding = (staged.get(ids[0]) or sections[ids[0]].get("coding") or {}) if ids else {}
        added.append({"type": f["type"], "disposition": disposition, "paths": paths, "sections": ids, "note": str(f.get("note", "")),
                      "kind": str(f.get("kind", "")), "group": coding.get("group", ""),
                      "hashes": {s: sections[s]["hash"] for s in ids},
                      "skeleton": skeleton_for(disposition, str(f.get("kind") or coding.get("kind", "")), coding.get("mode", ""), coding.get("group", ""))})
    if errors:
        return False, "Nothing recorded:\n" + "\n".join(f"- {e}" for e in errors)
    for sid, coding in staged.items():
        sections[sid]["coding"] = coding
        sections[sid].pop("previous", None)
    known = {(f["type"], f["disposition"], tuple(f["paths"]), f["note"]) for f in art.get("findings", [])}
    art["findings"] = art.get("findings", []) + [f for f in added if (f["type"], f["disposition"], tuple(f["paths"]), f["note"]) not in known]
    art["recodings"] = art.get("recodings", []) + recodings
    art["derived"] = derive(root, profile, art, tracked(root))
    _save_artifact(root, art)
    return True, f"Recorded {len(staged)} codings, {len(recodings)} recoded fields and {len(added)} findings. Run audit report."


def render(art: dict[str, Any]) -> str:
    """Step 6: the report, from the kept analysis alone, so one artifact always gives one report."""
    findings = art.get("derived", []) + art.get("findings", [])
    work = sorted((f for f in findings if f["disposition"] != "keep"),
                  key=lambda f: (DISPOSITIONS.index(f["disposition"]), f["paths"], f["type"], f["note"]))
    sections = art.get("sections", {})
    lines = ["# Documentation audit", "", f"Level: {art.get('level')}{_group_levels(art)}.", "", "## Scope", "",
             f"In scope: {len(art.get('scope', {}).get('in', []))} documents."]
    lines += [f"- Out: `{o['path']}`: {o['rule']}" for o in art.get("scope", {}).get("out", [])]
    lines += ["", "## Sections", ""]
    for sid in sorted(sections):
        c = sections[sid].get("coding")
        lines.append(f"- `{sid}`: " + (f"{c['group']}, {c['kind']}, {c['mode']}" + (", finished" if c.get("finished") else "") if c else "not coded yet"))
    lines += ["", "## Current and target state by group", ""]
    for group in GROUPS:
        current = sorted({s["path"] for s in sections.values() if (s.get("coding") or {}).get("group") == group})
        target = []
        for path in current:
            actions = sorted({f["disposition"] for f in work if path in f["paths"]}, key=DISPOSITIONS.index)
            if "delete" not in actions:
                target.append(f"`{path}`" + (f" ({', '.join(actions)})" if actions else ""))
        target += [f"a new {f['kind']}" for f in work if f["type"] == "gap" and f.get("group") == group]
        if current or target:
            lines.append(f"- {group.capitalize()}: current {', '.join(f'`{p}`' for p in current) or 'none'}; target {', '.join(target) or 'none'}.")
    lines += ["", "## Work list, smallest change first", ""]
    for n, f in enumerate(work, 1):
        where = ", ".join(f"`{p}`" for p in f["paths"]) or f"a new {f['kind']}"
        lines.append(f"{n}. {f['disposition'].capitalize()} {where} ({f['type']}): {f['note']}. Skeleton: {f['skeleton']}.")
    if not work:
        lines.append("No finding: nothing to change.")
    kept = [f for f in findings if f["disposition"] == "keep"]
    if kept:
        lines += ["", "Kept as they are: " + "; ".join(f"{', '.join(f['paths'])} ({f['note']})" for f in kept) + "."]
    if art.get("recodings"):
        lines += ["", "## Recodings", ""]
        lines += [f"- `{r['id']}` {r['field']}: was {r['old']}, now {r['new']}. Reason: {r['reason']}" for r in art["recodings"]]
    return "\n".join(lines) + "\n"


def report(root: Path) -> str:
    art = load_artifact(root)
    return render(art) if art.get("sections") is not None else "No analysis yet. Run audit scan first.\n"


def guide_audit(root: Path) -> str:
    """The first audit sub-command: conflicts, profiled guides that are gone, found guides not profiled. Writes nothing."""
    files = tracked(root)
    profile = load_profile(root)
    docs, _ = scope(root, files, profile or {"inputs": find_inputs(root, files)})
    found = find_guides(root, docs)
    lines = ["Guide audit. It changes nothing.", ""]
    if profile is None:
        lines += [f"No {PROFILE} in {root}: only conflicts are checked. Run /techdocs-authoring:init to record one.", ""]
    lines.append("Guides on one topic in more than one place:")
    lines += [f"- {c['topic']}: {', '.join(c['paths'])}" for c in conflicts(found)] or ["- none"]
    if profile is not None:
        listed = [g["path"] for g in profile.get("guides", [])]
        present = set(files)
        lines += ["", "Guides the profile lists that no longer exist:"]
        lines += [f"- {p}" for p in listed if p not in present or not (root / p).is_file()] or ["- none"]
        lines += ["", "Guides found that the profile does not list:"]
        lines += [f"- {g['path']}" for g in found if g["path"] not in listed] or ["- none"]
    return "\n".join(lines) + "\n"


def _pair(value: str) -> tuple[str, str]:
    key, sep, rest = value.partition("=")
    if not sep or not key.strip() or not rest.strip():
        raise argparse.ArgumentTypeError(f"expected NAME=VALUE, got {value!r}")
    return key.strip(), rest.strip()


def _cli(argv: list[str]) -> int:
    root_text = _git(Path.cwd(), "rev-parse", "--show-toplevel").stdout.strip()
    if not root_text:
        print("Not inside a git repository.")
        return 1
    root = Path(root_text)
    command, rest = argv[0], argv[1:]
    try:
        if command == "init":
            parser = argparse.ArgumentParser(prog="init")
            parser.add_argument("--level")
            parser.add_argument("--group-level", type=_pair, action="append", default=[])
            parser.add_argument("--exclude", action="append", default=[])
            parser.add_argument("--shared", type=_pair, action="append", default=[])
            args = parser.parse_args(rest)
            print(preview(root, level=args.level, group_levels=dict(args.group_level), exclude=args.exclude, shared=args.shared), end="")
            return 0
        if command == "init-confirm":
            ok, message = confirm(root)
            print(message)
            return 0 if ok else 1
        if command == "audit" and rest == ["guides"]:
            print(guide_audit(root), end="")
            return 0
        if command == "audit" and rest == ["scan"]:
            print(scan(root), end="")
            return 0
        if command == "audit" and len(rest) == 2 and rest[0] == "record":
            ok, message = record(root, Path(rest[1]))
            print(message)
            return 0 if ok else 1
        if command == "audit" and rest == ["report"]:
            print(report(root), end="")
            return 0
    except ValueError as error:
        print(error)
        return 1
    print(__doc__)
    return 2


def _self_test() -> int:
    """Run the built-in cases against scratch repositories; non-zero on any failure."""
    failures: list[str] = []

    def check(name: str, probe: Any) -> None:
        try:
            ok = probe()
        except Exception as error:  # noqa: BLE001 -- a crash is a failed case, not a stopped run
            ok, name = False, f"{name} (raised {type(error).__name__}: {error})"
        if not ok:
            failures.append(name)

    def refused(call: Any, *words: str) -> bool:
        try:
            call()
        except ValueError as error:
            return all(w in str(error) for w in words)
        return False

    config = json.loads((Path(__file__).resolve().parent / "hooks.json").read_text(encoding="utf-8"))
    check("hooks.json routes SessionStart and SubagentStart here", lambda: all(
        any("repo_profile.py" in h["command"] for m in config["hooks"].get(e, []) for h in m["hooks"]) for e in ("SessionStart", "SubagentStart")))
    check("the init, init-confirm and audit commands exist",
          lambda: all((_PLUGIN / "commands" / f"{c}.md").is_file() for c in ("init", "init-confirm", "audit")))
    check("the audit command names every group, mode and disposition", lambda: all(
        w in (_PLUGIN / "commands" / "audit.md").read_text(encoding="utf-8").lower() for w in (*GROUPS, *MODES, *DISPOSITIONS)))

    with tempfile.TemporaryDirectory() as scratch:
        base = Path(scratch)
        state = base / "state"

        def repo(name: str, files: dict[str, str], loose: dict[str, str] | None = None) -> Path:
            root = base / name
            root.mkdir()
            _git(root, "init", "-q")
            for rel, body in {**files, **(loose or {})}.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(body, encoding="utf-8")
            _git(root, "add", "--", *files)
            return root

        def snapshot(root: Path) -> dict[str, bytes]:
            return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*")
                    if p.is_file() and ".git" not in p.relative_to(root).parts}

        def tracked_bytes(root: Path) -> dict[str, bytes]:
            return {p: (root / p).read_bytes() for p in tracked(root)}

        def write_profile(root: Path, profile: dict[str, Any]) -> None:
            (root / PROFILE).write_text(json.dumps(profile), encoding="utf-8")

        prose = "Rules for Python code in this repository, applied in review."
        rule = "- Every public function carries a docstring that states its contract."

        # Init: a preview that writes nothing.
        mega = repo("mega", {
            ".mega-linter.yml": "---\nLINTER_RULES_PATH: .linters\nMARKDOWN_MARKDOWNLINT_CONFIG_FILE: .markdownlint.yml\n"
                                "ENABLE_LINTERS:\n  - MARKDOWN_MARKDOWNLINT\n  - PYTHON_RUFF\n",
            ".linters/.markdownlint.yml": "MD013:\n  line_length: 120\n",
            "README.md": "# Mega\n\nA tool.\n",
        })
        before = snapshot(mega)
        shown = preview(mega, state)
        check("init previews the MegaLinter rules-path config and its MD013 options",
              lambda: ".linters/.markdownlint.yml" in shown and '"line_length": 120' in shown)
        check("init writes nothing", lambda: shown and snapshot(mega) == before and not (mega / PROFILE).exists())
        check("init records the Markdown linters MegaLinter enables", lambda: "MARKDOWN_MARKDOWNLINT" in shown and "PYTHON_RUFF" not in shown)

        guides_repo = repo("guides", {
            ".gitignore": "build/\n.claude/worktrees/\n",
            "README.md": "# Guides\n",
            "CONTRIBUTING.md": "# Contributing\n",
            "CLAUDE.md": "# Agent rules\n\nRead [the review guide](docs/review.md).\n",
            "docs/review.md": "# Review\n",
            "docs/python-style-guide.md": f"# Python\n\n{prose}\n",
            "standards/python-style-guide.md": "# Python\n\nAnother copy.\n",
            "tests/fixtures/sample-style-guide.md": "# Fixture\n",
            "tests/fixtures/bug-template.md": "## Fixture\n",
            "docs/runbook-template.md": "## Procedure\n## Rollback\n",
            "docs/templates-and-checklists.md": "## README\n",
        }, loose={
            "wip/shell-style-guide.md": "# Shell\n",
            "build/out-style-guide.md": "# Built\n",
            ".claude/worktrees/w/docs/python-style-guide.md": "# Worktree copy\n",
        })
        expected = ["CLAUDE.md", "CONTRIBUTING.md", "docs/python-style-guide.md", "docs/review.md", "standards/python-style-guide.md"]
        check("init lists every tracked guide and none from an untracked or ignored directory",
              lambda: [g["path"] for g in build_profile(guides_repo)[0]["guides"]] == expected)
        check("init lists a fixture as excluded, with its rule",
              lambda: ("tests/fixtures/sample-style-guide.md", "test fixture") in build_profile(guides_repo)[1])
        check("init records a document template with its headings, and no fixture or plural name", lambda: [
            (i["path"], i["headings"]) for i in build_profile(guides_repo)[0]["inputs"] if i["input"] == "document template"]
            == [("docs/runbook-template.md", ["Procedure", "Rollback"])])
        check("an excluded fixture keeps its exclusion rule", lambda: ("tests/fixtures/bug-template.md", "test fixture") in build_profile(guides_repo)[1])
        check("init records two guides on one topic as a conflict", lambda: build_profile(guides_repo)[0]["conflicts"] == [
            {"topic": "python", "paths": ["docs/python-style-guide.md", "standards/python-style-guide.md"]}])
        check("init completes without asking for a resolution", lambda: "/techdocs-authoring:audit guides" in preview(guides_repo, state)
              and "?" not in preview(guides_repo, state).split("```")[-1])

        # Init-confirm: exactly the preview, never over a profile, never where git ignores it.
        confirming = repo("confirm", {"README.md": "# C\n", "LICENSE": "MIT\n"})

        def confirm_flow() -> bool:
            text = preview(confirming, state, level="shared-single-operator")
            ok, _ = confirm(confirming, state)
            return ok and (confirming / PROFILE).read_text(encoding="utf-8").strip() in text

        check("init-confirm writes the previewed profile", confirm_flow)

        def no_overwrite() -> bool:
            kept = (confirming / PROFILE).read_text(encoding="utf-8")
            preview(confirming, state, level="open-source")
            ok, message = confirm(confirming, state)
            return not ok and "never overwrites" in message and (confirming / PROFILE).read_text(encoding="utf-8") == kept

        check("init-confirm refuses to overwrite an existing profile", no_overwrite)

        def ignored_path() -> bool:
            ignored = repo("ignored", {"README.md": "# I\n", ".gitignore": f"{PROFILE}\n"})
            preview(ignored, state)
            ok, message = confirm(ignored, state)
            return not ok and "ignores" in message and not (ignored / PROFILE).exists()

        check("init-confirm refuses where git ignores the path", ignored_path)
        check("init-confirm with nothing previewed writes nothing", lambda: not confirm(repo("fresh", {"README.md": "# F\n"}), state)[0])

        # Exclusion globs.
        excl = repo("excl", {"README.md": "# E\n\nA tool.\n", "notes/a.md": "# A\n\nNotes.\n"})

        def excluded_flow() -> bool:
            write_profile(excl, build_profile(excl, exclude=["notes/**"])[0])
            text = scan(excl)
            art = load_artifact(excl)
            return ({"path": "notes/a.md", "rule": "profile exclusion glob notes/**"} in art["scope"]["out"]
                    and "notes/a.md: profile exclusion glob notes/**" in text
                    and not any(s["path"] == "notes/a.md" for s in art["sections"].values()))

        check("a file matched by an exclusion glob is listed as excluded with its rule and not coded", excluded_flow)

        # Session and subagent start.
        def start_flow() -> bool:
            write_profile(guides_repo, build_profile(guides_repo)[0])
            text = start_text(str(guides_repo)) or ""
            sub = hook_response({"hook_event_name": "SubagentStart", "cwd": str(guides_repo / "docs")})["hookSpecificOutput"]
            return (all(p in text for p in expected) and "repository's rule wins" in text
                    and sub["hookEventName"] == "SubagentStart" and sub["additionalContext"] == text)

        check("the session-start and subagent-start text name the profile's guides and the precedence", start_flow)
        check("no profile, no start text", lambda: start_text(str(mega)) is None)

        # Levels.
        for level in LEVELS:
            check(f"the profile accepts {level}", lambda: validate({"level": level}) is None)
        for level in ("organization", "regulated", "enterprise"):
            check(f"the profile refuses {level}, naming the three built levels", lambda: refused(lambda: validate({"level": level}), *LEVELS))

        def gaps(root: Path) -> list[str]:
            scan(root)
            return [f["kind"] for f in load_artifact(root)["derived"] if f["type"] == "gap"]

        private = repo("private", {"README.md": "# P\n\nA tool.\n"})
        public = repo("public", {"README.md": "# O\n", "LICENSE": "MIT\n", "CONTRIBUTING.md": "# C\n", "CHANGELOG.md": "# Changelog\n"})

        def private_gaps() -> list[str]:
            write_profile(private, build_profile(private, level="private-single-operator")[0])
            return gaps(private)

        def public_gaps() -> list[str]:
            write_profile(public, build_profile(public, level="open-source")[0])
            return gaps(public)

        def raised_gaps() -> list[str]:
            write_profile(private, build_profile(private, level="private-single-operator", group_levels={"assure": "open-source"})[0])
            return gaps(private)

        check("the audit reports no kind as missing that the level does not require", lambda: private_gaps() == [])
        check("the open-source level reports its missing security policy", lambda: public_gaps() == ["security policy"])
        check("a group's level can be set above the repository's level", lambda: raised_gaps() == ["security policy"])
        check("a group's level cannot be set below the repository's level", lambda: refused(
            lambda: build_profile(public, level="open-source", group_levels={"assure": "private-single-operator"}), "below"))

        # The suite audit over model codings.
        suite = repo("suite", {
            "README.md": "# Suite\n\nA tool.\n",
            "CLAUDE.md": f"# Rules\n\n{rule}\n\nSee [the map](docs/map.md).\n",
            "docs/python-style-guide.md": f"# Python\n\n{prose}\n\n{rule}\n",
            "docs/shell-style-guide.md": "# Shell\n\nA copy of the shared guide.\n",
            "docs/adr-0001.md": "# Use JSON\n\nWe use JSON.\n",
            "docs/design.md": "# Design\n\nHow it is built.\n\n## Decision\n\nWe chose files over a database.\n",
            "docs/setup.md": "# Setup\n\n1. Install it.\n\n## Settings\n\n| Name | Default |\n| --- | --- |\n| a | 1 |\n",
            "docs/plan.md": "# Plan\n\nAll items are done.\n",
        })
        codings = [
            {"id": "README.md#Suite", "group": "orient", "kind": "root README", "mode": "how-to"},
            {"id": "CLAUDE.md#Rules", "group": "agent", "kind": "root instruction file", "mode": "none"},
            {"id": "docs/python-style-guide.md#Python", "group": "govern", "kind": "style guide", "mode": "reference"},
            {"id": "docs/shell-style-guide.md#Shell", "group": "govern", "kind": "style guide", "mode": "reference"},
            {"id": "docs/adr-0001.md#Use JSON", "group": "design", "kind": "decision record", "mode": "explanation"},
            {"id": "docs/design.md#Design", "group": "design", "kind": "architecture overview", "mode": "explanation"},
            {"id": "docs/design.md#Decision", "group": "design", "kind": "decision record", "mode": "explanation"},
            {"id": "docs/setup.md#Setup", "group": "operate", "kind": "runbook", "mode": "how-to"},
            {"id": "docs/setup.md#Settings", "group": "operate", "kind": "runbook", "mode": "reference"},
            {"id": "docs/plan.md#Plan", "group": "plan", "kind": "plan", "mode": "reference", "finished": True},
        ]
        model_findings = [{"type": "overstep", "sections": ["docs/setup.md#Settings"], "disposition": "move", "note": "a settings table in a runbook"}]

        def recorded(name: str, data: dict[str, Any]) -> tuple[bool, str]:
            path = base / f"{name}.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            return record(suite, path)

        art: dict[str, Any] = {}
        tracked_before: dict[str, bytes] = {}

        def suite_flow() -> bool:
            nonlocal art, tracked_before
            write_profile(suite, build_profile(suite, level="private-single-operator", shared=[("shell-style-guide.md", "shared-guides 1.2.0")])[0])
            tracked_before = tracked_bytes(suite)
            scan(suite)
            ok, _ = recorded("codings", {"codings": codings, "findings": model_findings})
            art = load_artifact(suite)
            return ok and art["sections"]["docs/setup.md#Settings"]["coding"]["mode"] == "reference"

        check("the audit codes sections", suite_flow)

        def found(kind: str, path: str, disposition: str = "") -> list[dict[str, Any]]:
            return [f for f in art.get("derived", []) + art.get("findings", [])
                    if f["type"] == kind and path in f["paths"] and disposition in ("", f["disposition"])]

        check("a page whose sections carry two modes is reported", lambda: found("mixed", "docs/setup.md", "split"))
        check("a standalone decision document is a candidate to fold in or delete", lambda: found("excess", "docs/adr-0001.md", "merge"))
        check("decision content inside a design document is not reported",
              lambda: art and not [f for f in art["derived"] + art["findings"] if "docs/design.md" in f["paths"]])
        check("a local copy of a shared guide is reported as a duplicate", lambda: found("duplicate", "docs/shell-style-guide.md", "replace with a link"))
        check("an instruction file that restates a profiled guide's rule is a duplicate",
              lambda: any("docs/python-style-guide.md" in f["note"] for f in found("duplicate", "CLAUDE.md")))
        check("an instruction file's dead link is reported", lambda: found("incorrect", "CLAUDE.md", "correct"))
        check("a finished plan is reported with the disposition delete", lambda: found("excess", "docs/plan.md", "delete"))
        check("the audit changes no tracked file", lambda: tracked_before and tracked_bytes(suite) == tracked_before)
        check("every finding carries exactly one disposition from the fixed list", lambda: art and all(
            isinstance(f["disposition"], str) and f["disposition"] in DISPOSITIONS for f in art["derived"] + art["findings"]))
        check("every finding names a live skeleton for its follow-up write",
              lambda: art and all(f["skeleton"] and _skeleton_live(f["skeleton"]) for f in art["derived"] + art["findings"]))
        check("a finding with two dispositions is refused", lambda: not recorded("two", {"findings": [
            {"type": "overlap", "sections": ["README.md#Suite"], "disposition": ["merge", "delete"]}]})[0])
        check("a disposition outside the list is refused", lambda: not recorded("bad", {"findings": [
            {"type": "overlap", "sections": ["README.md#Suite"], "disposition": "rewrite"}]})[0])

        first_report = ""

        def ordered() -> bool:
            nonlocal first_report
            first_report = report(suite)
            work = [line for line in first_report.splitlines() if re.match(r"\d+\. ", line)]
            ranks = [next(i for i, d in enumerate(DISPOSITIONS) if line.split(" ", 1)[1].lower().startswith(d)) for line in work]
            return bool(work) and ranks == sorted(ranks) and first_report.index("## Current and target state") < first_report.index("## Work list")

        check("the report shows current against target state, then orders the work list", ordered)
        check("the report proposes no move of a file that has no finding", lambda: first_report and "`README.md`" not in "".join(
            line for line in first_report.splitlines() if re.match(r"\d+\. ", line)) and "`README.md` (" not in first_report)

        def unchanged_run() -> bool:
            text = scan(suite)
            again = load_artifact(suite)
            return ("nothing to code" in text and again["sections"] == art["sections"]
                    and again["findings"] == art["findings"] and report(suite) == first_report)

        check("a second run over unchanged content analyzes no section again and gives the same report", unchanged_run)

        def changed_run() -> bool:
            (suite / "docs" / "design.md").write_text(
                "# Design\n\nHow it is built, now with a cache.\n\n## Decision\n\nWe chose files over a database.\n", encoding="utf-8")
            pending = scan(suite).split("Sections to code")[-1]
            return "docs/design.md#Design" in pending and "docs/design.md#Decision" not in pending

        check("a changed section is analyzed again and an unchanged one is not", changed_run)
        recode = {"id": "docs/plan.md#Plan", "group": "history", "kind": "dated report", "mode": "reference"}
        check("a recoding without a reason is refused", lambda: not recorded("recode", {"codings": [recode]})[0])

        def recoding() -> bool:
            ok, _ = recorded("recode", {"codings": [{**recode, "reason": "it records a finished run"}]})
            entry = {"id": "docs/plan.md#Plan", "field": "group", "old": "plan", "new": "history", "reason": "it records a finished run"}
            return ok and entry in load_artifact(suite)["recodings"]

        check("a recoding records the old value, the new value and the reason", recoding)
        check("the artifact's path is ignored by git by default", lambda: _git(suite, "check-ignore", "-q", ARTIFACT).returncode == 0)

        # The guide audit.
        def guide_flow() -> bool:
            profile = build_profile(guides_repo)[0]
            profile["guides"] = [g for g in profile["guides"] if g["path"] != "docs/review.md"]
            profile["guides"].append({"path": "docs/gone-style-guide.md", "group": "govern", "topic": "gone"})
            write_profile(guides_repo, profile)
            kept = snapshot(guides_repo)
            text = guide_audit(guides_repo)
            conflicts, rest = text.split("no longer exist", 1)
            gone, unlisted = rest.split("does not list", 1)
            return ("docs/python-style-guide.md" in conflicts and "standards/python-style-guide.md" in conflicts
                    and "docs/gone-style-guide.md" in gone and "docs/review.md" in unlisted and snapshot(guides_repo) == kept)

        check("the guide audit lists a conflict with both paths, a gone guide and an unlisted one, and writes nothing", guide_flow)

    for name in failures:
        print(f"FAIL {name}")
    print(f"{len(failures)} failed" if failures else "all checks passed")
    return 1 if failures else 0


def main(argv: list[str]) -> int:
    """Run a command, or answer one start hook on stdin and exit 0 whatever happens."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if "--self-test" in argv:
        return _self_test()
    if argv:
        return _cli(argv)
    try:
        # Bytes, because Windows would decode stdin with the ANSI code page.
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        response = hook_response(payload) if isinstance(payload, dict) else None
    except Exception:  # noqa: BLE001 -- a hook bug must never block a session
        return 0
    if response:
        sys.stdout.write(json.dumps(response))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
