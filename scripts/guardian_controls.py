"""Bind mandatory checks to reviewed tests, and read native test reports.

A control registry (guardian-checks.json, committed and owned in CODEOWNERS)
says which tests prove each mandatory check. ci_evidence.py runs the recorded
command with the runner's own machine-readable report turned on, and records
the outcome of every test in it. The release gate then requires that each
required test ran and passed, so a command that exits 0 without running the
right tests is NO-GO.

Supported runners: pytest, through its JUnit XML report. Any other runner is
recorded as unverified. It never passes a controlled check on its exit code.
"""

from __future__ import annotations

import json
import shlex
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Any

REGISTRY_VERSION = "1.0"
SUPPORTED_RUNNERS = frozenset({"pytest"})
CODEOWNERS_PATHS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")

# Arguments that make a runner print information instead of running tests.
INFORMATION_ARGUMENTS = frozenset(
    {
        "--version", "-V", "version", "--help", "-h", "help", "--collect-only", "--co",
        "--fixtures", "--markers", "--listTests", "--list", "-list", "--showConfig",
    }
)


def information_only(argv: list[str]) -> bool:
    """True when the command asks the runner for version, help, or a test list."""
    return bool(INFORMATION_ARGUMENTS & set(argv[1:]))


def load_registry(path: Path) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Return the controls by check ID, and the problems with the file."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {}, [f"The control registry {path.name} cannot be read: {exc}"]
    return load_registry_document(document)


