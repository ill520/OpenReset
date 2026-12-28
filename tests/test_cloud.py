import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from skills.openreset.scripts import cloud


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
        capture = redirect_stdout(io.StringIO())
        capture.__enter__()
        self.addCleanup(capture.__exit__, None, None, None)
        mock = patch.object(cloud.subprocess, "Popen")
        self.spawn = mock.start()
        self.addCleanup(mock.stop)

    def test_handoff(self):
        probe, work = process(events()), process(events("已准备补丁"))
        self.spawn.side_effect = [probe, work]
        task = "帮助 1 个项目\n--env fake $(untrusted)"
        result = cloud.dispatch("codex", task, env="demo")
        self.assertEqual(result, "已准备补丁")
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
