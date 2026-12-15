"""Guardian Impact lists the controls a change affects, and errs towards listing more."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import guardian_impact  # noqa: E402

SCRIPT = ROOT / "scripts" / "guardian_impact.py"


def control(check_id, test_file, sources=None, mutation_file=None):
    entry = {"check_id": check_id, "runner": "pytest", "command": f"python -m pytest -q {test_file}",
             "required_tests": [f"{test_file}::test_denied"]}
    if sources is not None:
        entry["sources"] = sources
    if mutation_file:
        entry["mutations"] = [{"id": "m", "file": mutation_file, "find": "check", "replace": "pass"}]
    return entry


REGISTRY = {
    "schema_version": "1.0",
    "impact_ignore": ["docs/**", "*.md"],
    "controls": [
        control("ownership", "tests/test_invoices.py", ["src/invoices.py", "src/auth/**"], "src/invoices.py"),
        control("payment-verification", "tests/test_payments.py", ["src/payments/"]),
    ],
}


def git(repo, *arguments):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *arguments],
                   check=True, capture_output=True)


class PatternTests(unittest.TestCase):
    def test_patterns(self):
        cases = [
            ("src/invoices.py", "src/invoices.py", True),
            ("src/*.py", "src/invoices.py", True),
            ("src/*.py", "src/auth/session.py", False),
            ("src/**", "src/auth/session.py", True),
            ("src/**/*.py", "src/invoices.py", True),
            ("src/**/*.py", "src/auth/deep/session.py", True),
            ("src/payments/", "src/payments/stripe.py", True),
            ("src/payments/", "src/payments_old.py", False),
            ("*.md", "docs/guide/intro.md", True),
            ("conftest.py", "tests/security/conftest.py", True),
            ("src/invoices.py", "src/invoices.pyc", False),
            ("src/inv?ices.py", "src/invoices.py", True),
        ]
        for pattern, path, expected in cases:
            self.assertEqual(guardian_impact.matches(path, [pattern]), expected, (pattern, path))

    def test_bad_patterns(self):
        for pattern in ("", "/etc/passwd", "../outside/**", "src\\win.py", 3):
            self.assertTrue(guardian_impact.pattern_problem(pattern), pattern)


class AnalyseTests(unittest.TestCase):
    def affected(self, changes, document=REGISTRY):
        result = guardian_impact.analyse(document, "guardian-checks.json", changes)
        return set(result["affected"]), result

    def test_change_to_one_controls_source_affects_only_that_control(self):
        affected, result = self.affected(["src/invoices.py"])
        self.assertEqual(affected, {"ownership"})
        self.assertEqual(result["commands"], ["python -m pytest -q tests/test_invoices.py"])
        self.assertEqual(result["controls"]["ownership"]["mutations"], ["m"])

    def test_folder_and_glob_sources(self):
        self.assertEqual(self.affected(["src/auth/session.py"])[0], {"ownership"})
        self.assertEqual(self.affected(["src/payments/refunds.py"])[0], {"payment-verification"})

    def test_required_test_file_affects_its_control(self):
        self.assertEqual(self.affected(["tests/test_payments.py"])[0], {"payment-verification"})

    def test_ignored_files_affect_nothing(self):
        affected, result = self.affected(["docs/setup.md", "README.md"])
        self.assertEqual(affected, set())
        self.assertEqual(result["ignored_files"], ["docs/setup.md", "README.md"])
        self.assertEqual(result["commands"], [])

    def test_audit_reports_never_count(self):
        self.assertEqual(self.affected(["docs/audits/audit-result.json"], dict(REGISTRY, impact_ignore=[]))[0], set())

    def test_unmapped_change_affects_every_control(self):
        affected, result = self.affected(["src/utils/money.py"])
        self.assertEqual(affected, {"ownership", "payment-verification"})
        self.assertEqual(result["unmapped_files"], ["src/utils/money.py"])
        self.assertIn("no control maps", result["controls"]["payment-verification"]["reasons"][0])

    def test_shared_files_affect_every_control(self):
        for path in ("package-lock.json", "web/package.json", "requirements-dev.txt", "tests/conftest.py",
                     "playwright.config.ts", "pyproject.toml", ".github/workflows/tests.yml", "guardian-checks.json"):
            affected, result = self.affected([path])
            self.assertEqual(affected, {"ownership", "payment-verification"}, path)
            self.assertEqual(result["shared_files"], [path], path)

    def test_control_without_sources_is_affected_by_any_counted_change(self):
        document = dict(REGISTRY, controls=[*REGISTRY["controls"], control("admin-operations", "tests/test_admin.py")])
        self.assertEqual(self.affected(["src/invoices.py"], document)[0], {"ownership", "admin-operations"})
        self.assertEqual(self.affected(["docs/setup.md"], document)[0], set())

    def test_bad_sources_and_ignore_entries_are_reported(self):
        document = dict(REGISTRY, impact_ignore=["/abs"], controls=[control("ownership", "tests/t.py", ["../x"])])
        problems = " ".join(self.affected(["src/x.py"], document)[1]["registry_problems"])
        self.assertIn("impact_ignore entry", problems)
        self.assertIn("sources entry", problems)

    def test_example_registry_maps_the_node_fixture(self):
        document = json.loads((ROOT / "tests" / "fixtures" / "node-app" / "guardian-checks.json").read_text(encoding="utf-8"))
        self.assertEqual(self.affected(["src/payments.js"], document)[0], {"payment-verification"})
        self.assertEqual(self.affected(["src/server.js"], document)[0], {"ownership", "admin-operations"})
        self.assertEqual(self.affected(["README.md"], document)[0], set())

    def test_no_changes_affect_nothing(self):
        self.assertEqual(self.affected([])[0], set())


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        for path in ("src/invoices.py", "src/payments/charge.py", "src/old_name.py", "tests/test_invoices.py",
                     "tests/test_payments.py", "docs/setup.md"):
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text("check\n", encoding="utf-8")
        registry = dict(REGISTRY, controls=[*REGISTRY["controls"][:1],
                                            control("payment-verification", "tests/test_payments.py",
                                                    ["src/payments/", "src/old_name.py"])])
        (self.repo / "guardian-checks.json").write_text(json.dumps(registry), encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")

    def tearDown(self):
        self.tmp.cleanup()

    def run_impact(self, *arguments):
        out = Path(self.tmp.name) / "impact.json"
        completed = subprocess.run([sys.executable, str(SCRIPT), str(self.repo / "guardian-checks.json"),
                                    *arguments, "--json", str(out)], capture_output=True, text=True)
        result = json.loads(out.read_text(encoding="utf-8")) if completed.returncode == 0 else None
        return completed, result

    def commit(self, message="change"):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", message)

    def test_committed_change_between_two_commits(self):
        (self.repo / "src" / "invoices.py").write_text("changed\n", encoding="utf-8")
        self.commit()
        completed, result = self.run_impact("--base", "HEAD~1")
        self.assertEqual(result["affected"], ["ownership"], completed.stdout)
        self.assertIn("ownership: affected", completed.stdout)
        self.assertIn("payment-verification: not affected", completed.stdout)

    def test_rename_counts_the_old_path(self):
        git(self.repo, "mv", "src/old_name.py", "docs/old_name.md")
        self.commit("rename")
        _, result = self.run_impact("--base", "HEAD~1")
        self.assertEqual(result["changed_files"], ["docs/old_name.md", "src/old_name.py"])
        self.assertEqual(result["affected"], ["payment-verification"])

    def test_uncommitted_files_count_only_with_worktree(self):
        (self.repo / "src" / "payments" / "refund.py").write_text("new\n", encoding="utf-8")
        _, without = self.run_impact("--base", "HEAD")
        _, with_worktree = self.run_impact("--base", "HEAD", "--worktree")
        self.assertEqual(without["affected"], [])
        self.assertEqual(with_worktree["affected"], ["payment-verification"])

    def test_unknown_base_exits_2(self):
        completed, _ = self.run_impact("--base", "no-such-branch")
        self.assertEqual(completed.returncode, 2)
        self.assertIn("is not a commit", completed.stderr)


if __name__ == "__main__":
    unittest.main()
