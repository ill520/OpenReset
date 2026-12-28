import subprocess
import unittest
from unittest.mock import Mock, patch

from skills.openreset.scripts.history import find_marker, page_from_github


REPO = "sample/example"
FULL = [{"number": n, "body": None} for n in range(1, 101)]


class HistoryTests(unittest.TestCase):
    def test_new_and_legacy(self):
        for text in ["<!-- OpenReset:v1 -->", "<!-- OpenToken:v1 -->", "<!--TokensForEveryone:v1-->",
                     "<!-- TokensForEveryone\r\nVersion: 1.0\r\n-->"]:
            fetch = Mock(return_value=[{"number": 7, "body": text}])
            self.assertEqual(find_marker(REPO, fetch), 7)

    def test_follow_pages(self):
        fetch = Mock(side_effect=[FULL, [{"number": 109, "body": "<!-- OpenReset:v1 -->"}]])
        self.assertEqual(find_marker(REPO, fetch), 109)
        fetch.assert_called_with(REPO, 2)

    def test_full_last_page(self):
        self.assertIsNone(find_marker(REPO, Mock(side_effect=[FULL, []])))

    def test_plain_mention(self):
        fetch = Mock(return_value=[{"number": 3, "body": "Mention OpenReset:v1 here."}])
        self.assertIsNone(find_marker(REPO, fetch))

    def test_failed_second_page(self):
        fetch = Mock(side_effect=[FULL, subprocess.CalledProcessError(1, "gh")])
        with self.assertRaises(subprocess.CalledProcessError):
            find_marker(REPO, fetch)

    def test_malformed_or_duplicate(self):
        for rows in [FULL, {}, [{"number": 200}], [{"number": 101, "body": 12}]]:
            with self.assertRaises(ValueError):
                find_marker(REPO, Mock(side_effect=[FULL, rows]))

    def test_bad_repository_is_not_requested(self):
        fetch = Mock()
        for repo in ("https://github.com/a/b", "owner/..", "a/b?x=1", "a/b/c"):
            with self.assertRaises(ValueError):
                find_marker(repo, fetch)
        fetch.assert_not_called()

    @patch("skills.openreset.scripts.history.subprocess.run")
    def test_read_only_all_states(self, run):
        run.return_value.stdout = b"[]"
        self.assertEqual(page_from_github(REPO, 2), [])
        args = run.call_args[0][0]
        self.assertIn("GET", args)
        self.assertIn("state=all&per_page=100&page=2", " ".join(args))
        self.assertTrue(run.call_args[1]["check"])
