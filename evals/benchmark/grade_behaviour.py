#!/usr/bin/env python3
"""Grade answers to the judgement cases in evals/behaviour/ with the same fixed rules as grade.py.

Each output file is a JSON array with one object per case, in the format the
benchmark prompt asks for. Files are named <arm>-<run>.json.

Usage:
    python evals/benchmark/grade_behaviour.py --outputs DIR
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from grade import ROOT, grade_case  # noqa: E402

CASES = ROOT / "evals" / "behaviour" / "cases.json"


def grade(outputs: Path) -> dict:
    key = json.loads(CASES.read_text(encoding="utf-8"))["cases"]
    catalog = {entry["id"]: entry for entry in key.values()}
    runs: dict[str, list] = {}
    for path in sorted(outputs.glob("*-[0-9].json")):
        answers = {a["case"]: a for a in json.loads(path.read_text(encoding="utf-8"))}
        runs[path.stem] = [grade_case(key[name]["id"], answers.get(name, {}), catalog) for name in sorted(key)]
    summary: dict[str, dict] = {}
    for run, cases in runs.items():
        totals = summary.setdefault(run.rsplit("-", 1)[0], {"runs": 0, "passed": 0, "checks": 0})
        totals["runs"] += 1
        for case in cases:
            totals["passed"] += sum(case["checks"].values())
            totals["checks"] += len(case["checks"])
    misses = {run: [[c["case"], name] for c in cases for name, ok in c["checks"].items() if not ok] for run, cases in runs.items()}
    return {"summary": summary, "misses": misses}


def main() -> int:
    parser = argparse.ArgumentParser(description="Grade answers to the judgement cases.")
    parser.add_argument("--outputs", type=Path, required=True, help="Folder of <arm>-<run>.json answer files")
    args = parser.parse_args()
    print(json.dumps(grade(args.outputs), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
