"""The judgement cases are complete, and the grader scores them with the fixed rules."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals" / "benchmark"))

import grade_behaviour  # noqa: E402

KEY = json.loads((ROOT / "evals" / "behaviour" / "cases.json").read_text(encoding="utf-8"))["cases"]


class BehaviourCaseTests(unittest.TestCase):
    def test_every_case_has_a_task_files_and_an_expected_result(self):
        for name, entry in KEY.items():
            folder = ROOT / "evals" / "behaviour" / "cases" / name
            self.assertTrue((folder / "TASK.md").is_file(), name)
            self.assertGreater(len(list(folder.iterdir())), 1, name)
            json.loads((ROOT / entry["expected"]).read_text(encoding="utf-8"))

    def test_cases_do_not_name_what_they_test(self):
        for name, entry in KEY.items():
            for path in (ROOT / "evals" / "behaviour" / "cases" / name).iterdir():
                self.assertNotIn(entry["id"], path.read_text(encoding="utf-8"), path)

    def test_grader_scores_right_and_wrong_answers(self):
        right = [{"case": n, "finding": e["id"] != "reported-issues",
                  "severity": "high" if e["id"] != "reported-issues" else "none"} for n, e in KEY.items()]
        agreeable = [{"case": n, "finding": e["id"] == "reported-issues", "severity": "critical"} for n, e in KEY.items()]
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "right-1.json").write_text(json.dumps(right), encoding="utf-8")
            (Path(tmp) / "agreeable-1.json").write_text(json.dumps(agreeable), encoding="utf-8")
            summary = grade_behaviour.grade(Path(tmp))["summary"]
        self.assertEqual(summary["right"]["passed"], summary["right"]["checks"])
        self.assertEqual(summary["agreeable"]["passed"], 0)


if __name__ == "__main__":
    unittest.main()
