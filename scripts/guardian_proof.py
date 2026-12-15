#!/usr/bin/env python3
"""Check that the reviewed tests for each control catch a weakened control.

A test that passes proves little if it would also pass with the control
removed. For every control in the registry that lists mutations, this script:

1. Copies the committed files at HEAD into a disposable folder. The working
   tree, the index, and the repository's Git data are never changed.
2. Runs the control's command on the unchanged copy. Every required test must
   pass; otherwise the control is recorded as baseline_failed.
3. For each mutation, applies one exact text replacement that weakens the
   control, such as deleting an ownership check, runs the command again with
   the runner's native report (pytest, Vitest, or Playwright), and records the
   outcome:

   killed             a required test failed an assertion: the tests caught
                      the weakness
   survived           every required test still passed: the tests missed it
   execution_failure  the mutation did not apply once, the report is missing,
                      a required test did not run, was skipped, or passed only
                      on a retry, or the tests crashed, timed out, or could not
                      start instead of failing an assertion
   equivalent         marked equivalent in the registry, with a reason; not run

A failure in a test that is not in required_tests never counts as a kill, and
neither does a crash: a mutation that breaks the code so badly that the tests
cannot run shows nothing about whether they would catch the weakness.

Committed files are copied; installed packages are not. When the repository
has a node_modules folder beside a committed package.json, the copy links to
it so Vitest and Playwright can run. Proof turns off Vitest's caches so it
writes nothing there.

Usage:
    python scripts/guardian_proof.py guardian-checks.json --out "$RUNNER_TEMP/guardian-proof"

The mutations are written and reviewed by people, in the registry. This is not
a sandbox and not a general mutation engine: the tests run with the same rights
as in CI. Exit 0 when proof.json was written; the release gate decides.
Exit 2 when it cannot be produced.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from ci_evidence import KEPT_ENVIRONMENT, now, run
from guardian_controls import load_registry
from guardian_runners import adapter, read_report

PROOF_SCHEMA_VERSION = "1.0"


def export_head(root: Path, target: Path) -> str:
    """Write the committed files at HEAD into target and return the commit ID."""
    head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True, timeout=30
    ).stdout.strip()
    archive = subprocess.run(
        ["git", "-C", str(root), "archive", "--format=tar", head], capture_output=True, check=True, timeout=300
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        bundle.extractall(target, filter="data")
    return head


def link_packages(root: Path, copy: Path) -> list[str]:
    """Link each installed node_modules folder into the copy, beside its package.json.

    Packages are never committed, so the copy would otherwise have none. A
    folder is linked only where the copy has the same committed package.json.
    """
    linked = []
    for manifest in sorted(copy.rglob("package.json")):
        if "node_modules" in manifest.parts:
            continue
        relative = manifest.parent.relative_to(copy)
        source = root / relative / "node_modules"
        target = copy / relative / "node_modules"
        if source.is_dir() and not target.exists():
            target.symlink_to(source, target_is_directory=True)
            linked.append((relative / "node_modules").as_posix())
    return linked


def run_tests(control: dict, copy: Path, out: Path, name: str, timeout: int, environment: dict) -> dict:
    """Run the control's command in the copy with a fresh native report."""
    tool = adapter(control["runner"])
    report = out / "reports" / f"{name}{tool.suffix}"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.unlink(missing_ok=True)
    extra_arguments, extra_environment = tool.report_arguments(report)
    argv = [*shlex.split(control["command"]), *tool.proof_arguments(), *extra_arguments]
    if argv[0] in {"python", "python3"}:
        argv[0] = sys.executable
    started = time.time()
    result = run(argv, copy, out / "logs" / f"{name}.log", timeout, {**environment, **extra_environment})
    tests = read_report(control["runner"], report, copy, not_before=started)
    return {"exit_code": result["exit_code"], "timed_out": result["timed_out"], "report": tests}


def classify(control: dict, outcome: dict) -> tuple[str, str]:
    """Return the status of one mutation run and a short reason."""
    report = outcome["report"]
    if outcome["timed_out"]:
        return "execution_failure", "the tests timed out"
    if report.get("problem"):
        return "execution_failure", report["problem"]
    tests = report.get("tests") or {}
    required = control["required_tests"]
    failed = [test for test in required if tests.get(test) == "failed"]
    if failed:
        return "killed", f"caught by {', '.join(failed)}"
    missing = [test for test in required if test not in tests]
    if missing:
        return "execution_failure", f"required tests did not run: {', '.join(missing)}"
    unusable = [f"{test} {tests[test]}" for test in required if tests[test] in {"error", "flaky", "skipped"}]
    if unusable:
        return (
            "execution_failure",
            "required tests crashed, were skipped, or passed only on a retry instead of failing an "
            f"assertion: {', '.join(unusable)}",
        )
    unrelated = sorted(test for test, result in tests.items() if result in {"failed", "error"})
    if unrelated:
        return "survived", f"every required test passed; unrelated tests failed: {', '.join(unrelated)}"
    return "survived", "every required test still passed"


