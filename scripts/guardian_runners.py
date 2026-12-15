"""Read each supported test runner's own report, in one shape.

The control registry, ci_evidence.py, and guardian_proof.py all use these
adapters, so pytest, Vitest, and Playwright are judged by the same rules.
Every adapter turns the runner's native report into:

    {"runner": ..., "format": ..., "tests": {test_id: outcome}, "counts": {...}}

or {"problem": "..."} when there is no usable report.

Outcomes:

    passed   ran once and passed
    failed   an assertion failed: the test noticed something wrong
    error    the test crashed, timed out, could not start a browser, or its
             setup failed; it did not reach a verdict
    flaky    failed, then passed on a retry; not evidence
    skipped  skipped, pending, todo, or expected to fail; not evidence

Test IDs are the file path from the repository root, then "::", then:

    pytest       the pytest node path, as in tests/test_app.py::test_denied
    Vitest       describe and test titles joined by " > "
    Playwright   "[project] " and then the titles joined by " > ",
                 as in e2e/invoices.spec.ts::[chromium] invoices > other user is denied

Reports are removed before each run and must start after it, so a report left
by an earlier run never counts. This is not a sandbox: the tests can still run
any code, as they can in CI.
"""

from __future__ import annotations

import json
import re
import shlex
import xml.etree.ElementTree as ElementTree
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

OUTCOMES = ("passed", "failed", "error", "flaky", "skipped")

# Arguments that make a runner print information instead of running tests.
INFORMATION_ARGUMENTS = frozenset(
    {
        "--version", "-V", "version", "--help", "-h", "help", "--collect-only", "--co",
        "--fixtures", "--markers", "--listTests", "--list", "-list", "--showConfig", "--clearCache",
    }
)

ANSI = re.compile(r"\x1b\[[0-9;]*m")

# A report may start this many seconds before the recorded start of its run,
# to allow for clocks that round.
CLOCK_SLACK = 2.0


def information_only(argv: list[str]) -> bool:
    """True when the command asks the runner for version, help, or a test list."""
    return bool(INFORMATION_ARGUMENTS & set(argv[1:]))


def _flag(arguments: list[str], names: tuple[str, ...]) -> str:
    """Return the first argument that sets one of the named options, or ''."""
    for argument in arguments:
        for name in names:
            if argument == name or argument.startswith(name + "=") or argument.startswith(name + "."):
                return argument
    return ""


def _node_runner(argv: list[str], tool: str, subcommand: str) -> tuple[list[str] | None, str]:
    """Split a Vitest or Playwright command into its arguments after the subcommand.

    The command must start the project's own install, node_modules/.bin/tool,
    so the version pinned in the lockfile runs. npx and npm exec are refused:
    even with --no they ask the registry, and they can run a copy from npm's
    cache instead of the project's.
    """
    if not argv:
        return None, "the command is empty"
    program = PurePosixPath(argv[0].replace("\\", "/"))
    name = program.name
    for suffix in (".cmd", ".exe"):
        name = name.removesuffix(suffix)
    if name != tool or not program.parent.as_posix().endswith("node_modules/.bin") or program.is_absolute():
        return None, (
            f"the command must start with node_modules/.bin/{tool}, so the project's pinned {tool} runs; "
            "npx and npm exec can use another copy"
        )
    rest = argv[1:]
    if not rest or rest[0] != subcommand:
        return None, f"the command must run {tool} {subcommand}"
    return rest[1:], ""


def _check_time(started: float | None, not_before: float | None) -> str:
    if not_before is None or started is None:
        return ""
    if started < not_before - CLOCK_SLACK:
        return "the test report started before this run, so it is not from this run"
    return ""


