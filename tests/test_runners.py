"""The pytest, Vitest, and Playwright adapters judge reports by the same rules."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import guardian_controls  # noqa: E402
import guardian_proof  # noqa: E402
import guardian_runners  # noqa: E402
import guardianlib  # noqa: E402
from runner_support import HAS_CHROME, HAS_NODE_TOOLS, NODE_FIXTURE, requires  # noqa: E402

INVENTORY = guardianlib.load_inventory()
ROOT_DIR = Path("/repo")


def write(directory, name, document):
    path = Path(directory) / name
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def vitest_report(tests, start=None, load_error=None):
    results = [{"name": "/repo/tests/payments.test.js", "status": "passed", "message": "", "assertionResults": tests}]
    if load_error:
        results.append({"name": "/repo/tests/broken.test.js", "status": "failed", "message": load_error,
                        "assertionResults": []})
    return {"startTime": int((start or time.time()) * 1000), "testResults": results}


def vitest_test(title, status="passed", messages=()):
    return {"ancestorTitles": ["upgrade"], "title": title, "status": status, "failureMessages": list(messages)}


def playwright_report(tests, start="2099-01-01T00:00:00.000Z", errors=()):
    specs = [{"title": title, "file": "invoices.spec.ts", "tests": [test]} for title, test in tests]
    return {
        "config": {"rootDir": "/repo/e2e"},
        "stats": {"startTime": start},
        "errors": [{"message": message} for message in errors],
        "suites": [{"title": "invoices.spec.ts", "file": "invoices.spec.ts", "specs": [],
                    "suites": [{"title": "invoices", "specs": specs, "suites": []}]}],
    }


def playwright_test(status="expected", results=(("passed", None),), project="chromium", expected="passed"):
    return {
        "projectName": project, "status": status, "expectedStatus": expected,
        "results": [{"status": s, "retry": i, **({"error": {"message": m}} if m else {})}
                    for i, (s, m) in enumerate(results)],
    }


class VitestAdapterTests(unittest.TestCase):
    def read(self, document):
        with tempfile.TemporaryDirectory() as tmp:
            return guardian_runners.read_report("vitest", write(tmp, "r.json", document), ROOT_DIR, time.time() - 5)

    def test_outcomes_are_named_by_file_and_titles(self):
        result = self.read(vitest_report([
            vitest_test("paid"),
            vitest_test("pending", "failed", ["AssertionError: expected 200 to be 402 // Object.is equality"]),
            vitest_test("crash", "failed", ["TypeError: Cannot read properties of undefined (reading 'id')"]),
            vitest_test("retried", "passed", ["AssertionError: expected 1 to be 2"]),
            vitest_test("later", "skipped"),
            vitest_test("someday", "todo"),
        ]))
        prefix = "tests/payments.test.js::upgrade > "
        self.assertEqual(result["tests"], {
            prefix + "paid": "passed", prefix + "pending": "failed", prefix + "crash": "error",
            prefix + "retried": "flaky", prefix + "later": "skipped", prefix + "someday": "skipped",
        })
        self.assertEqual(result["runner"], "vitest")

    def test_file_that_cannot_load_is_reported(self):
        result = self.read(vitest_report([vitest_test("paid")], load_error="Cannot find module './nope.js'"))
        self.assertEqual(result["load_errors"], ["tests/broken.test.js: Cannot find module './nope.js'"])

    def test_report_from_before_the_run_does_not_count(self):
        result = self.read(vitest_report([vitest_test("paid")], start=time.time() - 3600))
        self.assertIn("not from this run", result["problem"])

    def test_missing_or_malformed_report_is_a_problem(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = guardian_runners.read_report("vitest", Path(tmp) / "none.json", ROOT_DIR)
            bad = Path(tmp) / "bad.json"
            bad.write_text("[]", encoding="utf-8")
            malformed = guardian_runners.read_report("vitest", bad, ROOT_DIR)
        self.assertIn("wrote no test report", missing["problem"])
        self.assertIn("not a JSON object", malformed["problem"])


class PlaywrightAdapterTests(unittest.TestCase):
    def read(self, document):
        with tempfile.TemporaryDirectory() as tmp:
            return guardian_runners.read_report("playwright", write(tmp, "r.json", document), ROOT_DIR, time.time() - 5)

    def test_outcomes_name_the_project(self):
        expect_failure = "Error: \x1b[2mexpect(\x1b[22mreceived).toBe(expected)"
        result = self.read(playwright_report([
            ("owner", playwright_test()),
            ("owner api", playwright_test(project="api")),
            ("other", playwright_test("unexpected", [("failed", expect_failure)])),
            ("crash", playwright_test("unexpected", [("failed", "Error: browserType.launch: Executable doesn't exist")])),
            ("slow", playwright_test("unexpected", [("timedOut", "Test timeout of 30000ms exceeded.")])),
            ("retried", playwright_test("flaky", [("failed", expect_failure), ("passed", None)])),
            ("later", playwright_test("skipped", [("skipped", None)])),
            ("known bug", playwright_test(expected="failed")),
        ]))
        prefix = "e2e/invoices.spec.ts::"
        self.assertEqual(result["tests"], {
            prefix + "[chromium] invoices > owner": "passed",
            prefix + "[api] invoices > owner api": "passed",
            prefix + "[chromium] invoices > other": "failed",
            prefix + "[chromium] invoices > crash": "error",
            prefix + "[chromium] invoices > slow": "error",
            prefix + "[chromium] invoices > retried": "flaky",
            prefix + "[chromium] invoices > later": "skipped",
            prefix + "[chromium] invoices > known bug": "skipped",
        })

    def test_pass_after_a_retry_is_flaky_even_when_reported_as_expected(self):
        result = self.read(playwright_report([
            ("owner", playwright_test(results=[("failed", "Error: expect(x)"), ("passed", None)]))]))
        self.assertEqual(list(result["tests"].values()), ["flaky"])

    def test_report_from_before_the_run_does_not_count(self):
        result = self.read(playwright_report([("owner", playwright_test())], start="2001-01-01T00:00:00.000Z"))
        self.assertIn("not from this run", result["problem"])

    def test_global_errors_are_reported(self):
        result = self.read(playwright_report([], errors=["Error: Cannot find module 'missing'"]))
        self.assertEqual(result["load_errors"], ["Error: Cannot find module 'missing'"])
        self.assertEqual(result["tests"], {})

    def test_same_id_twice_keeps_the_worst_outcome(self):
        result = self.read(playwright_report([
            ("owner", playwright_test()), ("owner", playwright_test("unexpected", [("failed", "Error: expect(a)")]))]))
        self.assertEqual(list(result["tests"].values()), ["failed"])


class CommandTests(unittest.TestCase):
    def problem(self, runner, command):
        return guardian_controls.command_problem(runner, command)

    def test_accepted_commands(self):
        for runner, command in (
            ("vitest", "node_modules/.bin/vitest run tests/payments.test.js"),
            ("vitest", "web/node_modules/.bin/vitest run --root web"),
            ("playwright", "node_modules/.bin/playwright test --project=chromium"),
            ("pytest", "python -m pytest -q tests"),
        ):
            self.assertEqual(self.problem(runner, command), "", command)

    def test_rejected_commands(self):
        local = "must start with node_modules/.bin/"
        for runner, command, expected in (
            ("vitest", "npx vitest run", local),
            ("vitest", "npx --no vitest run", local),
            ("vitest", "npm exec vitest run", local),
            ("vitest", "vitest run", local),
            ("vitest", "/usr/lib/node_modules/.bin/vitest run", local),
            ("vitest", "src/node_modules_fake/vitest run", local),
            ("vitest", "node_modules/.bin/vitest", "vitest run"),
            ("vitest", "node_modules/.bin/vitest list", "vitest run"),
            ("vitest", "node_modules/.bin/vitest run --reporter=verbose", "--reporter"),
            ("vitest", "node_modules/.bin/vitest run --outputFile.json=x.json", "--outputFile"),
            ("vitest", "node_modules/.bin/vitest run -u", "snapshots"),
            ("vitest", "node_modules/.bin/vitest run --watch", "waits for input"),
            ("vitest", "node_modules/.bin/vitest run --version", "information"),
            ("playwright", "node_modules/.bin/playwright install", "playwright test"),
            ("playwright", "node_modules/.bin/playwright test --reporter=line", "--reporter"),
            ("playwright", "node_modules/.bin/playwright test --ui", "waits for input"),
            ("playwright", "node_modules/.bin/playwright test --update-snapshots", "snapshots"),
            ("playwright", "node_modules/.bin/playwright test --list", "information"),
            ("pytest", "node_modules/.bin/vitest run", "pytest"),
            ("jest", "jest", "not a supported runner"),
        ):
            self.assertIn(expected, self.problem(runner, command), command)

    def test_registry_checks_test_ids_for_the_runner(self):
        def entry(runner, command, tests):
            return {"schema_version": "1.0", "controls": [
                {"check_id": "ownership", "runner": runner, "command": command, "required_tests": tests}]}

        good = entry("playwright", "node_modules/.bin/playwright test", ["e2e/a.spec.ts::[chromium] invoices > owner"])
        self.assertEqual(guardian_controls.load_registry_document(good)[1], [])
        for document in (
            entry("vitest", "node_modules/.bin/vitest run", ["tests/test_a.py::test_x"]),
            entry("vitest", "node_modules/.bin/vitest run", ["owner can read"]),
            entry("pytest", "pytest", ["tests/a.test.ts::owner"]),
        ):
            controls, problems = guardian_controls.load_registry_document(document)
            self.assertEqual(controls, {})
            self.assertIn("required_tests must be", problems[0])

    def test_report_from_another_runner_is_no_go(self):
        command = "node_modules/.bin/playwright test"
        test_id = "e2e/a.spec.ts::[chromium] invoices > owner"
        controls, _ = guardian_controls.load_registry_document({"schema_version": "1.0", "controls": [
            {"check_id": "ownership", "runner": "playwright", "command": command, "required_tests": [test_id]}]})
        document = {"mandatory_checks": [
            {"id": "ownership", "status": "PASS", "evidence_type": "runtime", "command": command}]}
        for runner, expected in (("playwright", []), ("vitest", ["a vitest report"])):
            report = {"runner": runner, "tests": {test_id: "passed"}, "counts": {"passed": 1}}
            evidence = {"runs": [{"ids": ["ownership"], "test_report": report}]}
            reasons = guardian_controls.control_reasons(document, controls, {"ownership"}, evidence)
            self.assertEqual(len(reasons), len(expected), reasons)
            for text in expected:
                self.assertIn(text, reasons[0])

    def test_committed_example_registry_is_valid(self):
        controls, problems = guardian_controls.load_registry(NODE_FIXTURE / "guardian-checks.json")
        self.assertEqual(problems, [])
        self.assertEqual({c["runner"] for c in controls.values()}, {"vitest", "playwright"})


class ProofClassificationTests(unittest.TestCase):
    CONTROL = {"required_tests": ["a::one", "a::two"]}

    def classify(self, tests):
        return guardian_proof.classify(self.CONTROL, {"timed_out": False, "report": {"tests": tests}})

    def test_only_an_assertion_failure_is_a_kill(self):
        self.assertEqual(self.classify({"a::one": "failed", "a::two": "error"})[0], "killed")
        for outcome in ("error", "flaky", "skipped"):
            status, reason = self.classify({"a::one": outcome, "a::two": "passed"})
            self.assertEqual(status, "execution_failure", outcome)
            self.assertIn(f"a::one {outcome}", reason)

    def test_unrelated_failures_never_kill(self):
        status, reason = self.classify({"a::one": "passed", "a::two": "passed", "b::other": "failed"})
        self.assertEqual(status, "survived")
        self.assertIn("b::other", reason)


def git(repo, *arguments):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *arguments],
                   check=True, capture_output=True)


def head(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()


def build_node_repo(target, registry=None):
    """Copy the Node fixture into a new repository, linked to the installed packages."""
    shutil.copytree(NODE_FIXTURE, target,
                    ignore=shutil.ignore_patterns("node_modules", "test-results", "playwright-report"))
    (target / "node_modules").symlink_to(NODE_FIXTURE / "node_modules", target_is_directory=True)
    (target / ".gitignore").write_text("node_modules\ntest-results/\nplaywright-report/\n", encoding="utf-8")
    (target / ".github").mkdir()
    (target / ".github" / "CODEOWNERS").write_text("/guardian-checks.json @org/release\n", encoding="utf-8")
    if registry is not None:
        (target / "guardian-checks.json").write_text(json.dumps(registry), encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(target)], check=True)
    git(target, "add", "-A")
    git(target, "commit", "-q", "-m", "app")
    return target / "guardian-checks.json"


def run_proof(registry, out):
    completed = subprocess.run([sys.executable, str(ROOT / "scripts" / "guardian_proof.py"), str(registry),
                                "--out", str(out), "--timeout", "300"], capture_output=True, text=True)
    if completed.returncode != 0:
        raise AssertionError(completed.stdout + completed.stderr)
    return json.loads((out / "proof.json").read_text(encoding="utf-8"))


@requires(HAS_NODE_TOOLS and HAS_CHROME,
          "need Node, Chrome, and `npm ci --prefix tests/fixtures/node-app` to run Vitest and Playwright")
class NodeEndToEndTests(unittest.TestCase):
    """Real Vitest and Playwright runs, through ci_evidence.py, guardian_proof.py, and the gate."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        cls.repo = cls.base / "app"
        cls.registry = build_node_repo(cls.repo)
        cls.proof = run_proof(cls.registry, cls.base / "proof")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def env(self):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GITHUB_")}
        environment["GITHUB_RUN_ID"] = "1"
        return environment

    def audit(self):
        """An audit whose three controlled checks pass with the registry's commands."""
        commit = head(self.repo)
        controls = {c["check_id"]: c for c in json.loads(self.registry.read_text(encoding="utf-8"))["controls"]}
        checks = []
        for item in INVENTORY:
            control = controls.get(item["id"])
            if control:
                checks.append({"id": item["id"], "status": "PASS", "critical": item["critical"],
                               "evidence_type": "runtime", "commit": commit, "command": control["command"],
                               "exit_code": 0, "observed": "passed", "executed_at": "2026-12-15T09:00:00Z"})
            else:
                checks.append({"id": item["id"], "status": "NOT APPLICABLE", "critical": item["critical"],
                               "evidence_type": "none", "justification": "Not part of this fixture.",
                               "approved_by": "A. Reviewer"})
        path = self.repo / "docs" / "audits" / "audit-result.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"schema_version": "1.1", "commit": commit, "environment": "local",
                                    "executed_at": "2026-12-15T09:00:00Z", "findings": [],
                                    "mandatory_checks": checks, "accepted_risks": []}), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "audit")
        return path

    def test_every_weakened_control_is_caught_by_an_assertion(self):
        statuses = {check_id: entry["status"] for check_id, entry in self.proof["controls"].items()}
        self.assertEqual(statuses, {"ownership": "proven", "admin-operations": "proven",
                                    "payment-verification": "proven"})
        self.assertEqual(self.proof["summary"], {"killed": 5})
        self.assertEqual(self.proof["linked_packages"], ["node_modules"])

    def test_proof_leaves_the_repository_unchanged(self):
        status = subprocess.run(["git", "-C", str(self.repo), "status", "--porcelain"], capture_output=True,
                                text=True, check=True).stdout
        self.assertEqual(status, "")
        self.assertIn("payment.status", (self.repo / "src" / "payments.js").read_text(encoding="utf-8"))

    def test_ci_evidence_and_gate_accept_the_reports(self):
        audit = self.audit()
        out = self.base / "evidence"
        subprocess.run([sys.executable, str(ROOT / "scripts" / "ci_evidence.py"), str(audit), "--out", str(out),
                        "--controls", str(self.registry)], env=self.env(), capture_output=True, check=True,
                       cwd=self.repo)
        evidence = json.loads((out / "ci-evidence.json").read_text(encoding="utf-8"))
        reports = {run["ids"][0]: run["test_report"] for run in evidence["runs"]}
        self.assertEqual(reports["ownership"]["runner"], "playwright")
        self.assertEqual(reports["ownership"]["counts"]["passed"], 2)
        self.assertEqual(reports["admin-operations"]["counts"]["passed"], 3)
        self.assertEqual(reports["payment-verification"]["counts"]["passed"], 4)
        proof = run_proof(self.registry, self.base / "proof-after-audit")
        completed = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "release_gate.py"), str(audit), "--ci-evidence",
             str(out / "ci-evidence.json"), "--controls", str(self.registry), "--proof",
             str(self.base / "proof-after-audit" / "proof.json")],
            env=self.env(), capture_output=True, text=True, cwd=self.repo)
        self.assertEqual(completed.stdout.splitlines()[0], "GO", completed.stdout + completed.stderr)
        self.assertEqual(proof["summary"], {"killed": 5})

    def test_crashes_missing_browsers_and_weak_tests_are_not_kills(self):
        document = json.loads((NODE_FIXTURE / "guardian-checks.json").read_text(encoding="utf-8"))
        controls = {c["check_id"]: c for c in document["controls"]}
        ownership = dict(controls["ownership"], mutations=[{
            "id": "browser-missing", "file": "playwright.config.js",
            "find": 'channel: "chrome"', "replace": 'channel: "chrome", launchOptions: { executablePath: "/nonexistent/chrome" }'}])
        payment = dict(controls["payment-verification"], required_tests=controls["payment-verification"]["required_tests"][:1],
                       mutations=[
                           controls["payment-verification"]["mutations"][0],
                           {"id": "syntax", "file": "src/payments.js", "find": "export function confirmUpgrade(",
                            "replace": "export function confirmUpgrade(("},
                           {"id": "crash", "file": "src/payments.js", "find": "  if (!user) return { status: 401 };\n",
                            "replace": "  if (!user) return { status: 401 };\n  user.plan.trim();\n"},
                       ])
        repo = self.base / "variant"
        registry = build_node_repo(repo, {"schema_version": "1.0", "controls": [ownership, payment]})
        proof = run_proof(registry, self.base / "variant-proof")
        mutations = {m["id"]: m for entry in proof["controls"].values() for m in entry["mutations"]}
        self.assertEqual(mutations["browser-missing"]["status"], "execution_failure")
        self.assertIn("[chromium] invoices > owner sees their invoice error", mutations["browser-missing"]["reason"])
        self.assertEqual(mutations["accept-pending-payment"]["status"], "survived")
        self.assertIn("unrelated tests failed", mutations["accept-pending-payment"]["reason"])
        self.assertEqual(mutations["syntax"]["status"], "execution_failure")
        self.assertIn("did not run", mutations["syntax"]["reason"])
        self.assertEqual(mutations["crash"]["status"], "execution_failure")
        self.assertIn("succeeded payment upgrades the plan error", mutations["crash"]["reason"])


if __name__ == "__main__":
    unittest.main()