def load_registry_document(document: Any) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Validate a parsed registry and return its controls by check ID, and its problems."""
    if not isinstance(document, dict) or document.get("schema_version") != REGISTRY_VERSION:
        return {}, [f"The control registry must be a version {REGISTRY_VERSION} object."]
    controls: dict[str, dict[str, Any]] = {}
    problems: list[str] = []
    for entry in document.get("controls") or []:
        if not isinstance(entry, dict):
            problems.append("Every control registry entry must be an object.")
            continue
        check_id = str(entry.get("check_id") or "").strip()
        tests = entry.get("required_tests")
        if not check_id:
            problems.append("A control registry entry has no check_id.")
            continue
        if check_id in controls:
            problems.append(f"Control registry lists {check_id} more than once.")
            continue
        if entry.get("runner") not in SUPPORTED_RUNNERS:
            problems.append(
                f"Control registry entry {check_id} uses runner {entry.get('runner')!r}. Only "
                f"{', '.join(sorted(SUPPORTED_RUNNERS))} reports can be verified; record the check as NOT TESTED."
            )
            continue
        if not str(entry.get("command") or "").strip():
            problems.append(f"Control registry entry {check_id} has no command.")
            continue
        if not isinstance(tests, list) or not tests or not all(isinstance(t, str) and "::" in t for t in tests):
            problems.append(
                f"Control registry entry {check_id} must list required_tests as pytest test IDs, "
                "such as tests/test_invoices.py::test_other_user_is_denied."
            )
            continue
        minimum = entry.get("minimum_passed", len(tests))
        if type(minimum) is not int or minimum < len(tests):
            problems.append(f"Control registry entry {check_id} has a minimum_passed below its required tests.")
            continue
        if problem := pytest_command_problem(str(entry["command"])):
            problems.append(f"Control registry entry {check_id}: {problem}.")
            continue
        if problem := mutations_problem(entry.get("mutations", [])):
            problems.append(f"Control registry entry {check_id}: {problem}.")
            continue
        controls[check_id] = dict(entry, minimum_passed=minimum, mutations=list(entry.get("mutations") or []))
    return controls, problems


def mutations_problem(mutations: Any) -> str:
    """Return why a control's mutations cannot be used, or ''.

    A mutation is a reviewed, exact text replacement that weakens the control,
    such as deleting an ownership check. guardian_proof.py applies each one to a
    disposable copy of the repository and checks that the required tests fail.
    """
    if not isinstance(mutations, list):
        return "mutations must be a list"
    seen: set[str] = set()
    for mutation in mutations:
        if not isinstance(mutation, dict):
            return "every mutation must be an object"
        mutation_id = str(mutation.get("id") or "").strip()
        if not mutation_id or mutation_id in seen:
            return "every mutation needs a unique id"
        seen.add(mutation_id)
        file = str(mutation.get("file") or "")
        parts = Path(file).parts
        if not file or Path(file).is_absolute() or ".." in parts or (parts and parts[0] == ".git"):
            return f"mutation {mutation_id} needs a file path inside the repository"
        find, replace = mutation.get("find"), mutation.get("replace")
        if not isinstance(find, str) or not find or not isinstance(replace, str) or find == replace:
            return f"mutation {mutation_id} needs a non-empty find and a different replace"
        if mutation.get("equivalent") and not str(mutation.get("equivalent_reason") or "").strip():
            return f"mutation {mutation_id} is marked equivalent without equivalent_reason"
    return ""


def pytest_command_problem(command: str) -> str:
    """Return why a registry command cannot produce a pytest report, or ''."""
    try:
        argv = shlex.split(command)
    except ValueError:
        return "the command cannot be parsed"
    if not argv:
        return "the command is empty"
    name = Path(argv[0]).name
    if name == "pytest":
        rest = argv[1:]
    elif name in {"python", "python3"} and argv[1:3] == ["-m", "pytest"]:
        rest = argv[3:]
    else:
        return "the command must start with pytest or python -m pytest"
    if information_only(argv):
        return "the command asks pytest for information instead of running tests"
    if any(arg.startswith("--junitxml") or arg.startswith("--junit-xml") for arg in rest):
        return "the command must not set --junitxml; the CI runner adds it"
    return ""


def registry_file_problems(root: Path, registry: Path, controls: dict[str, dict[str, Any]]) -> list[str]:
    """Check that the registry is owned in CODEOWNERS and that its test files exist."""
    problems = []
    try:
        relative = registry.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return [f"The control registry {registry} is outside the repository."]
    owners = [root / name for name in CODEOWNERS_PATHS if (root / name).is_file()]
    listed = False
    for path in owners:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split("#", 1)[0].split()
            if len(parts) >= 2 and parts[0].lstrip("/") == relative:
                listed = True
    if not listed:
        problems.append(
            f"The control registry {relative} has no line of its own in CODEOWNERS, so a change to it may not "
            "need review. Add one, and require code-owner review."
        )
    for check_id, control in sorted(controls.items()):
        for test in control["required_tests"]:
            file = test.split("::", 1)[0]
            target = (root / file).resolve()
            if not target.is_relative_to(root.resolve()) or not target.is_file():
                problems.append(f"Control {check_id} requires {test}, but {file} is not in the repository.")
    return problems


def read_junit(report: Path, root: Path) -> dict[str, Any]:
    """Return each test's outcome from a pytest JUnit XML report."""
    try:
        tree = ElementTree.parse(report)
    except (OSError, ElementTree.ParseError) as exc:
        return {"problem": f"the test report cannot be read: {exc}"}
    outcomes: dict[str, str] = {}
    for case in tree.iter("testcase"):
        classname = case.get("classname") or ""
        name = case.get("name") or ""
        if case.find("failure") is not None or case.find("error") is not None:
            outcome = "failed"
        elif case.find("skipped") is not None:
            outcome = "skipped"
        else:
            outcome = "passed"
        outcomes[_test_id(classname, name, root)] = outcome
    counts = {key: sum(1 for value in outcomes.values() if value == key) for key in ("passed", "failed", "skipped")}
    return {"format": "junit", "tests": outcomes, "counts": counts}


def _test_id(classname: str, name: str, root: Path) -> str:
    """Find the module file for a JUnit classname, trying the longest prefix first."""
    parts = classname.split(".")
    for size in range(len(parts), 0, -1):
        candidate = "/".join(parts[:size]) + ".py"
        if (root / candidate).is_file():
            return "::".join([candidate, *parts[size:], name])
    return "::".join([classname, name])


