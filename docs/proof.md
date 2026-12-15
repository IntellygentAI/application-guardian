# Guardian Proof: test the tests

A passing security test proves little if it would also pass with the security check removed. Guardian Proof checks this directly. It removes or weakens one control at a time in a disposable copy of your code, runs the control's tests again, and records whether they noticed.

This is mutation testing, narrowed to the controls that matter for release: ownership, tenant isolation, admin actions, payment confirmation, entitlements, and single use.

## An example

An invoicing app checks that a customer can open only their own invoices. Its tests pass.

| Tests | With the check | With the check removed | What it means |
| --- | --- | --- | --- |
| "Alice can open her invoice" | pass | pass | The tests would not notice the bug. **Survived.** |
| Same, plus "Bob cannot open Alice's invoice" | pass | fail | The tests catch the bug. **Killed.** |

The first suite is the kind many generated suites contain: it checks that allowed actions work and never tries a forbidden one.

## How it works

1. You, or the agent in Fix and Verify mode, add `mutations` to a control in `guardian-checks.json`. Each one is an exact text replacement that weakens the control, reviewed like any other change to the registry.

   ```json
   {
     "check_id": "ownership",
     "runner": "pytest",
     "command": "python -m pytest -q tests/test_invoices.py",
     "required_tests": [
       "tests/test_invoices.py::test_owner_reads_invoice",
       "tests/test_invoices.py::test_other_user_cannot_read_invoice"
     ],
     "mutations": [
       {
         "id": "remove-owner-check",
         "file": "src/invoices.py",
         "find": "    if invoice.owner_id != user.id:\n        raise NotFound()\n",
         "replace": "",
         "description": "Anyone signed in can read any invoice."
       }
     ]
   }
   ```

2. Run the proof:

   ```bash
   python <skill>/scripts/guardian_proof.py guardian-checks.json --out /tmp/guardian-proof
   ```

   It copies the committed files at HEAD into a temporary folder. Your working tree, index, and Git data are never changed. For each control it runs the tests on the unchanged copy first; every required test must pass. Then it applies each mutation on its own, runs the tests with the runner's own report, restores the file, and records the result in `proof.json`. pytest, Vitest, and Playwright controls work the same way.

3. Give the result to the gate:

   ```bash
   python <skill>/scripts/release_gate.py docs/audits/audit-result.json \
     --controls guardian-checks.json --proof /tmp/guardian-proof/proof.json
   ```

## Results

| Status | Meaning | Gate |
| --- | --- | --- |
| `killed` | A required test failed an assertion with the mutation | Counts as proof |
| `survived` | Every required test still passed | NO-GO: add a test that catches this weakness |
| `execution_failure` | The find text did not occur exactly once, the code did not load, the report was missing, or a required test did not run, was skipped, passed only on a retry, or crashed, timed out, or could not start a browser instead of failing an assertion | NO-GO: nothing was shown |
| `equivalent` | Marked in the registry as not changing behaviour, with a reason. Not run | Reported, never counted as proof |
| `baseline_failed` | The required tests do not all pass on the unchanged code | NO-GO |
| `untested` | The control has no runnable mutation | NO-GO when `--proof` is given |

A failing test that is not in `required_tests` never counts as a kill. It could be failing for an unrelated reason.

Neither does a crash. If a mutation breaks the code so that a required test throws a `TypeError`, cannot import a module, or the browser fails to start, the test reached no verdict, so it shows nothing about whether it would catch the weakness. Write the mutation so the code still runs with the check missing.

With `--proof`, the gate also returns NO-GO when the proof was produced on another commit, or when the registry changed after it was produced.

## Writing good mutations

- Weaken the real check, not something next to it: delete the ownership condition, flip the role comparison, remove the "paid" test, skip the reuse check.
- Make the `find` text unique in the file. Include the surrounding line if needed.
- One mutation, one weakness. Several small mutations tell you more than one large one.
- If a mutation cannot change behaviour, mark it `"equivalent": true` with an `equivalent_reason` so a reviewer can check the claim.

## In CI

Add a step to the tests job, after the install step, and pass the result to the gate:

```yaml
      - name: Check that the tests catch weakened controls
        run: python "$GUARDIAN/scripts/guardian_proof.py" "$CONTROLS" --out "$RUNNER_TEMP/guardian/proof"
```

```yaml
      - name: Release gate
        run: python "$GUARDIAN/scripts/release_gate.py" "$AUDIT" --ci-evidence "$RUNNER_TEMP/guardian/ci-evidence.json" --controls "$CONTROLS" --proof "$RUNNER_TEMP/guardian/proof/proof.json"
```

## Limits

- **It shows a test catches the weaknesses you listed, not every weakness.** A missing mutation is a gap in the proof. Reviewers should ask which ways the control could fail that no mutation covers.
- **pytest, Vitest, and Playwright only**, the same as the control registry.
- **The copy holds committed files only.** Dependencies installed outside the repository, such as a virtual environment, are used as they are. Each `node_modules` folder beside a committed `package.json` is linked into the copy, so install with `npm ci` first. Proof turns off Vitest's caches so nothing is written there; other tools may still write their own caches. A test that needs an ignored local file will fail the baseline.
- **Each run starts the app afresh.** A Playwright `webServer` command starts the mutated copy, so use a fixed port that nothing else holds, and `reuseExistingServer: false`, or the tests may hit a server running the unmutated code.
- **It is not a sandbox.** The tests run with the same rights as in CI, and the mutated code is your own code with one check removed. Run it only on synthetic data and local or authorised test services.
- **It does not judge whether a mutation is realistic.** That is part of reviewing the registry.

## The benchmark

`evals/benchmark/proof_pack.py` builds one small app that enforces six controls correctly, tested two ways. Results from 2026-12-15, stored in `evals/benchmark/results/2026-12-15-proof/results.json`:

| Suite | Passes on secure code | Weakened controls caught |
| --- | --- | --- |
| Happy path only | Yes | 0 of 6 |
| Happy path plus a denial test for each control | Yes | 6 of 6 |

Both suites would show a green test run. Only Proof tells them apart. The fixture is synthetic and deterministic, so this result shows that the mechanism classifies correctly. It does not measure how often real projects have weak tests.

`tests/fixtures/node-app` does the same with Vitest and Playwright, including a test in Chrome. All five mutations in its registry are killed, while a weak test, a syntax error, a crash, and a browser that cannot start are each recorded as not killed. `tests/test_runners.py` runs it.
