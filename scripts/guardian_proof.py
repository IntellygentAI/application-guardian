#!/usr/bin/env python3
"""Check that the reviewed tests for each control catch a weakened control.

A test that passes proves little if it would also pass with the control
removed. For every control in the registry that lists mutations, this script:

1. Copies the committed files at HEAD into a disposable folder. The working
   tree, the index, and the repository's Git data are never changed.
2. Runs the control's command on the unchanged copy. Every required test must
   pass; otherwise the control is recorded as baseline_failed.
3. For each mutation, applies one exact text replacement that weakens the
   control, such as deleting an ownership check, runs the command again with a
   pytest report, and records the outcome:

   killed             a required test failed: the tests caught the weakness
   survived           every required test still passed: the tests missed it
   execution_failure  the mutation did not apply once, the report is missing,
                      or a required test did not run or was skipped
   equivalent         marked equivalent in the registry, with a reason; not run

A failure in a test that is not in required_tests never counts as a kill.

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
from pathlib import Path

from ci_evidence import KEPT_ENVIRONMENT, now, run
from guardian_controls import load_registry, read_junit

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


def run_tests(control: dict, copy: Path, out: Path, name: str, timeout: int, environment: dict) -> dict:
    """Run the control's command in the copy with a fresh pytest report."""
    report = out / "reports" / f"{name}.xml"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.unlink(missing_ok=True)
    argv = [*shlex.split(control["command"]), "-p", "no:cacheprovider", f"--junitxml={report}"]
    if argv[0] in {"python", "python3"}:
        argv[0] = sys.executable
    result = run(argv, copy, out / "logs" / f"{name}.log", timeout, environment)
    tests = read_junit(report, copy) if report.is_file() else {"problem": "pytest wrote no test report"}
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
    skipped = [test for test in required if tests.get(test) == "skipped"]
    if missing or skipped:
        return "execution_failure", f"required tests did not run: {', '.join(missing + skipped)}"
    unrelated = sorted(test for test, result in tests.items() if result == "failed")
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
