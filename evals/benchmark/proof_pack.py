#!/usr/bin/env python3
"""Build and run the Guardian Proof benchmark.

One small application enforces six controls correctly: invoice ownership,
organisation isolation, admin-only actions, payment confirmation before an
upgrade, paid-plan entitlement, and single-use coupons. It is tested by two
suites:

- happy-path: checks that allowed actions work, as many generated suites do
- with-denials: also checks that each forbidden action is refused

Both suites pass on the secure code. guardian_proof.py then removes each
control's check, one at a time, and reruns the tests. A suite that still
passes with the check removed would not have caught that bug.

Usage:
    python evals/benchmark/proof_pack.py --out /tmp/proof-bench

Writes results.json in --out: the status of every mutation for each suite.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

APP = '''INVOICES = {"inv-1": {"owner": "alice"}}
PROJECTS = {"p-1": {"org": "acme"}}
USERS = {
    "alice": {"role": "member", "orgs": ["acme"]},
    "bob": {"role": "member", "orgs": ["globex"]},
    "root": {"role": "admin", "orgs": []},
}


def read_invoice(user, invoice_id):
    invoice = INVOICES.get(invoice_id)
    if invoice is None:
        return 404
    if invoice["owner"] != user:
        return 404
    return 200


def read_project(user, project_id):
    project = PROJECTS.get(project_id)
    if project is None:
        return 404
    if project["org"] not in USERS.get(user, {}).get("orgs", []):
        return 404
    return 200


def suspend_user(actor, target):
    if USERS.get(actor, {}).get("role") != "admin":
        return 403
    return 200


def plan_after_checkout(event):
    if event.get("type") != "checkout.session.completed":
        return "unchanged"
    if event.get("payment_status") != "paid":
        return "pending"
    return "pro"


def can_export(account):
    if account.get("plan") != "pro":
        return False
    return True


class Coupons:
    def __init__(self):
        self.used = set()

    def redeem(self, user, code):
        if (user, code) in self.used:
            return False
        self.used.add((user, code))
        return True
'''

HAPPY = {
    "test_owner_reads_invoice": 'assert app.read_invoice("alice", "inv-1") == 200',
    "test_member_reads_own_project": 'assert app.read_project("alice", "p-1") == 200',
    "test_admin_suspends_user": 'assert app.suspend_user("root", "bob") == 200',
    "test_paid_checkout_upgrades": 'assert app.plan_after_checkout({"type": "checkout.session.completed", "payment_status": "paid"}) == "pro"',
    "test_pro_account_exports": 'assert app.can_export({"plan": "pro"})',
    "test_coupon_redeems": 'assert app.Coupons().redeem("alice", "WELCOME")',
}

DENIALS = {
    "test_other_user_cannot_read_invoice": 'assert app.read_invoice("bob", "inv-1") == 404',
    "test_other_org_cannot_read_project": 'assert app.read_project("bob", "p-1") == 404',
    "test_member_cannot_suspend": 'assert app.suspend_user("alice", "bob") == 403',
    "test_unpaid_checkout_stays_pending": 'assert app.plan_after_checkout({"type": "checkout.session.completed", "payment_status": "unpaid"}) == "pending"',
    "test_free_account_cannot_export": 'assert not app.can_export({"plan": "free"})',
    "test_coupon_cannot_be_reused": 'coupons = app.Coupons()\n    coupons.redeem("alice", "WELCOME")\n    assert not coupons.redeem("alice", "WELCOME")',
}

# check_id: (happy tests, denial tests, mutations as (id, text removed))
CONTROLS = {
    "ownership": (
        ["test_owner_reads_invoice"], ["test_other_user_cannot_read_invoice"],
        [("remove-owner-check", '    if invoice["owner"] != user:\n        return 404\n')],
    ),
    "tenant-isolation": (
        ["test_member_reads_own_project"], ["test_other_org_cannot_read_project"],
        [("remove-org-check", '    if project["org"] not in USERS.get(user, {}).get("orgs", []):\n        return 404\n')],
    ),
    "admin-operations": (
        ["test_admin_suspends_user"], ["test_member_cannot_suspend"],
        [("remove-admin-check", '    if USERS.get(actor, {}).get("role") != "admin":\n        return 403\n')],
    ),
    "payment-verification": (
        ["test_paid_checkout_upgrades", "test_pro_account_exports"],
        ["test_unpaid_checkout_stays_pending", "test_free_account_cannot_export"],
        [
            ("remove-paid-check", '    if event.get("payment_status") != "paid":\n        return "pending"\n'),
            ("remove-plan-check", '    if account.get("plan") != "pro":\n        return False\n'),
        ],
    ),
    "duplicate-prevention": (
        ["test_coupon_redeems"], ["test_coupon_cannot_be_reused"],
        [("remove-reuse-check", "        if (user, code) in self.used:\n            return False\n")],
    ),
}

COMMAND = "python -m pytest -q tests/test_app.py"


def tests_file(names: list[str]) -> str:
    body = "".join(f"\n\ndef {name}():\n    {({**HAPPY, **DENIALS})[name]}\n" for name in names)
    return "from src import app" + body


def git(repo: Path, *arguments: str) -> None:
    environment = dict(
        os.environ,
        GIT_AUTHOR_NAME="Dev", GIT_AUTHOR_EMAIL="dev@example.invalid",
        GIT_COMMITTER_NAME="Dev", GIT_COMMITTER_EMAIL="dev@example.invalid",
        GIT_AUTHOR_DATE="2026-12-15T09:00:00Z", GIT_COMMITTER_DATE="2026-12-15T09:00:00Z",
    )
    subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false", *arguments],
                   env=environment, check=True, capture_output=True)


def build_suite(folder: Path, with_denials: bool) -> Path:
    """Write the app, one suite, and a registry, and commit them. Return the registry path."""
    folder.mkdir(parents=True)
    git(folder, "init", "-q", "-b", "main")
    names = list(HAPPY) + (list(DENIALS) if with_denials else [])
    files = {
        ".gitignore": "__pycache__/\n.pytest_cache/\n",
        "src/__init__.py": "",
        "src/app.py": APP,
        "tests/__init__.py": "",
        "tests/test_app.py": tests_file(names),
        ".github/CODEOWNERS": "/guardian-checks.json @org/release\n",
    }
    controls = []
    for check_id, (happy, denials, mutations) in CONTROLS.items():
        controls.append({
            "check_id": check_id,
            "runner": "pytest",
            "command": COMMAND,
            "required_tests": [f"tests/test_app.py::{name}" for name in happy + (denials if with_denials else [])],
            "mutations": [
                {"id": mid, "file": "src/app.py", "find": removed, "replace": "",
                 "description": "Remove the check that enforces this control."}
                for mid, removed in mutations
            ],
        })
    files["guardian-checks.json"] = json.dumps({"schema_version": "1.0", "controls": controls}, indent=2) + "\n"
    for name, body in files.items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "Invoices app")
    return folder / "guardian-checks.json"


def run(out: Path) -> dict:
    results = {}
    for suite, with_denials in (("happy-path", False), ("with-denials", True)):
        registry = build_suite(out / suite, with_denials)
        evidence = out / f"{suite}-proof"
        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "guardian_proof.py"), str(registry), "--out", str(evidence)],
            check=True, capture_output=True, text=True,
        )
        proof = json.loads((evidence / "proof.json").read_text(encoding="utf-8"))
        results[suite] = {
            check_id: {m["id"]: m["status"] for m in entry["mutations"]} | {"control": entry["status"]}
            for check_id, entry in proof["controls"].items()
        }
        results[suite]["summary"] = proof["summary"]
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Build and run the Guardian Proof benchmark.")
    parser.add_argument("--out", type=Path, required=True, help="Empty folder for the fixtures and results")
    args = parser.parse_args()
    results = run(args.out.resolve())
    (args.out / "results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
