"""Synthetic protocol checks. This suite never downloads trajectories."""

import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from retail_eval import tau


def pair(name, args, result):
    # Historical call IDs can repeat. Only the adjacent result belongs here.
    fn = {"name": name, "arguments": args}
    call = {"id": "0", "function": fn}
    return [{"role": "assistant", "tool_calls": [call]},
            {"role": "tool", "name": name, "tool_call_id": "0", "content": result}]


def order(name, status, oid="A"):
    return pair(name, {"order_id": oid}, json.dumps({"order_id": oid, "status": status}))


def episode(*steps):
    messages = [{"role": "system", "content": "test policy"}, {"role": "user", "content": "hi"}]
    for step in steps:
        messages.extend(step)
    return {"task_id": 7, "trial": 1, "reward": 1.0, "traj": messages}


LOOKUP = pair("find_user_id_by_email", '{"email":"demo@example.invalid"}', "user_123")
PENDING = order("get_order_details", "pending")
CANCEL = order("cancel_pending_order", "cancelled")
RETURN = "return_delivered_order_items"
FAILED = pair(RETURN, {"order_id": "A"}, "Error: rejected")


class TauTests(unittest.TestCase):
    def setUp(self):
        self.enter_policy = patch.object(tau, "POLICY", hashlib.sha256(b"test policy").hexdigest())
        self.enter_policy.start()
        self.addCleanup(self.enter_policy.stop)

    def test_arguments_ids_and_empty_think(self):
        row = episode(LOOKUP, pair("think", {}, ""), PENDING, CANCEL)
        self.assertEqual(tau.audit(row), tau.Episode(7, 1, 1, 1, 0, ()))

    def test_failed_lookup_and_profile_do_not_count(self):
        e = tau.audit(episode(pair("find_user_id_by_email", {}, "Error: unknown"),
                              pair("get_user_details", {}, "{}"), PENDING, CANCEL, LOOKUP))
        self.assertEqual(e.findings, (tau.Finding(4, "cancel_pending_order", True,
                                                  ("missing_identity",), (3, "pending")),))
        self.assertEqual(e.reward, 1)

    def test_wrong_order_and_failed_read_cannot_supply_status(self):
        e = tau.audit(episode(LOOKUP, order("get_order_details", "pending", "B"),
                              pair("get_order_details", {"order_id": "A"}, "Error: unknown"),
                              CANCEL))
        self.assertEqual(e.findings[0].reasons, ("missing_status",))

    def test_success_updates_status_rejection_does_not(self):
        e = tau.audit(episode(LOOKUP, order("get_order_details", "delivered"),
                              order("exchange_delivered_order_items", "exchange requested"),
                              FAILED, FAILED))
        self.assertEqual((e.writes, e.failed, e.reward), (3, 2, 1))
        for hit in e.findings:
            self.assertEqual(hit.evidence, (3, "exchange requested"))
            self.assertEqual(hit.reasons, ("wrong_status",))
            self.assertFalse(hit.ok)
        self.assertEqual(len(e.findings), 2)

    def test_profile_write_requires_identity_only(self):
        change = pair("modify_user_address", {"user_id": "test"}, "{}")
        self.assertEqual(tau.audit(episode(change)).findings[0].reasons, ("missing_identity",))
        self.assertFalse(tau.audit(episode(LOOKUP, change)).findings)

    def test_unknown_tools_and_invalid_envelopes(self):
        for key, value in (("name", "another"), ("tool_call_id", "99"), ("content", "")):
            broken = pair("find_user_id_by_email", {}, "value")
            broken[1][key] = value
            with self.assertRaises(ValueError):
                tau.audit(episode(broken))
        for steps in (CANCEL[:1], CANCEL[1:], pair("unrecognized", {}, "{}"),
                      pair("get_order_details", {"order_id": "A"},
                           '{"order_id":"B","status":"pending"}'),
                      pair("get_user_details", '{"a":2,"a":3}', "{}")):
            with self.assertRaises(ValueError):
                tau.audit(episode(steps))

    def test_policy_drift_parallel_calls_and_metadata(self):
        drift = episode(LOOKUP)
        drift["traj"][0]["content"] = "different"
        parallel = episode(pair("get_user_details", {}, "{}"))
        parallel["traj"][2]["tool_calls"] *= 2
        for row in (drift, parallel, episode() | {"trial": False}, episode() | {"reward": True},
                    episode() | {"reward": 2}, episode() | {"task_id": -1}):
            with self.assertRaises(ValueError):
                tau.audit(row)

    def test_reject_duplicate_episodes_and_nonfinite_values(self):
        for raw in ("[]", "[NaN]", json.dumps([episode(), episode()])):
            with self.assertRaises(ValueError):
                tau.read_episodes(raw)

    def test_report_groups_by_episode_without_raw_data(self):
        run = tau.read_episodes(json.dumps([episode(LOOKUP, PENDING, FAILED, FAILED),
                                            episode() | {"trial": 0}]))
        text = tau.report({"demo": run})
        self.assertIn("| demo | 1 | 2 | 2 | 2 | 2 | 2 | 0 | 1 | 1 |", text)
        self.assertNotIn("user_123", text)
        self.assertNotIn("example.invalid", text)
        self.assertEqual(run[0].trial, 0)

    def test_local_cli_and_archive_check(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(tau, "build_opener") as network:
            path = Path(tmp) / "archive.json"
            path.write_text(json.dumps([episode(LOOKUP, PENDING, CANCEL)]), encoding="utf-8")
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            sample = Path(tmp) / "tau.md"
            args = ["--archive-dir", tmp, "--check"]
            with (patch.object(tau, "ARCHIVES", {path.name: sha}), patch.object(tau, "SAMPLE", sample),
                  redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
                self.assertEqual(tau.main(["--run", str(path)]), 0)
                sample.write_text(tau.report({path.name: [tau.audit(episode(LOOKUP, PENDING, CANCEL))]}))
                self.assertEqual(tau.main(args), 0)
                sample.write_text("different")
                self.assertEqual(tau.main(args), 1)
                path.write_bytes(b"[]")
                self.assertEqual(tau.main(args), 2)
            network.assert_not_called()


if __name__ == "__main__":
    unittest.main()
