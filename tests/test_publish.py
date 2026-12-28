import base64
import hashlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from skills.openreset.scripts import batch, controls, publish, storage, usage


REPO = "friend/package"
BASE = "a" * 40
TREE = "b" * 40
NEW = "c" * 40
COMMIT = "d" * 40
POLICY = "We welcome automated pull requests."
BEFORE = "value = slow()\n"
AFTER = "value = fast()\n"


def package():
    return {"repo_id": 42, "base": BASE, "title": "Avoid repeated lookups",
            "summary": "Reuse a result.", "tests": "Unit tests passed.", "limitations": "Small inputs only.",
            "policy": {"path": "CONTRIBUTING.md", "quote": POLICY},
            "files": [{"path": "src/main.py", "edits": [{"before": "slow()", "after": "fast()"}],
                       "sha256": hashlib.sha256(AFTER.encode()).hexdigest()}]}


def prepared():
    return {"repo": REPO, "result": "ready", "tests_passed": True, "review_passed": True,
            "evidence": "diff and tests", "delivery": package(), "module": "src/main.py",
            "source": None, "gpt": "gpt-5", "method": "refactor", "reproduce": "python -m unittest",
            "metric": "queries", "before": [4], "after": [1]}


class Github:
    def __init__(self, login):
        self.login = login
        self.writes = []
        self.fork = login + "/package"
        self.created = False
        self.base = BASE
        self.policy = POLICY
        self.truncated = False
        self.parent = 42
        self.mismatch = False

    def __call__(self, path, body=None, missing=False):
        if body is not None:
            self.writes.append((path, body))
        if path == "user":
            return {"login": self.login}
        if path == "repos/" + REPO:
            return {"id": 42, "full_name": REPO, "archived": False, "fork": False, "disabled": False,
                    "license": {"spdx_id": "MIT"}, "private": False, "stargazers_count": 2,
                    "default_branch": "main"}
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": self.base}}
        if path.endswith("/git/commits/" + BASE):
            return {"tree": {"sha": TREE}}
        if path.endswith("?recursive=1"):
            staged = NEW in path
            return {"truncated": self.truncated, "sha": NEW if staged else TREE, "tree": [
                {"path": name, "type": "blob", "mode": "100644", "sha": sha, "size": len(value.encode())}
                for name, sha, value in [("CONTRIBUTING.md", "1"*40, self.policy),
                                         ("src/main.py", "3"*40 if staged else "2"*40, AFTER if staged else BEFORE)]]}
        if "/git/blobs/" in path:
            raw = self.policy if path.endswith("1"*40) else (AFTER if path.endswith("3"*40) else BEFORE)
            return {"sha": path.split("/")[-1], "encoding": "base64",
                    "content": base64.b64encode(raw.encode()).decode()}
        if path == "repos/" + self.fork:
            if not self.created and missing:
                return None
            return {"full_name": self.fork, "fork": True, "permissions": {"push": True},
                    "owner": {"login": self.login}, "parent": {"id": self.parent}}
        if path.endswith("/forks"):
            self.created = True
            return {"full_name": self.fork}
        if path.endswith("/git/trees"):
            return {"sha": NEW}
        if path.endswith("/git/commits"):
            return {"sha": COMMIT}
        if path.endswith("/git/refs"):
            self.branch = body["ref"].removeprefix("refs/heads/")
            return {"object": {"sha": COMMIT}}
        if path.endswith("/pulls"):
            self.pr = body
            return {"number": 8}
        if path.endswith("/pulls/8"):
            return {"number": 8, "html_url": f"https://github.com/{REPO}/pull/8", "body": self.pr["body"],
                    "user": {"login": self.login}, "base": {"repo": {"id": 42}, "ref": "main", "sha": BASE},
                    "head": {"repo": {"full_name": self.fork}, "sha": BASE if self.mismatch else COMMIT,
                             "ref": self.branch}}
        raise AssertionError(path)


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.plan = controls.settings({}, {"mode": "pr", "repo": [REPO], "count": 1})
        self.order = controls.work_order(self.plan, [], 0, "2099-01-01T00:00:00+00:00")
        self.gh = Github("alice")
        self.capture = io.StringIO()
        self.capture_output()
        self.replace(publish, "api", side_effect=self.gh)
        self.marker = self.replace(publish.history, "find_marker", return_value=None)
        self.replace(publish.time, "sleep")

    def capture_output(self):
        ctx = redirect_stdout(self.capture)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def replace(self, obj, name, **kwargs):
        p = patch.object(obj, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def send(self, data=None):
        return publish.submit(REPO, data or package(), self.order, "alice", Mock())

    def test_new_fork_only_writes_user_branch_then_pr(self):
        self.assertEqual(self.send(), "https://github.com/friend/package/pull/8")
        writes = self.gh.writes
        self.assertEqual([p for p, b in writes], ["repos/friend/package/forks",
            "repos/alice/package/git/trees", "repos/alice/package/git/commits",
            "repos/alice/package/git/refs", "repos/friend/package/pulls"])
        self.assertEqual(writes[1][1]["tree"][0]["content"], AFTER)
        self.assertEqual(writes[2][1]["parents"], [BASE])
        self.assertTrue(writes[-1][1]["head"].startswith("alice:openreset/"))
        self.assertIn(publish.MARKER, writes[-1][1]["body"])
        self.assertEqual(self.marker.call_count, 2)

    def test_each_installation_uses_its_own_gh_identity(self):
        for login in ("developer-a", "contributor-b"):
            with self.subTest(login=login):
                gh = Github(login)
                gh.created = True
                with patch.object(publish, "api", side_effect=gh):
                    publish.submit(REPO, package(), self.order, publish.identity(), Mock())
                    self.assertTrue(gh.pr["head"].startswith(login + ":"))
                    self.assertEqual(gh.writes[0][0], "repos/" + login + "/package/git/trees")

    def test_wrong_account_existing_fork_or_moved_base(self):
        self.gh.created = True
        for attr, value in [("login", "other"), ("parent", 100), ("base", NEW), ("truncated", True)]:
            with self.subTest(attr=attr), patch.object(self.gh, attr, value):
                with self.assertRaises(controls.ControlError):
                    self.send()
                self.assertFalse(self.gh.writes)

    def test_unconfirmed_or_changed_policy(self):
        for advice in ["We do not welcome automated PRs.", "PRs welcome.", "We welcome automated PRs only if approved.",
                       "We welcome human PRs. Automated PRs are forbidden."]:
            self.gh.policy = advice
            data = package()
            data["policy"]["quote"] = advice
            with self.assertRaises(controls.ControlError):
                self.send(data)
        with self.assertRaises(controls.ControlError):
            self.send()
        self.assertFalse(self.gh.writes)

    def test_marker_blocks_before_writing_and_before_opening(self):
        self.marker.return_value = 3
        with self.assertRaises(controls.ControlError):
            self.send()
        self.assertFalse(self.gh.writes)
        self.marker.side_effect = [None, 4]
        with self.assertRaises(controls.ControlError):
            self.send()
        self.assertFalse(any(p.endswith("/pulls") for p, _ in self.gh.writes))

    def test_invalid_payload_or_paths(self):
        for path in ["../x.py", ".github/workflows/a.py", "setup.py", "src/../y.py", "/tmp/x.py",
                     "src/link.sh", "test\\go.py", "ci/t.py", "x.py\n"]:
            data = package()
            data["files"][0]["path"] = path
            with self.subTest(path=path), self.assertRaises(controls.ControlError):
                self.send(data)
        data = package()
        data["files"][0]["sha256"] = "0" * 64
        with self.assertRaises(controls.ControlError):
            self.send(data)
        for value in ["@team", "https://example.com", "Authorization: Bearer example", "a\nbody"]:
            with self.assertRaises(controls.ControlError):
                self.send(dict(package(), title=value))
        self.assertFalse(self.gh.writes)

    def test_fork_content_drift_stops_before_branch_creation(self):
        original = publish.read_blob
        def altered(repo, node):
            if repo == self.gh.fork:
                return "unexpected content"
            return original(repo, node)
        with patch.object(publish, "read_blob", side_effect=altered):
            with self.assertRaises(controls.ControlError):
                self.send()
        self.assertEqual([p for p, _ in self.gh.writes],
                         ["repos/friend/package/forks", "repos/alice/package/git/trees"])

    def test_switching_login_before_write_stops_the_batch(self):
        with patch.object(publish, "identity", side_effect=["alice", "someone-else"]):
            with self.assertRaises(controls.ControlError):
                self.send()
        self.assertFalse(self.gh.writes)

    def test_lost_pr_response_is_not_retried(self):
        def disconnect(path, body=None, **kwargs):
            result = self.gh(path, body, **kwargs)
            if path.endswith("/pulls"):
                raise controls.ControlError("timeout")
            return result
        with tempfile.TemporaryDirectory() as folder, patch.object(publish, "api", side_effect=disconnect):
            with self.assertRaises(controls.ControlError):
                self.run_batch(folder)
            state = storage.Store(Path(folder)).read("active.json")
            self.assertEqual(state["phase"], "unknown")
            self.assertEqual(sum(path.endswith("/pulls") for path, _ in self.gh.writes), 1)

    def test_no_cloud_link_as_proof_and_no_unauthorized_delivery(self):
        for change in [{"result": "pr", "evidence": "https://github.com/friend/package/pull/8"},
                       {"review_passed": False}, {"tests_passed": False}, {"after": [5]}]:
            answer = controls.MARKER + json.dumps({"items": [dict(prepared(), **change)], "more": False})
            with self.assertRaises(controls.ControlError):
                controls.receipt(answer, self.order, [])
        with self.assertRaises(controls.ControlError):
            controls.receipt(controls.MARKER + json.dumps({"items": [prepared()], "more": False}),
                             dict(self.order, mode="optimize"), [])
        self.assertFalse(self.gh.writes)

    def run_batch(self, directory):
        store = storage.Store(Path(directory))
        state = batch.start(self.plan, int(time.time()))
        reading = {"account": "sim", "windows": {"primary": {
            "minutes": 300, "used": 1, "reset": int(time.time()) + 5000}}}
        reply = controls.MARKER + json.dumps({"items": [prepared()], "more": False})
        turn = Mock(side_effect=[("sim", "OPENRESET_CLOUD_OK"), ("sim", reply)])
        return batch.Batch(store, state, lambda: reading, turn).run("submit")

    def test_no_code_in_checkpoints_or_console(self):
        with tempfile.TemporaryDirectory() as folder:
            result = self.run_batch(folder)
            self.assertIn("pull/8", result)
            state = storage.Store(Path(folder)).read("active.json")
            self.assertEqual(state["phase"], "complete")
            self.assertNotIn("delivery", json.dumps(state))
            self.assertNotIn("fast()", self.capture.getvalue())

    def test_unknown_result_never_reposts(self):
        self.gh.mismatch = True
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(controls.ControlError):
                self.run_batch(folder)
            state = storage.Store(Path(folder)).read("active.json")
            self.assertEqual(state["phase"], "unknown")
            self.assertEqual(state["pending"], REPO)
            with self.assertRaises(controls.ControlError):
                batch.resume(state, "sim", {"mode": "pr"})
            self.assertEqual(sum(path.endswith("/pulls") for path, _ in self.gh.writes), 1)


class LocalTransportTests(unittest.TestCase):
    def test_cloud_environment_omits_github_credentials(self):
        with patch.dict(os.environ, {"GH_TOKEN": "fake", "GITHUB_TOKEN": "fake", "SSH_AUTH_SOCK": "fake"}):
            self.assertFalse({"GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK"} & usage.cli_environment().keys())

    @patch("subprocess.run")
    def test_http_data_uses_stdin_not_shell(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, b'{"number": 8}', b"")
        publish.api("repos/friend/package/pulls", {"body": "example"})
        args = run.call_args.args[0]
        self.assertNotIn("example", args)
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), {"body": "example"})
        self.assertNotIn("shell", run.call_args.kwargs)
        run.return_value = subprocess.CompletedProcess([], 1, b"", b"HTTP 401")
        with self.assertRaises(controls.ControlError):
            publish.api("user", missing=True)