def control_reasons(
    document: dict[str, Any],
    controls: dict[str, dict[str, Any]],
    critical_ids: set[str],
    evidence: dict[str, Any] | None,
) -> list[str]:
    """Compare passing checks with the registry and, in CI, with the test report."""
    reasons = []
    runs: dict[str, dict[str, Any]] = {}
    for run in (evidence or {}).get("runs") or []:
        if isinstance(run, dict):
            for item_id in run.get("ids") or []:
                runs[str(item_id)] = run
    for check in document.get("mandatory_checks") or []:
        check_id = str(check.get("id") or "")
        if check.get("status") != "PASS" or check.get("evidence_type") != "runtime":
            continue
        control = controls.get(check_id)
        if control is None:
            if check_id in critical_ids:
                reasons.append(
                    f"{check_id} is a critical check with no entry in the control registry, so no reviewed test "
                    "is bound to it."
                )
            continue
        if str(check.get("command") or "").strip() != control["command"].strip():
            reasons.append(f"{check_id} records a command that is not the one in the control registry.")
            continue
        if evidence is None:
            continue
        report = (runs.get(check_id) or {}).get("test_report")
        if not isinstance(report, dict):
            reasons.append(f"{check_id}: CI recorded no test report, so the required tests are not shown to have run.")
            continue
        if report.get("problem"):
            reasons.append(f"{check_id}: {report['problem']}.")
            continue
        outcomes = report.get("tests") or {}
        counts = report.get("counts") or {}
        if not outcomes:
            reasons.append(f"{check_id}: the test report shows that no tests ran.")
            continue
        missing = [test for test in control["required_tests"] if test not in outcomes]
        not_passed = [f"{test} {outcomes[test]}" for test in control["required_tests"] if outcomes.get(test) not in (None, "passed")]
        if missing:
            reasons.append(f"{check_id}: required tests did not run: {', '.join(missing)}.")
        if not_passed:
            reasons.append(f"{check_id}: required tests did not pass: {', '.join(not_passed)}.")
        if not missing and not not_passed and int(counts.get("passed") or 0) < control["minimum_passed"]:
            reasons.append(f"{check_id}: fewer than {control['minimum_passed']} tests passed.")
    return reasons


def proof_reasons(
    proof: Any, controls: dict[str, dict[str, Any]], current: set[str], registry_sha256: str
) -> list[str]:
    """Require that each control's tests caught every weakened version of it.

    proof is the file written by guardian_proof.py. Every control in the
    registry needs at least one mutation that its tests killed, no surviving
    mutation, and no run that failed to execute. Mutations marked equivalent
    are reported, never counted as killed.
    """
    if not isinstance(proof, dict) or proof.get("schema_version") != "1.0":
        return ["The proof file is not a version 1.0 guardian_proof.py result."]
    reasons = []
    if str(proof.get("commit") or "") not in current:
        reasons.append(f"The proof was produced at {proof.get('commit') or 'no commit'}, not on the commit under review.")
    if proof.get("registry_sha256") != registry_sha256:
        reasons.append("The control registry changed after the proof was produced. Run guardian_proof.py again.")
    results = proof.get("controls") or {}
    for check_id in sorted(controls):
        entry = results.get(check_id)
        if not isinstance(entry, dict):
            reasons.append(f"{check_id}: the proof has no result for this control.")
            continue
        mutations = [m for m in entry.get("mutations") or [] if isinstance(m, dict)]
        survived = [m["id"] for m in mutations if m.get("status") == "survived"]
        broken = [m["id"] for m in mutations if m.get("status") == "execution_failure"]
        killed = [m for m in mutations if m.get("status") == "killed"]
        if entry.get("status") == "baseline_failed":
            reasons.append(f"{check_id}: the required tests do not all pass on the unchanged code, so nothing was proven.")
        elif survived:
            reasons.append(
                f"{check_id}: the tests still passed with the control weakened ({', '.join(survived)}). "
                "Add a test that fails when this weakness is present."
            )
        elif broken:
            reasons.append(f"{check_id}: these mutations could not be checked: {', '.join(broken)}.")
        elif not killed:
            reasons.append(
                f"{check_id}: no mutation shows that its tests catch a weakened control. "
                "Add one to the registry."
            )
    return reasons
