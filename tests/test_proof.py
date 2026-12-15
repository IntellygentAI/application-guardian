"""Guardian Proof: the gate trusts a control only if its tests catch a weakened copy of it."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "evals" / "benchmark"))

import guardian_controls  # noqa: E402
import guardian_proof  # noqa: E402
import guardianlib  # noqa: E402
from runner_support import HAS_PYTEST, requires  # noqa: E402

INVENTORY = guardianlib.load_inventory()
REQUIRED = ["tests/test_app.py::test_owner", "tests/test_app.py::test_other_user_denied"]
CONTROL = {"check_id": "ownership", "runner": "pytest", "command": "python -m pytest -q tests/test_app.py",
           "required_tests": REQUIRED}


def proof_for(status_by_mutation, commit="abc123", registry_sha="r1", control_status=None):
    mutations = [{"id": mid, "status": status} for mid, status in status_by_mutation.items()]
    return {"schema_version": "1.0", "commit": commit, "registry_sha256": registry_sha,
            "controls": {"ownership": {"status": control_status or "proven", "mutations": mutations}}}


def outcome(tests, problem=None, timed_out=False):
    report = {"problem": problem} if problem else {"tests": tests}
    return {"timed_out": timed_out, "report": report}


class MutationRegistryTests(unittest.TestCase):
    def test_bad_mutations_are_rejected(self):
        cases = {
            "unique id": [{"id": "", "file": "a.py", "find": "x", "replace": ""}],
            "inside the repository": [{"id": "m", "file": "../a.py", "find": "x", "replace": ""}],
            "different replace": [{"id": "m", "file": "a.py", "find": "x", "replace": "x"}],
            "without equivalent_reason": [{"id": "m", "file": "a.py", "find": "x", "replace": "", "equivalent": True}],
        }
        for expected, mutations in cases.items():
            _, problems = guardian_controls.load_registry_document(
                {"schema_version": "1.0", "controls": [dict(CONTROL, mutations=mutations)]})
            self.assertIn(expected, " ".join(problems), expected)


class ClassifyTests(unittest.TestCase):
    control = dict(CONTROL, minimum_passed=2, mutations=[])

    def test_required_test_failing_is_a_kill(self):
        status, _ = guardian_proof.classify(self.control, outcome({REQUIRED[0]: "passed", REQUIRED[1]: "failed"}))
        self.assertEqual(status, "killed")

    def test_unrelated_failure_is_not_a_kill(self):
        tests = {REQUIRED[0]: "passed", REQUIRED[1]: "passed", "tests/test_app.py::test_health": "failed"}
        status, reason = guardian_proof.classify(self.control, outcome(tests))
        self.assertEqual(status, "survived")
        self.assertIn("unrelated", reason)

    def test_missing_skipped_or_unreported_is_an_execution_failure(self):
        for case in (outcome({REQUIRED[0]: "passed"}), outcome({REQUIRED[0]: "passed", REQUIRED[1]: "skipped"}),
                     outcome({}, problem="pytest wrote no test report"), outcome({}, timed_out=True)):
            self.assertEqual(guardian_proof.classify(self.control, case)[0], "execution_failure")


class ProofGateTests(unittest.TestCase):
    controls = {"ownership": dict(CONTROL, mutations=[{"id": "m1"}])}

    def reasons(self, proof, current=("abc123",), registry_sha="r1"):
        return " ".join(guardian_controls.proof_reasons(proof, self.controls, set(current), registry_sha))

    def test_killed_mutation_passes(self):
        self.assertEqual(self.reasons(proof_for({"m1": "killed"})), "")

    def test_surviving_mutation_is_no_go(self):
        self.assertIn("still passed with the control weakened", self.reasons(proof_for({"m1": "survived"})))

    def test_execution_failure_is_no_go(self):
        self.assertIn("could not be checked", self.reasons(proof_for({"m1": "execution_failure"})))

    def test_only_equivalent_or_no_mutations_is_no_go(self):
        self.assertIn("no mutation shows", self.reasons(proof_for({"m1": "equivalent"})))
        self.assertIn("no mutation shows", self.reasons(proof_for({}, control_status="untested")))

    def test_baseline_failure_is_no_go(self):
        self.assertIn("unchanged code", self.reasons(proof_for({}, control_status="baseline_failed")))

    def test_stale_proof_or_changed_registry_is_no_go(self):
        self.assertIn("not on the commit under review", self.reasons(proof_for({"m1": "killed"}, commit="old")))
        self.assertIn("registry changed", self.reasons(proof_for({"m1": "killed"}), registry_sha="r2"))

    def test_missing_control_in_proof_is_no_go(self):
        proof = proof_for({"m1": "killed"})
        proof["controls"] = {}
        self.assertIn("no result for this control", self.reasons(proof))


@requires(HAS_PYTEST, "needs pytest to run the mutated tests")
class ProofEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import proof_pack

        cls.pack = proof_pack
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name)
        cls.results = proof_pack.run(cls.out)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_benchmark_reproduces_the_published_results(self):
        stored = ROOT / "evals" / "benchmark" / "results" / "2026-12-15-proof" / "results.json"
        self.assertEqual(self.results, json.loads(stored.read_text(encoding="utf-8")))

    def test_happy_path_suite_misses_every_weakened_control(self):
        self.assertEqual(self.results["happy-path"]["summary"], {"survived": 6})
        self.assertEqual(self.results["with-denials"]["summary"], {"killed": 6})

    def test_working_tree_is_never_changed(self):
        for suite in ("happy-path", "with-denials"):
            repo = self.out / suite
            status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--ignored"],
                                    capture_output=True, text=True, check=True).stdout
            self.assertEqual(status, "", suite)
            self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8"), self.pack.APP)

    def proof_with(self, mutation, name):
        """Run the proof on a copy of the strong suite with one extra mutation."""
        repo = self.out / name
        registry = self.pack.build_suite(repo, with_denials=True)
        document = json.loads(registry.read_text(encoding="utf-8"))
        document["controls"][0]["mutations"].append(mutation)
        registry.write_text(json.dumps(document), encoding="utf-8")
        self.pack.git(repo, "commit", "-qam", "mutation")
        evidence = self.out / f"{name}-proof"
        subprocess.run([sys.executable, str(ROOT / "scripts" / "guardian_proof.py"), str(registry),
                        "--out", str(evidence)], check=True, capture_output=True)
        entry = json.loads((evidence / "proof.json").read_text(encoding="utf-8"))["controls"]["ownership"]
        return entry, {m["id"]: m for m in entry["mutations"]}

    def test_broken_unmatched_and_equivalent_mutations_are_recorded_separately(self):
        entry, mutations = self.proof_with({"id": "syntax", "file": "src/app.py", "find": "def read_invoice(",
                                            "replace": "def read_invoice(("}, "syntax")
        self.assertEqual(mutations["syntax"]["status"], "execution_failure")
        self.assertEqual(entry["status"], "execution_failure")
        _, mutations = self.proof_with({"id": "twice", "file": "src/app.py", "find": "return 404",
                                        "replace": "return 200"}, "twice")
        self.assertIn("occurs", mutations["twice"]["reason"])
        entry, mutations = self.proof_with({"id": "same", "file": "src/app.py", "find": "    return 200\n",
                                            "replace": "    return  200\n", "equivalent": True,
                                            "equivalent_reason": "Whitespace only."}, "equivalent")
        self.assertEqual(mutations["same"]["status"], "equivalent")
        self.assertEqual(entry["status"], "proven")

    def gate(self, suite):
        repo = self.out / suite
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        command = self.pack.COMMAND
        checks = [{"id": i["id"], "status": "PASS", "critical": i["critical"], "evidence_type": "runtime",
                   "commit": head, "command": command, "exit_code": 0, "observed": "passed",
                   "executed_at": "2026-12-15T09:00:00Z"} for i in INVENTORY]
        controls = json.loads((repo / "guardian-checks.json").read_text(encoding="utf-8"))
        bound = {c["check_id"] for c in controls["controls"]}
        for check in checks:
            if check["critical"] and check["id"] not in bound:
                check.update(status="NOT APPLICABLE", evidence_type="none", justification="Not in this app.",
                             approved_by="A. Reviewer")
        audit = repo / "docs" / "audits" / "audit-result.json"
        audit.parent.mkdir(parents=True, exist_ok=True)
        audit.write_text(json.dumps({"schema_version": "1.1", "commit": head, "environment": "local",
                                     "executed_at": "2026-12-15T09:00:00Z", "findings": [],
                                     "mandatory_checks": checks, "accepted_risks": []}), encoding="utf-8")
        completed = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "release_gate.py"), str(audit),
             "--controls", str(repo / "guardian-checks.json"), "--proof", str(self.out / f"{suite}-proof" / "proof.json")],
            capture_output=True, text=True, check=False)
        audit.unlink()
        return completed

    def test_gate_blocks_tests_that_miss_the_weakness_and_passes_those_that_catch_it(self):
        weak = self.gate("happy-path")
        self.assertEqual(weak.returncode, 1, weak.stdout + weak.stderr)
        self.assertIn("remove-owner-check", weak.stdout)
        strong = self.gate("with-denials")
        self.assertEqual(strong.stdout.splitlines()[0], "GO", strong.stdout + strong.stderr)


if __name__ == "__main__":
    unittest.main()