class Pytest:
    name = "pytest"
    format = "junit"
    suffix = ".xml"

    def command_problem(self, argv: list[str]) -> str:
        if not argv:
            return "the command is empty"
        program = Path(argv[0]).name
        if program == "pytest":
            rest = argv[1:]
        elif program in {"python", "python3"} and argv[1:3] == ["-m", "pytest"]:
            rest = argv[3:]
        else:
            return "the command must start with pytest or python -m pytest"
        if information_only(argv):
            return "the command asks pytest for information instead of running tests"
        if _flag(rest, ("--junitxml", "--junit-xml")):
            return "the command must not set --junitxml; the CI runner adds it"
        return ""

    def test_id_problem(self, test_id: str) -> str:
        file = test_id.split("::", 1)[0]
        if "::" not in test_id or not file.endswith(".py"):
            return "must be pytest test IDs, such as tests/test_invoices.py::test_other_user_is_denied"
        return ""

    def report_arguments(self, report: Path) -> tuple[list[str], dict[str, str]]:
        return [f"--junitxml={report}"], {}

    def proof_arguments(self) -> list[str]:
        return ["-p", "no:cacheprovider"]

    def read(self, report: Path, root: Path, not_before: float | None = None) -> dict[str, Any]:
        try:
            tree = ElementTree.parse(report)
        except (OSError, ElementTree.ParseError) as exc:
            return {"problem": f"the test report cannot be read: {exc}"}
        for suite in tree.iter("testsuite"):
            stamp = suite.get("timestamp")
            if stamp:
                try:
                    moment = datetime.fromisoformat(stamp)
                except ValueError:
                    continue
                started = moment.timestamp() if moment.tzinfo else None
                if problem := _check_time(started, not_before):
                    return {"problem": problem}
        outcomes: dict[str, str] = {}
        for case in tree.iter("testcase"):
            failure = case.find("failure")
            if case.find("error") is not None:
                outcome = "error"
            elif failure is not None:
                outcome = "failed" if self._assertion(failure) else "error"
            elif case.find("skipped") is not None:
                outcome = "skipped"
            else:
                outcome = "passed"
            _record(outcomes, _junit_id(case.get("classname") or "", case.get("name") or "", root), outcome)
        return _result(self, outcomes)

    @staticmethod
    def _assertion(failure: ElementTree.Element) -> bool:
        """True when pytest reports an assertion, or pytest.fail such as DID NOT RAISE."""
        lines = (failure.text or "").strip().splitlines()
        kind = lines[-1].rsplit(": ", 1)[-1].strip() if lines else ""
        if kind:
            return kind in {"AssertionError", "Failed"}
        message = failure.get("message") or ""
        return message.startswith(("assert ", "AssertionError", "Failed:"))


class Vitest:
    name = "vitest"
    format = "vitest-json"
    suffix = ".json"

    def command_problem(self, argv: list[str]) -> str:
        rest, problem = _node_runner(argv, "vitest", "run")
        if problem:
            return problem
        if information_only(argv):
            return "the command asks Vitest for information instead of running tests"
        if argument := _flag(rest, ("--reporter", "--outputFile")):
            return f"the command must not set {argument.split('=')[0]}; the CI runner adds the JSON report"
        if argument := _flag(rest, ("-u", "--update", "-w", "--watch", "--ui", "--standalone")):
            return f"{argument} changes snapshots or waits for input; run the tests once"
        return ""

    def test_id_problem(self, test_id: str) -> str:
        file, _, title = test_id.partition("::")
        if not title or file.endswith(".py"):
            return "must be Vitest test IDs, such as tests/invoices.test.ts::invoices > other user is denied"
        return ""

    def report_arguments(self, report: Path) -> tuple[list[str], dict[str, str]]:
        return ["--reporter=json", f"--outputFile={report}"], {}

    def proof_arguments(self) -> list[str]:
        # Keep Vitest's caches out of the shared node_modules folder.
        return ["--cache=false", "--fsModuleCache=false"]

    def read(self, report: Path, root: Path, not_before: float | None = None) -> dict[str, Any]:
        document = _load_json(report)
        if "problem" in document:
            return document
        start = document.get("startTime")
        if problem := _check_time(start / 1000 if isinstance(start, (int, float)) else None, not_before):
            return {"problem": problem}
        outcomes: dict[str, str] = {}
        load_errors = []
        for file_result in document.get("testResults") or []:
            if not isinstance(file_result, dict):
                continue
            file = _relative(str(file_result.get("name") or ""), root)
            assertions = file_result.get("assertionResults") or []
            if not assertions and file_result.get("status") == "failed":
                load_errors.append(f"{file}: {_first_line(file_result.get('message'))}")
            for test in assertions:
                titles = [*(test.get("ancestorTitles") or []), str(test.get("title") or "")]
                messages = test.get("failureMessages") or []
                status = test.get("status")
                if status == "passed":
                    outcome = "flaky" if messages else "passed"
                elif status == "failed":
                    outcome = "failed" if messages and _first_line(messages[0]).startswith("AssertionError") else "error"
                else:
                    outcome = "skipped"
                _record(outcomes, f"{file}::{' > '.join(titles)}", outcome)
        return _result(self, outcomes, load_errors)


