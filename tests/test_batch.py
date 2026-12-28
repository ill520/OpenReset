import io
import json
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from skills.openreset.scripts import batch, cloud, controls, storage, usage


def reading(used=20):
    return {"account": "test", "windows": {
        "primary": {"minutes": 300, "reset": 2000000000, "used": used}}}


def report(repo, result="patch", more=True, evidence="tests passed"):
    return "OPENRESET_RESULT " + json.dumps({
        "items": [{"repo": repo, "result": result, "evidence": evidence}], "more": more})


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = storage.Store(Path(tmp.name))
        out = redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)
        self.clock = patch.object(time, "time", return_value=1900000000)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)
        self.plan = controls.settings({}, {"repo": ["A/One", "b/two"], "parallel": 1, "mode": "patch"})
        self.state = batch.start(self.plan, int(time.time()))
        self.turn = Mock(side_effect=[("t", "OPENRESET_CLOUD_OK"), ("t", report("a/one")),
                                     ("t", report("b/two"))])

    def run_batch(self, meter=reading):
        return batch.Batch(self.store, self.state, meter, self.turn).run("private task")

    def test_target_scope_and_checkpoint(self):
        self.run_batch()
        orders = [json.loads(c.args[0].splitlines()[-1])["order"]
                  for c in self.turn.call_args_list[1:]]
        self.assertEqual([o["repo"] for o in orders], [["a/one"], ["b/two"]])
        self.assertEqual([o["queued"] for o in orders], [1, 0])
        self.assertEqual(len(self.state["done"]), 2)
        self.assertNotIn("private task", json.dumps(self.store.read("active.json")))

    def test_budget_checked_again_after_probe(self):
        self.plan["budget"] = 25
        with self.assertRaises(usage.LimitError):
            self.run_batch(Mock(side_effect=[reading(), reading(40)]))
        self.turn.assert_called_once()
        self.assertEqual(self.store.read("active.json")["latest"], reading(40))

    def test_default_optimization_reuses_thread_and_stops_at_budget(self):
        def delivered(repo):
            return "t", controls.MARKER + json.dumps({"more": True, "items": [{
                "repo": repo, "result": "optimize", "module": "reader.py",
                "evidence": "tests and diff", "method": "refactor", "source": None,
                "gpt": "gpt-5", "tests_passed": True, "reproduce": "python -m unittest",
                "metric": "operations", "before": [45], "after": [7],
            }]})
        args = cloud.arguments(["--start", "--factory", "--parallel", "1", "--budget", "25",
                                "--repo", "a/one", "--repo", "b/two", "--repo", "c/three"])
        with patch.object(cloud.usage, "read_limits", side_effect=[
                reading(), reading(21), reading(29), reading(40)]), patch.object(
                cloud, "run_turn", side_effect=[("t", "OPENRESET_CLOUD_OK"),
                                               delivered("a/one"), delivered("b/two")]) as run:
            with self.assertRaises(usage.LimitError):
                cloud.run(args, self.store, cli="codex")
        self.assertEqual([call.kwargs.get("resume") for call in run.call_args_list], [None, "t", "t"])
        state = self.store.read("active.json")
        self.assertEqual(state["phase"], "paused")
        self.assertEqual([item["repo"] for item in state["done"]], ["a/one", "b/two"])

    def test_secondary_window_blocks_launch(self):
        limits = reading()
        limits["windows"]["secondary"] = dict(reading(90)["windows"]["primary"])
        with self.assertRaises(usage.LimitError):
            self.run_batch(lambda: limits)
        self.turn.assert_not_called()

    def test_deadline_during_meter_read(self):
        def slow_meter():
            self.now.return_value += 3600
            return reading()
        with self.assertRaises(usage.LimitError):
            self.run_batch(slow_meter)
        self.turn.assert_not_called()

    def test_pause_then_resume_preserves_limits_and_scope(self):
        def first(prompt, thread):
            if thread is None:
                return "t", "OPENRESET_CLOUD_OK"
            batch.pause(self.store)
            return "t", report("a/one")
        self.turn.side_effect = first
        with self.assertRaises(usage.LimitError):
            self.run_batch()
        old = self.store.read("active.json")
        self.assertEqual(old["phase"], "paused")
        self.state = batch.resume(old, "t", {})
        self.turn.side_effect = [("t", report("b/two"))]
        self.run_batch()
        self.assertEqual(self.state["started"], old["started"])
        self.assertEqual(self.state["baseline"], old["baseline"])
        self.assertEqual(len(self.state["done"]), 2)

    def test_skip_is_not_a_delivery(self):
        self.turn.side_effect = [("t", "OPENRESET_CLOUD_OK"), ("t", report("a/one", "skip")),
                                 ("t", report("b/two"))]
        self.run_batch()
        self.assertEqual(self.state["done"], [{"repo": "b/two"}])
        self.assertEqual(self.state["skipped"], ["a/one"])

    def test_unknown_receipt_cannot_resume(self):
        self.turn.side_effect = [("t", "OPENRESET_CLOUD_OK"), ("t", "missing receipt")]
        with self.assertRaises(controls.ControlError):
            self.run_batch()
        with self.assertRaises(controls.ControlError):
            batch.resume(self.store.read("active.json"), None, {})

    def test_invalid_receipts(self):
        order = controls.work_order(self.plan, [], 0, "unused")
        for answer in [report("b/two"), report("a/one", "pr"), report("a/one", evidence="")]:
            with self.assertRaises(controls.ControlError):
                controls.receipt(answer, order, [])
        with self.assertRaises(controls.ControlError):
            controls.receipt(report("a/one", "pr", evidence="https://github.com/b/two/pull/2"),
                             dict(order, mode="pr"), [])

    def test_no_rollover(self):
        for next_value in [reading(19), dict(reading(), account="other")]:
            with self.assertRaises(usage.LimitError):
                usage.check(reading(), reading(), next_value, self.plan, time.time())
        with self.assertRaises(usage.LimitError):
            usage.check(reading(), reading(), reading(), self.plan, 2000000000)

    def test_no_paid_fallback(self):
        raw = {"ordinaryUsageAllowed": True, "accountId": "sample", "rateLimits": {
            "planType": "plus", "primary": {"usedPercent": 20, "resetsAt": 2000000000,
                                            "windowDurationMins": 300},
            "credits": {"hasCredits": False, "unlimited": False}}}
        self.assertEqual(usage.snapshot(raw, time.time())["windows"], reading()["windows"])
        raw["rateLimits"]["credits"]["hasCredits"] = True
        with self.assertRaises(usage.LimitError):
            usage.snapshot(raw, time.time())

    def test_preferences_do_not_grant_posting(self):
        def command(*args):
            return cloud.run(cloud.arguments(args), self.store)
        command("--save-defaults", "--language", "Go", "--minutes", "15")
        self.assertIn("Go", command("--plan"))
        self.assertIn("15 分钟", command("--plan"))
        with self.assertRaises(controls.ControlError):
            command("--save-defaults", "--mode", "pr")
        self.assertNotIn("Go", command("--reset-defaults"))

    def test_conflicting_settings(self):
        for changes in [{"budget": 0}, {"minutes": -1}, {"parallel": 9},
                        {"repo": ["x/y"], "exclude": ["X/Y"]}]:
            with self.assertRaises(controls.ControlError):
                controls.settings({}, changes)
