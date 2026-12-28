import io
import json
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from skills.openreset.scripts import batch, cloud, controls, storage


def events(answer="OPENRESET_CLOUD_OK", thread="cloud-42"):
    return [
        {"type": "thread.started", "thread_id": thread},
        {"type": "turn.started"},
        {"type": "item.completed", "item": {
            "type": "agent_message", "phase": "final_answer", "text": answer}},
        {"type": "turn.completed"},
    ]


def process(records, code=0):
    child = MagicMock()
    child.__enter__.return_value = child
    child.stdout = [json.dumps(record) for record in records]
    child.wait.return_value = code
    return child


class DispatchTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = storage.Store(Path(root.name))
        for replacement in (
            patch.object(cloud.storage, "Store", return_value=self.store),
            patch.object(cloud.usage, "read_limits", return_value={
                "account": "test", "windows": {"primary": {
                    "minutes": 300, "reset": int(time.time()) + 3600, "used": 20}}}),
        ):
            replacement.start()
            self.addCleanup(replacement.stop)
        capture = redirect_stdout(io.StringIO())
        capture.__enter__()
        self.addCleanup(capture.__exit__, None, None, None)
        mock = patch.object(cloud.subprocess, "Popen")
        self.spawn = mock.start()
        self.addCleanup(mock.stop)

    def test_handoff(self):
        receipt = controls.MARKER + json.dumps({"items": [{
            "repo": "a/b", "result": "optimize", "evidence": "diff + tests",
            "module": "cache.py", "method": "rewrite", "gpt": "gpt-5", "source": None,
            "tests_passed": True, "reproduce": "python -m unittest",
            "metric": "queries", "before": [10], "after": [2],
        }], "more": False})
        probe, work = process(events()), process(events("已完成对照重构\n" + receipt))
        self.spawn.side_effect = [probe, work]
        task = "帮助 1 个项目\n--env fake $(untrusted)"
        result = cloud.dispatch("codex", task, env="demo")
        self.assertIn("进度：1/1", result)
        self.assertIn("a/b", result)
        self.assertIn("10 → 2 次查询", result)
        first, second = self.spawn.call_args_list
        for call in (first, second):
            self.assertEqual(call.args[0][:4], ["codex", "exec", "--cloud", "--json"])
            self.assertNotIn(task, " ".join(call.args[0]))
            self.assertFalse(Path(call.kwargs["cwd"]).exists())
        self.assertEqual(first.args[0][-3:], ["--env", "demo", "-"])
        self.assertEqual(second.args[0][-3:], ["resume", "cloud-42", "-"])
        self.assertNotIn("untrusted", probe.stdin.write.call_args.args[0])
        payload = work.stdin.write.call_args.args[0]
        self.assertIn("OpenReset:v1", payload)
        self.assertEqual(json.loads(payload.splitlines()[-1])["request"], task)
        self.assertEqual(json.loads(payload.splitlines()[-1])["order"]["mode"], "optimize")

    def test_probe_only(self):
        self.spawn.return_value = process(events())
        cloud.dispatch("codex", "", env="base", probe=True)
        self.spawn.assert_called_once()

    def test_unverified_host(self):
        self.spawn.return_value = process(events("OPENRESET_UNVERIFIED"))
        with self.assertRaises(cloud.DispatchError):
            cloud.dispatch("codex", "help", env="base")
        self.spawn.assert_called_once()

    def test_thread_mismatch(self):
        state = batch.start(controls.DEFAULTS, int(time.time()))
        state["thread"] = "cloud-41"
        self.store.write("active.json", state)
        self.spawn.return_value = process(events())
        with self.assertRaises(cloud.DispatchError):
            cloud.dispatch("codex", "continue", resume="cloud-41")
        self.spawn.assert_called_once()

    def test_missing_or_duplicate_receipts(self):
        for records in ([], events()[:-1], events()[1:], events() + events(),
                        events()[:2] + [{"type": "turn.failed"}], events(" ")):
            with self.assertRaises(cloud.DispatchError):
                cloud.read_events(map(json.dumps, records), None)

    def test_no_retry_after_disconnect(self):
        self.spawn.side_effect = [process(events()), process(events()[:-1], 1)]
        with self.assertRaises(cloud.DispatchError):
            cloud.dispatch("codex", "help", env="base")
        self.assertEqual(self.spawn.call_count, 2)

    def test_cli_failure(self):
        self.spawn.return_value = process(events(), 1)
        with self.assertRaises(cloud.DispatchError):
            cloud.dispatch("codex", "help", env="base")
        self.spawn.assert_called_once()

    def test_invalid_request(self):
        for request, env, resume in [("", "a", None), ("help", "--other", None),
                                     ("help", "a", "b"), ("help", None, "--last"),
                                     ("x" * 12001, "a", None)]:
            with self.assertRaises(cloud.DispatchError):
                cloud.dispatch("codex", request, env, resume)
        self.spawn.assert_not_called()
