"""Exercise the command and reopen its outputs. All scratch files stay local."""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from retail_eval.__main__ import main
from retail_eval.inputs import load_rows

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
FILES = [EXAMPLES / f"{name}.jsonl" for name in ("cases", "baseline", "changed")]


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def write(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


class CliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        self.output = self.temp / "out"

    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = main(list(map(str, args)))
        return status, out.getvalue(), err.getvalue()

    def test_real_entrypoint_and_checked_in_artifacts(self):
        result = subprocess.run(
            [sys.executable, "-B", "-S", "-m", "retail_eval", *FILES, "--out", self.output],
            cwd=ROOT, text=True, capture_output=True, check=True,
        )
        self.assertFalse(result.stderr)
        self.assertEqual(result.stdout, (self.output / "summary.txt").read_text(encoding="utf-8"))
        for name in ("summary.txt", "report.json", "review.jsonl"):
            with self.subTest(name=name):
                self.assertEqual((self.output / name).read_bytes(), (ROOT / "sample" / name).read_bytes())

    def test_pairing_review_inventory_and_counts(self):
        status, text, err = self.invoke(*FILES, "--out", self.output, "--fail-on-regression")
        self.assertEqual((status, err), (1, ""))
        self.assertIn("turn 1 step 2 cancel_order  plan_order", text)
        report = json.loads((self.output / "report.json").read_text(encoding="utf-8"))
        summary = report["summary"]
        self.assertEqual(summary["cases"], 9)
        self.assertEqual(summary["transitions"],
                         {"fixed": 4, "regressed": 1, "stable_pass": 2, "still_failing": 2})
        self.assertEqual(summary["baseline"]["passed"], 3)
        self.assertEqual(summary["changed"]["passed"], 6)
        self.assertEqual(summary["changed"]["end_state_ok"], 7)
        self.assertEqual(summary["baseline"]["cases_by_issue"]["end_state"], 6)
        self.assertEqual(summary["changed"]["tool_errors"], 2)
        pairs = read(self.output / "review.jsonl")
        self.assertEqual([p["case_id"] for p in pairs], [
            "cancel-backorder", "cancel-refill", "cancel-reservation", "depot-correction",
            "gift-routing", "route-pair", "split-shipment",
        ])
        for pair in pairs:
            self.assertEqual(pair["case_id"], pair["case"]["case_id"])
            for side in ("baseline", "changed"):
                self.assertEqual(pair["traces"][side]["case_id"], pair["case_id"])
        self.assertEqual(pairs[2]["transition"], "regressed")
        self.assertEqual(pairs[2]["changed"]["issues"][0]["missing_checks"], ["check_refund"])
        self.assertEqual(pairs[3]["traces"]["baseline"]["turns"][1][0]["args"]["address"], "oak")

    def test_line_and_key_order_cannot_change_the_export(self):
        shuffled = []
        for source in FILES:
            dest = self.temp / source.name
            write(dest, [dict(reversed(row.items())) for row in reversed(read(source))])
            shuffled.append(dest)
        other = self.temp / "shuffled"
        status, text, _ = self.invoke(*FILES, "--out", self.output)
        self.assertEqual(self.invoke(*shuffled, "--out", other), (status, text, ""))
        self.assertEqual(status, 0)
        for name in ("summary.txt", "report.json", "review.jsonl"):
            self.assertEqual((self.output / name).read_bytes(), (other / name).read_bytes())

    def test_identical_good_runs_leave_an_empty_review_file(self):
        case, run = self.temp / "case", self.temp / "run"
        write(case, [read(FILES[0])[0]])
        write(run, [read(FILES[1])[0]])
        result = self.invoke(case, run, run, "--out", self.output, "--fail-on-regression")
        self.assertEqual(result[0], 0)
        self.assertEqual((self.output / "review.jsonl").read_bytes(), b"")

    def test_bad_inventory_never_exports_partial_scores(self):
        cases, before, after = map(read, FILES)
        variants = [
            ([], before, after, "empty case inventory"),
            (cases + cases[:1], before, after, "duplicate case_id"),
            (cases, before + before[:1], after, "duplicate case_id"),
            (cases, before, after + after[:1], "duplicate case_id"),
            (cases, before, after + [{"case_id": "foreign"}], "unknown case_id foreign"),
            (cases, before, [], "missing case_id"),
            (cases, before, after[1:], "missing case_id(s) cancel-refill"),
            (cases, before[1:], [r for r in after if r["case_id"] != "locker-redirect"],
             "missing case_id(s) locker-redirect"),
        ]
        for inventory, base, change, error in variants:
            with self.subTest(error=error):
                paths = [self.temp / f.name for f in FILES]
                for path, rows in zip(paths, (inventory, base, change)):
                    write(path, rows)
                status, out, err = self.invoke(*paths, "--out", self.output)
                self.assertEqual((status, out), (2, ""))
                self.assertIn(error, err)
                self.assertFalse(self.output.exists())

    def test_file_or_output_error_has_a_nonzero_status(self):
        self.assertEqual(self.invoke(*FILES[:2], self.temp / "absent")[0], 2)
        self.output.mkdir()
        sentinel = self.output / "report.json"
        sentinel.write_bytes(b"keep")
        self.assertEqual(self.invoke(*FILES, "--out", self.output)[0], 2)
        self.assertEqual(sentinel.read_bytes(), b"keep")

    def test_unknown_tool_cannot_forge_console_lines(self):
        rows = read(FILES[2])
        rows[0]["turns"][0][0]["tool"] = "bogus\nfake case\x1b\ud800"
        path = self.temp / "control"
        write(path, rows)
        status, text, err = self.invoke(*FILES[:2], path, "--out", self.output)
        self.assertEqual((status, err), (0, ""))
        self.assertIn(r"bogus\nfake case\u001b\ud800", text)
        self.assertNotIn("\nfake", text)
        self.assertTrue(text.isascii())

    def test_missing_write_exposes_failed_prerequisite(self):
        rows = read(FILES[2])
        rows[0]["turns"][0] = [{"tool": "get_order", "args": {"order_id": "H9"}, "ok": False}]
        path = self.temp / "aborted"
        write(path, rows)
        status, text, _ = self.invoke(*FILES[:2], path)
        self.assertEqual(status, 0)
        self.assertIn('"last_failed_call": {"step": 1, "tool": "get_order", "turn": 1}', text)

    def test_bad_json_and_encoding_include_source_location(self):
        path = self.temp / "bad.jsonl"
        for line in (b"{", b"\xff", b'{"nested":{"ok":false,"ok":true}}',
                     b'{"a":NaN}', b'{"a":Infinity}', b'{"a":1e999}', b"[]"):
            with self.subTest(line=line):
                path.write_bytes(b"\n" + line)
                status, out, err = self.invoke(path, *FILES[1:])
                self.assertEqual((status, out), (2, ""))
                self.assertIn("bad.jsonl:2:", err)

    def test_invalid_run_shape_is_distinct_from_agent_failures(self):
        rows = read(FILES[1])
        run = rows[0]
        bad = self.temp / "bad"
        for modified in (
            run | {"turns": []}, run | {"turns": [None]}, run | {"final": None},
            run | {"case_id": " "}, run | {"unexpected": True},
            run | {"turns": [[{"tool": "get_order", "args": {}, "ok": "false"}]]},
            run | {"turns": [[{"tool": "get_order", "args": [], "ok": True}]]},
            run | {"turns": [[{"tool": "get_order", "args": {}, "ok": 1}]]},
            run | {"final": {"A1": {"status": "invented", "address": ""}}},
        ):
            with self.subTest(modified=modified):
                write(bad, [modified, *rows[1:]])
                self.assertEqual(self.invoke(FILES[0], bad, FILES[2])[0], 2)

    def test_inconsistent_oracles_are_rejected(self):
        case = read(FILES[0])[0]
        path = self.temp / "invalid"
        for data in (
            {"action": "pay"}, {"updates": []}, {"updates": [{"order_id": "other"}]},
            {"updates": [{"order_id": "A1"}]}, {"expected": case["initial"]},
            {"updates": [{"order_id": "A1", "address": "pine"}]},
            {"initial": {"A1": {"status": "shipped", "address": "pine"}}},
        ):
            with self.subTest(data=data):
                write(path, [case | data])
                with self.assertRaises(ValueError):
                    load_rows(path)