class Playwright:
    name = "playwright"
    format = "playwright-json"
    suffix = ".json"

    def command_problem(self, argv: list[str]) -> str:
        rest, problem = _node_runner(argv, "playwright", "test")
        if problem:
            return problem
        if information_only(argv):
            return "the command asks Playwright for information instead of running tests"
        if argument := _flag(rest, ("--reporter",)):
            return f"the command must not set {argument.split('=')[0]}; the CI runner adds the JSON report"
        if argument := _flag(rest, ("-u", "--update-snapshots", "--ui", "--debug", "--ui-host", "--ui-port")):
            return f"{argument} changes snapshots or waits for input; run the tests once"
        return ""

    def test_id_problem(self, test_id: str) -> str:
        file, _, title = test_id.partition("::")
        if not title or file.endswith(".py"):
            return (
                "must be Playwright test IDs, such as "
                "e2e/invoices.spec.ts::[chromium] invoices > other user is denied"
            )
        return ""

    def report_arguments(self, report: Path) -> tuple[list[str], dict[str, str]]:
        return ["--reporter=json"], {"PLAYWRIGHT_JSON_OUTPUT_FILE": str(report)}

    def proof_arguments(self) -> list[str]:
        return []

    def read(self, report: Path, root: Path, not_before: float | None = None) -> dict[str, Any]:
        document = _load_json(report)
        if "problem" in document:
            return document
        stats = document.get("stats") or {}
        started = None
        try:
            started = datetime.fromisoformat(str(stats.get("startTime")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
        if problem := _check_time(started, not_before):
            return {"problem": problem}
        base = Path(str((document.get("config") or {}).get("rootDir") or root))
        outcomes: dict[str, str] = {}

        def walk(suite: dict[str, Any], titles: list[str]) -> None:
            for spec in suite.get("specs") or []:
                file = _relative(str(base / str(spec.get("file") or "")), root)
                names = " > ".join([*titles, str(spec.get("title") or "")])
                for test in spec.get("tests") or []:
                    project = str(test.get("projectName") or "")
                    label = f"[{project}] {names}" if project else names
                    _record(outcomes, f"{file}::{label}", self._outcome(test))
            for child in suite.get("suites") or []:
                walk(child, [*titles, str(child.get("title") or "")])

        for top in document.get("suites") or []:
            if isinstance(top, dict):
                walk(top, [])
        load_errors = [_first_line((error or {}).get("message")) for error in document.get("errors") or []]
        return _result(self, outcomes, load_errors)

    @staticmethod
    def _outcome(test: dict[str, Any]) -> str:
        status = test.get("status")
        results = [r for r in test.get("results") or [] if isinstance(r, dict)]
        if status == "skipped" or test.get("expectedStatus") != "passed":
            return "skipped"
        if status == "flaky":
            return "flaky"
        if status == "expected":
            return "passed" if results and all(r.get("status") == "passed" for r in results) else "flaky"
        last = results[-1] if results else {}
        if last.get("status") != "failed":
            return "error"
        message = _first_line((last.get("error") or {}).get("message"))
        return "failed" if "expect(" in message or message.startswith("AssertionError") else "error"


RUNNERS: dict[str, Any] = {runner.name: runner for runner in (Pytest(), Vitest(), Playwright())}


def adapter(name: str) -> Any:
    """Return the adapter for a runner name, or None."""
    return RUNNERS.get(name)


def split(command: str) -> list[str] | None:
    try:
        return shlex.split(command)
    except ValueError:
        return None


def read_report(runner: str, report: Path, root: Path, not_before: float | None = None) -> dict[str, Any]:
    """Read a native report with the named runner's adapter."""
    tool = adapter(runner)
    if tool is None:
        return {"problem": f"{runner} reports cannot be read"}
    if not report.is_file():
        return {"problem": f"{runner} wrote no test report"}
    return tool.read(report, root, not_before)


def _load_json(report: Path) -> dict[str, Any]:
    try:
        document = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {"problem": f"the test report cannot be read: {exc}"}
    if not isinstance(document, dict):
        return {"problem": "the test report is not a JSON object"}
    return document


def _first_line(text: Any) -> str:
    lines = ANSI.sub("", str(text or "")).strip().splitlines()
    return lines[0].strip() if lines else ""


def _relative(path: str, root: Path) -> str:
    """Return a path relative to the repository root, with forward slashes."""
    candidate = Path(path)
    for base in (root, root.resolve()):
        try:
            return candidate.relative_to(base).as_posix()
        except ValueError:
            pass
        try:
            return candidate.resolve().relative_to(base.resolve()).as_posix()
        except (ValueError, OSError):
            pass
    return candidate.as_posix()


def _junit_id(classname: str, name: str, root: Path) -> str:
    """Find the module file for a JUnit classname, trying the longest prefix first."""
    parts = classname.split(".")
    for size in range(len(parts), 0, -1):
        candidate = "/".join(parts[:size]) + ".py"
        if (root / candidate).is_file():
            return "::".join([candidate, *parts[size:], name])
    return "::".join([classname, name])


# A test ID seen twice keeps its worst outcome, so a passing copy cannot hide a failing one.
RANK = {"passed": 0, "skipped": 1, "flaky": 2, "error": 3, "failed": 4}


def _record(outcomes: dict[str, str], test_id: str, outcome: str) -> None:
    if RANK[outcome] >= RANK.get(outcomes.get(test_id, "passed"), 0):
        outcomes[test_id] = outcome


def _result(tool: Any, outcomes: dict[str, str], load_errors: list[str] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "runner": tool.name,
        "format": tool.format,
        "tests": outcomes,
        "counts": {key: sum(1 for value in outcomes.values() if value == key) for key in OUTCOMES},
    }
    if load_errors:
        result["load_errors"] = load_errors
    return result
