from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from src.xinjue.application.coding_tests import CodingTestRunner


class CodingTestRunnerTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name) / "repo"
        self.tests = self.repo / "tests"
        self.tests.mkdir(parents=True)
        self.runner = CodingTestRunner(self.repo)

    def test_missing_dependency_and_log_reopen(self):
        (self.tests / "test_dep.py").write_text(
            "print('资料' * 3000)\nimport missing_xinjue_fixture_dependency\n", encoding="utf-8")
        result = self.runner.run_tests()
        self.assertEqual(result["status"], "dependency_missing", result)
        self.assertNotEqual(result["exit_code"], 0)
        self.assertGreater(result["log_bytes"], len(result["log_tail"]))
        reopened = CodingTestRunner(self.repo)
        page = reopened.read_test_log(result["run_id"], limit=7)
        self.assertTrue(page["has_more"])
        self.assertEqual(page["content"], "资料资")
        remaining = reopened.read_test_log(result["run_id"], page["next_offset"], limit=32768)
        self.assertTrue((page["content"] + remaining["content"]).startswith("资料" * 3000))
        self.assertEqual(remaining["run"]["command"], result["command"])

    def test_empty_selection_and_launch_failure(self):
        result = self.runner.run_tests(selector="Missing.test_case")
        self.assertEqual(result["status"], "no_tests")
        self.assertFalse(result["ok"])
        with patch("src.xinjue.application.coding_tests.sys.executable", str(self.repo / "missing")):
            result = self.runner.run_tests()
        self.assertEqual(result["status"], "launch_failed")
        self.assertIsNone(result["exit_code"])

    def test_timeout_releases_descendant_listener(self):
        child = ("import socket,time; from pathlib import Path; s=socket.socket(); "
                 "s.bind(('127.0.0.1',0)); s.listen(); "
                 "Path('port').write_text(str(s.getsockname()[1])); time.sleep(60)")
        (self.tests / "test_slow.py").write_text(
            "import subprocess,sys,time,unittest\nclass Slow(unittest.TestCase):\n"
            f"    def test_slow(self):\n        subprocess.Popen([sys.executable,'-c',{child!r}])\n"
            "        time.sleep(60)\n", encoding="utf-8")
        result = self.runner.run_tests(timeout_seconds=3)
        self.assertEqual(result["status"], "timeout", result)
        port = int((self.repo / "port").read_text())
        with socket.socket() as probe:
            self.assertNotEqual(probe.connect_ex(("127.0.0.1", port)), 0)
