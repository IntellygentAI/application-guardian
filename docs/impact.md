# Guardian Impact: what to test again

A change to the invoice code should not mean re-checking payments, and a change to a shared helper should mean re-checking everything that uses it. `scripts/guardian_impact.py` compares two commits and lists the controls the change affects, the commands to run again, and the mutations to prove again.

## Map each control to its files

Add `sources` to each control in `guardian-checks.json`: the files the control depends on, as paths or patterns from the repository root.

```json
{
  "schema_version": "1.0",
  "impact_ignore": ["docs/**", "*.md"],
  "controls": [
    {
      "check_id": "ownership",
      "runner": "pytest",
      "command": "python -m pytest -q tests/test_invoices.py",
      "required_tests": ["tests/test_invoices.py::test_other_user_cannot_read_invoice"],
      "sources": ["src/invoices.py", "src/auth/**"]
    }
  ]
}
```

- `*` and `?` stay within a folder, and `**` crosses folders. `src/payments/` means everything under that folder.
- A pattern with no `/`, such as `*.md`, matches that name in any folder.
- One file can belong to several controls. A shared helper should be listed under each control that relies on it.
- `impact_ignore` lists files that cannot change any control, such as documentation.

## Run it

```bash
python <skill>/scripts/guardian_impact.py guardian-checks.json --base origin/main
```

```text
3 changed file(s) between origin/main and HEAD.
ownership: affected
  changed files it depends on: src/invoices.py
payment-verification: not affected
Run again:
  python -m pytest -q tests/test_invoices.py
```

Add `--worktree` to count uncommitted and untracked files, and `--json impact.json` for the full result.

## When it marks more

Impact is meant to be wrong only in the safe direction. A control is affected when a changed file is:

- one of its `sources`, a required test file, or a file one of its mutations edits
- something every control depends on: the registry, a dependency manifest or lockfile (`package.json`, `package-lock.json`, `pyproject.toml`, `requirements*.txt` and others), test runner configuration (`conftest.py`, `pytest.ini`, `vitest.config.*`, `playwright.config.*`, `tsconfig*.json`), or a CI workflow
- not mapped by any control and not in `impact_ignore`. Nothing says what depends on it, so every control is affected

A control with no `sources` is affected by any change outside `impact_ignore`. Renames count both the old and the new path. The audit reports in `docs/audits/` never count.

## What it does not do

- **It does not change what the release gate accepts.** The gate still needs every check to pass on the commit under review. Impact tells the agent and the reviewer where to look first and which tests to run while working; the release run still runs them all.
- **It does not read imports.** Dependencies come only from the `sources` you list, reviewed like the rest of the registry. A file a control relies on but does not list is a gap, and the unmapped rule only catches it when no other control lists that file.