def prove(registry: Path, out: Path, timeout: int) -> dict:
    controls, problems = load_registry(registry)
    root = Path(
        subprocess.run(
            ["git", "-C", str(registry.parent), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, check=True, timeout=30,
        ).stdout.strip()
    ).resolve()
    environment = {name: os.environ[name] for name in KEPT_ENVIRONMENT if name in os.environ}
    environment.update({"CI": "true", "PYTHONDONTWRITEBYTECODE": "1"})
    (out / "logs").mkdir(parents=True, exist_ok=True)
    results: dict[str, dict] = {}
    with tempfile.TemporaryDirectory(prefix="guardian-proof-") as tmp:
        copy = Path(tmp) / "repo"
        copy.mkdir()
        head = export_head(root, copy)
        linked = link_packages(root, copy)
        for check_id, control in sorted(controls.items()):
            entry: dict = {"mutations": []}
            results[check_id] = entry
            runnable = [m for m in control["mutations"] if not m.get("equivalent")]
            if not control["mutations"]:
                entry["status"] = "untested"
                continue
            baseline = run_tests(control, copy, out, f"{check_id}-baseline", timeout, environment)
            tests = baseline["report"].get("tests") or {}
            if baseline["report"].get("problem") or any(tests.get(t) != "passed" for t in control["required_tests"]):
                entry["status"] = "baseline_failed"
                entry["reason"] = "the required tests do not all pass on the unchanged code"
                continue
            for mutation in control["mutations"]:
                record = {"id": mutation["id"], "file": mutation["file"]}
                entry["mutations"].append(record)
                if mutation.get("equivalent"):
                    record.update(status="equivalent", reason=mutation["equivalent_reason"])
                    continue
                target = (copy / mutation["file"]).resolve()
                if not target.is_relative_to(copy.resolve()) or not target.is_file():
                    record.update(status="execution_failure", reason=f"{mutation['file']} is not in the commit")
                    continue
                original = target.read_bytes()
                text = original.decode("utf-8", "surrogateescape")
                count = text.count(mutation["find"])
                if count != 1:
                    record.update(status="execution_failure", reason=f"the find text occurs {count} times, not once")
                    continue
                target.write_bytes(text.replace(mutation["find"], mutation["replace"]).encode("utf-8", "surrogateescape"))
                try:
                    outcome = run_tests(control, copy, out, f"{check_id}-{mutation['id']}", timeout, environment)
                finally:
                    target.write_bytes(original)
                status, reason = classify(control, outcome)
                record.update(status=status, reason=reason)
            statuses = [m["status"] for m in entry["mutations"]]
            if not runnable:
                entry["status"] = "untested"
            elif "survived" in statuses:
                entry["status"] = "survived"
            elif "execution_failure" in statuses:
                entry["status"] = "execution_failure"
            else:
                entry["status"] = "proven"
    summary: dict[str, int] = {}
    for entry in results.values():
        for mutation in entry["mutations"]:
            summary[mutation["status"]] = summary.get(mutation["status"], 0) + 1
    return {
        "schema_version": PROOF_SCHEMA_VERSION,
        "generated_by": "application-guardian guardian_proof.py",
        "generated_at": now(),
        "commit": head,
        "registry_sha256": hashlib.sha256(registry.read_bytes()).hexdigest(),
        "registry_problems": problems,
        "linked_packages": linked,
        "controls": results,
        "summary": summary,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Check that reviewed tests catch a weakened control.")
    parser.add_argument("registry", type=Path, help="Control registry (guardian-checks.json)")
    parser.add_argument("--out", type=Path, required=True, help="Folder for proof.json, outside the repository")
    parser.add_argument("--timeout", type=int, default=900, help="Seconds allowed per test run (default 900)")
    args = parser.parse_args()
    registry = args.registry.resolve()
    if not registry.is_file():
        print(f"Registry not found: {args.registry}", file=sys.stderr)
        return 2
    top = subprocess.run(
        ["git", "-C", str(registry.parent), "rev-parse", "--show-toplevel"], capture_output=True, text=True
    )
    if top.returncode != 0:
        print("The registry is not inside a Git repository.", file=sys.stderr)
        return 2
    out = args.out.resolve()
    if out.is_relative_to(Path(top.stdout.strip()).resolve()):
        print("--out must be outside the repository.", file=sys.stderr)
        return 2
    proof = prove(registry, out, args.timeout)
    target = out / "proof.json"
    target.write_text(json.dumps(proof, indent=2) + "\n", encoding="utf-8")
    for check_id, entry in proof["controls"].items():
        print(f"{check_id}: {entry['status']}")
        for mutation in entry["mutations"]:
            print(f"  {mutation['id']}: {mutation['status']} ({mutation['reason']})")
    print(f"Wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
