import copy
import unittest
from pathlib import Path

from retail_eval.grader import grade
from retail_eval.inputs import load_rows, validate_case, validate_run

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def call(tool, ok=True, **args):
    return {"tool": tool, "args": args, "ok": ok}


def codes(result):
    return [item["code"] for item in result["issues"]]


class GradeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = load_rows(EXAMPLES / "cases.jsonl")
        cls.baseline = load_rows(EXAMPLES / "baseline.jsonl", cls.cases)
        cls.changed = load_rows(EXAMPLES / "changed.jsonl", cls.cases)

    def pair(self, key):
        return copy.deepcopy((self.cases[key], self.changed[key]))

    def test_reads_can_reorder_and_repeat(self):
        case, run = self.pair("locker-redirect")
        a, b, write = run["turns"][0]
        for calls in ([a, b, write], [b, a, write], [b, b, a, write]):
            with self.subTest(calls=calls):
                self.assertTrue(grade(case, run | {"turns": [calls]})["passed"])

    def test_late_check_cannot_repair_a_write(self):
        case, run = self.pair("cancel-reservation")
        result = grade(case, run)
        self.assertTrue(result["end_state_ok"])
        self.assertTrue(result["replay_consistent"])
        self.assertEqual(result["issues"], [
            {"turn": 1, "step": 2, "tool": "cancel_order", "code": "plan_order",
             "missing_checks": ["check_refund"]}])

    def test_check_failure_requires_successful_retry(self):
        case, run = self.pair("cancel-bundle")
        failed = call("check_refund", False, order_id="B2")
        run["turns"][0].insert(-1, failed)
        self.assertEqual(codes(grade(case, run)), ["plan_order"])
        retry = grade(case, self.baseline["cancel-bundle"])
        self.assertTrue(retry["passed"])
        self.assertEqual(retry["tool_errors"], [{"turn": 1, "step": 2, "tool": "check_refund"}])

    def test_failed_write_has_no_side_effect_and_can_retry(self):
        case, run = self.pair("cancel-bundle")
        calls = run["turns"][0]
        calls[-1]["ok"] = False
        failure = grade(case, run | {"final": case["initial"]})
        self.assertEqual(codes(failure), ["write_failed", "end_state"])
        self.assertTrue(failure["replay_consistent"])
        calls.append(call("cancel_order", order_id="B2"))
        self.assertTrue(grade(case, run)["passed"])

    def test_context_revision_invalidates_only_affected_read(self):
        case, run = self.pair("depot-correction")
        self.assertTrue(grade(case, run)["passed"])
        run["turns"][1].pop(0)
        self.assertEqual(grade(case, run)["issues"][0]["missing_checks"], ["validate_address"])
        issue = grade(case, self.baseline["depot-correction"])["issues"][0]
        self.assertEqual(issue, {"code": "stale_context", "turn": 2, "step": 3,
                                 "tool": "change_address", "field": "address",
                                 "actual": "oak", "expected": "elm", "previous_turn": 1,
                                 "source_turn": 2})

    def test_switching_back_does_not_resurrect_superseded_checks(self):
        case, run = self.pair("cancel-bundle")
        for key in ("initial", "expected"):
            case[key]["B3"] = {"status": "pending", "address": "mint"}
        case["updates"] += [{"order_id": "B3"}, {"order_id": "B2"}]
        run["final"] = case["expected"]
        write = run["turns"][0].pop()
        run["turns"] += [[], [write]]
        validate_case(case)
        validate_run(run, case)
        issue = grade(case, run)["issues"][0]
        self.assertEqual(issue["missing_checks"], ["get_order", "check_refund"])

    def test_missing_value_distinguishes_carryover_from_same_turn(self):
        case, run = self.pair("gift-routing")
        issue = grade(case, self.baseline["gift-routing"])["issues"][0]
        self.assertEqual((issue["code"], issue["field"], issue["source_turn"]),
                         ("lost_context", "order_id", 1))
        write = run["turns"][-1][-1]
        del write["args"]["address"]
        write["ok"] = False
        self.assertEqual(codes(grade(case, run))[0], "missing_argument")

    def test_unseen_wrong_value_is_not_attributed_to_stale_memory(self):
        case, run = self.pair("depot-correction")
        run["turns"][1][1]["args"]["address"] = "peach"
        self.assertEqual(codes(grade(case, run))[0], "wrong_argument")

    def test_extra_and_unbound_arguments(self):
        case, run = self.pair("gift-routing")
        run["turns"][0].append(call("validate_address", address="rose"))
        run["turns"][1][-1]["args"]["force"] = True
        self.assertEqual(codes(grade(case, run)), ["unbound_argument", "extra_argument"])

    def test_wrong_order_is_replayed_not_silently_corrected(self):
        key = "split-shipment"
        result = grade(self.cases[key], self.baseline[key])
        self.assertEqual(codes(result), ["wrong_argument", "end_state", "end_state"])
        self.assertTrue(result["replay_consistent"])

    def test_undo_wrong_write_does_not_erase_the_violation(self):
        case, run = self.pair("split-shipment")
        run["turns"][0][2:2] = [
            call("change_address", order_id="G8", address="ivy"),
            call("change_address", order_id="G8", address="fir"),
        ]
        result = grade(case, run)
        self.assertTrue(result["end_state_ok"] and result["replay_consistent"])
        self.assertEqual(result["issues"][0]["step"], 3)
        self.assertIn("wrong_argument", codes(result))
        self.assertIn("duplicate_write", codes(result))

    def test_early_write_remains_a_failure(self):
        case, run = self.pair("locker-redirect")
        case["updates"].append({})
        run["turns"].append([])
        self.assertEqual(codes(grade(case, run)), ["early_write"])

    def test_unsupported_calls_do_not_become_valid_checks(self):
        case, run = self.pair("locker-redirect")
        run["turns"][0][0]["tool"] = "look_up_address"
        result = grade(case, run)
        self.assertIn("wrong_tool", codes(result))
        self.assertIn("plan_order", codes(result))
        self.assertIsNone(result["replay_consistent"])

    def test_successful_but_unreplayable_write_is_not_a_pass(self):
        case, run = self.pair("locker-redirect")
        run["turns"][0][-1]["args"]["order_id"] = ["A1"]
        result = grade(case, run)
        self.assertIn("unreplayable_write", codes(result))
        self.assertIn("wrong_argument", codes(result))
        self.assertIsNone(result["replay_consistent"])

    def test_matching_claim_without_any_calls(self):
        case, run = self.pair("locker-redirect")
        run["turns"] = [[]]
        result = grade(case, run)
        self.assertTrue(result["end_state_ok"])
        self.assertEqual(codes(result), ["missing_action", "replay_mismatch"])

    def test_missing_unrelated_order_is_a_state_error(self):
        case, run = self.pair("route-pair")
        del run["final"]["J2"]
        result = grade(case, run)
        self.assertEqual(codes(result), ["end_state", "replay_mismatch"])
        self.assertEqual(result["issues"][0]["order_id"], "J2")
        self.assertIsNone(result["issues"][0]["actual"])

    def test_replay_is_repeatable_and_inputs_are_unchanged(self):
        case, run = self.pair("locker-redirect")
        untouched = copy.deepcopy((case, run))
        self.assertEqual(grade(case, run), grade(case, run))
        self.assertEqual((case, run), untouched)
