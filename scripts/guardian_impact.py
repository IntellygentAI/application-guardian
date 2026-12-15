#!/usr/bin/env python3
"""List the controls a change affects, and the tests and mutations to run again.

Each control in the registry may list `sources`: the files it depends on, as
paths or patterns from the repository root. This script compares two commits
with Git and marks a control as affected when a changed file is one of:

- its sources, its required test files, or a file one of its mutations edits
- something every control depends on: the registry itself, a dependency
  manifest or lockfile, test runner configuration, or a CI workflow

When in doubt it marks more, never fewer:

- a control with no sources is affected by any change
- a changed file that no control maps and the registry's `impact_ignore` does
  not cover affects every control, because nothing says what depends on it

The audit reports in docs/audits/ never count as a change.

Usage:
    python scripts/guardian_impact.py guardian-checks.json --base origin/main
    python scripts/guardian_impact.py guardian-checks.json --base HEAD~1 --worktree --json impact.json

This plans retesting. It does not change what the release gate accepts: the
gate still needs every check to pass on the commit under review. Exit 0 when
the report was produced, 2 when it cannot be.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

from guardian_controls import load_registry_document

# Files that can change the behaviour of every control.
SHARED_NAMES = frozenset(
    {
        "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
        "pnpm-workspace.yaml", "bun.lockb", "bun.lock", ".npmrc", ".nvmrc", ".node-version",
        "pyproject.toml", "poetry.lock", "uv.lock", "Pipfile", "Pipfile.lock", "setup.py", "setup.cfg",
        "go.mod", "go.sum", "Gemfile", "Gemfile.lock", "Cargo.toml", "Cargo.lock", "composer.json",
        "composer.lock", "conftest.py", "pytest.ini", "tox.ini", ".python-version",
    }
)
SHARED_PATTERNS = (
    "requirements*.txt", "requirements/**", "vitest.config.*", "vitest.workspace.*", "vite.config.*",
    "playwright.config.*", "jest.config.*", "tsconfig*.json", ".github/workflows/**",
)
AUDIT_REPORTS = ("docs/audits/**",)


@lru_cache(maxsize=None)
def _pattern(pattern: str) -> re.Pattern[str]:
    """Compile a path pattern: * and ? stay within a folder, ** crosses folders.

    A pattern that ends with / matches everything under that folder. A pattern
    with no / matches a file of that name in any folder.
    """
    if pattern.endswith("/"):
        pattern += "**"
    anchored = "/" in pattern
    out = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif pattern[index] == "*":
            out.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(pattern[index]))
            index += 1
    body = "".join(out)
    return re.compile(body + r"\Z" if anchored else r"(?:.*/)?" + body + r"\Z")


def matches(path: str, patterns: Any) -> bool:
    return any(_pattern(pattern.lstrip("/")).match(path) for pattern in patterns)


def pattern_problem(pattern: Any) -> str:
    """Return why a sources or impact_ignore entry cannot be used, or ''."""
    if not isinstance(pattern, str) or not pattern.strip():
        return "must be a non-empty path or pattern"
    parts = PurePosixPath(pattern).parts
    if pattern.startswith("/") or ".." in parts or "\\" in pattern:
        return f"{pattern!r} must be a path inside the repository, with forward slashes"
    return ""


def shared(path: str, registry_path: str) -> bool:
    return path == registry_path or PurePosixPath(path).name in SHARED_NAMES or matches(path, SHARED_PATTERNS)


def git(root: Path, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, text=True, timeout=60)


def changed_files(root: Path, base: str, head: str, worktree: bool) -> tuple[list[str], str]:
    """Return the paths that differ between base and head, and a problem or ''.

    Renames are listed as a deletion and an addition, so both paths count.
    With worktree, uncommitted and untracked files count too.
    """
    for ref in (base, head):
        if git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode != 0:
            return [], f"{ref} is not a commit in this repository"
    diff = git(root, "-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", "-z", base, head)
    if diff.returncode != 0:
        return [], f"git diff failed: {diff.stderr.strip()}"
    paths = set(filter(None, diff.stdout.split("\0")))
    if worktree:
        status = git(root, "-c", "core.quotepath=off", "status", "--porcelain=v1", "-z", "--no-renames",
                     "--untracked-files=all")
        if status.returncode != 0:
            return [], f"git status failed: {status.stderr.strip()}"
        paths.update(entry[3:] for entry in status.stdout.split("\0") if len(entry) > 3)
    return sorted(paths), ""


def control_files(control: dict[str, Any]) -> list[str]:
    tests = {test.split("::", 1)[0] for test in control["required_tests"]}
    mutated = {mutation["file"] for mutation in control.get("mutations") or []}
    return sorted(tests | mutated)


def analyse(document: dict[str, Any], registry_path: str, changes: list[str]) -> dict[str, Any]:
    """Return the impact of the changed paths on each control in the registry."""
    controls, problems = load_registry_document(document)
    ignore = document.get("impact_ignore") or []
    if not isinstance(ignore, list):
        problems.append("impact_ignore must be a list of paths or patterns.")
        ignore = []
    for pattern in ignore:
        if problem := pattern_problem(pattern):
            problems.append(f"impact_ignore entry {problem}.")
    ignore = [pattern for pattern in ignore if not pattern_problem(pattern)]
    for check_id, control in controls.items():
        for pattern in control.get("sources") or []:
            if problem := pattern_problem(pattern):
                problems.append(f"Control {check_id}: sources entry {problem}.")

    counted = [path for path in changes if not matches(path, AUDIT_REPORTS)]
    everything = [path for path in counted if shared(path, registry_path)]
    mapped: set[str] = set(everything)
    direct: dict[str, list[str]] = {}
    for check_id, control in controls.items():
        sources = [p for p in control.get("sources") or [] if not pattern_problem(p)]
        files = control_files(control)
        hits = [path for path in counted if path in files or matches(path, sources)]
        direct[check_id] = hits
        mapped.update(hits)
    ignored = [path for path in counted if path not in mapped and matches(path, ignore)]
    unmapped = [path for path in counted if path not in mapped and path not in ignored]

    results: dict[str, dict[str, Any]] = {}
    for check_id, control in sorted(controls.items()):
        reasons = []
        if direct[check_id]:
            reasons.append(f"changed files it depends on: {', '.join(direct[check_id])}")
        if everything:
            reasons.append(f"changed files every control depends on: {', '.join(everything)}")
        if unmapped:
            reasons.append(f"changed files no control maps: {', '.join(unmapped)}")
        if not control.get("sources") and [path for path in counted if path not in ignored]:
            reasons.append("it lists no sources, so any change may affect it")
        results[check_id] = {
            "affected": bool(reasons),
            "reasons": reasons,
            "command": control["command"],
            "mutations": [m["id"] for m in control.get("mutations") or [] if not m.get("equivalent")],
        }
    affected = [check_id for check_id, entry in results.items() if entry["affected"]]
    commands = list(dict.fromkeys(results[check_id]["command"] for check_id in affected))
    return {
        "schema_version": "1.0",
        "generated_by": "application-guardian guardian_impact.py",
        "changed_files": changes,
        "ignored_files": ignored,
        "unmapped_files": unmapped,
        "shared_files": everything,
        "registry_problems": problems,
        "controls": results,
        "affected": affected,
        "commands": commands,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="List the controls a change affects.")
    parser.add_argument("registry", type=Path, help="Control registry (guardian-checks.json)")
    parser.add_argument("--base", required=True, help="Commit to compare against, such as origin/main")
    parser.add_argument("--head", default="HEAD", help="Commit with the change (default HEAD)")
    parser.add_argument("--worktree", action="store_true", help="Also count uncommitted and untracked files")
    parser.add_argument("--json", type=Path, help="Write the full result to this file")
    args = parser.parse_args()

    registry = args.registry.resolve()
    try:
        document = json.loads(registry.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"The control registry cannot be read: {exc}", file=sys.stderr)
        return 2
    top = git(registry.parent, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        print("The registry is not inside a Git repository.", file=sys.stderr)
        return 2
    root = Path(top.stdout.strip()).resolve()
    changes, problem = changed_files(root, args.base, args.head, args.worktree)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    result = analyse(document, registry.relative_to(root).as_posix(), changes)
    result.update(base=args.base, head=args.head, worktree=args.worktree)

    for problem in result["registry_problems"]:
        print(f"Control registry: {problem}")
    print(f"{len(changes)} changed file(s) between {args.base} and {args.head}.")
    for check_id, entry in result["controls"].items():
        print(f"{check_id}: {'affected' if entry['affected'] else 'not affected'}")
        for reason in entry["reasons"]:
            print(f"  {reason}")
    if result["commands"]:
        print("Run again:")
        for command in result["commands"]:
            print(f"  {command}")
    if args.json:
        args.json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
