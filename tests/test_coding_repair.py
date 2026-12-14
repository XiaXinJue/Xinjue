import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from src.xinjue.application.coding_repair import run_repair
from src.xinjue.application.coding_workspace import create_workspace, git


def reply(content=None, tool=None, **args):
    message = {"role": "assistant", "content": content}
    if tool:
        message["tool_calls"] = [dict(id="step", type="function", function=dict(
            name=tool, arguments=json.dumps(args)))]
    return SimpleNamespace(message=Mock(model_dump=lambda **_: message), finish_reason="tool_calls" if tool else "stop")


class RepairTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source = Path(tmp.name) / "source"
        self.root = source.parent / "tasks"
        (source / "tests").mkdir(parents=True)
        (source / "value.py").write_bytes(b"value = 0\n")
        (source / "tests/test_value.py").write_text(
            "import unittest\nfrom value import value\nclass Check(unittest.TestCase):\n"
            "    def test_value(self): self.assertEqual(value, 2)\n")
        git(source, "init", "-q")
        git(source, "add", ".")
        git(source, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
        self.task = create_workspace(source, "HEAD", self.root)["task_id"]

    def run_sequence(self, last_edit=False, max_calls=None):
        sequence = iter(["read", (0, 1), "test", "read", (1, 2), "test",
                         "read", (2, 3), "finish"] if last_edit else
                        ["read", (0, 1), "test", "read", (1, 2), "test", "finish"])
        outcomes = []

        def model(messages, **kwargs):
            step = next(sequence)
            if messages[-1]["role"] == "tool":
                result = json.loads(messages[-1]["content"])
                if "exit_code" in result:
                    outcomes.append(result["status"])
            if step == "read":
                return reply(tool="read_code", path="value.py")
            if step == "test":
                return reply(tool="run_tests")
            if step == "finish":
                return reply("完成")
            old, new = step
            return reply(tool="apply_patch", files=[dict(path="value.py", operation="modify",
                expected_sha256=result["sha256"], hunks=f"@@ -1 +1 @@\n-value = {old}\n+value = {new}\n")])

        result = run_repair(self.task, self.root, "fix value", model=model,
                            max_calls=max_calls or (9 if last_edit else 7))
        self.assertEqual(outcomes, ["assertion_failed"] if max_calls in (5, 6) else ["assertion_failed", "passed"])
        self.assertTrue(Path(result["trace"]).is_file())
        return result

    def test_follow_failure_and_verify(self):
        repo = self.root / self.task / "repo"
        (repo / "说明.txt").write_bytes("新增文件\n".encode())
        (repo / "sample.bin").write_bytes(bytes(range(256)))
        result = self.run_sequence()
        self.assertEqual(result["status"], "verified")
        clean = create_workspace(self.root.parent / "source", "HEAD", self.root)
        clean_repo = Path(clean["workspace"])
        git(clean_repo, "apply", "--check", result["patch_path"])
        git(clean_repo, "apply", result["patch_path"])
        for name in ("说明.txt", "value.py", "sample.bin"):
            self.assertEqual(git(clean_repo, "hash-object", "--", name), git(repo, "hash-object", "--", name))
        self.assertEqual((clean_repo / "sample.bin").read_bytes(), bytes(range(256)))
        subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"],
                       cwd=clean_repo, check=True, capture_output=True)
        saved = self.cli("result")["latest"]
        self.assertEqual(saved["repair_id"], result["repair_id"])
        self.assertEqual(set(saved["changed_files"]), {"value.py", "说明.txt", "sample.bin"})
        self.assertIn("+value = 2", saved["diff"])
        self.assertTrue(saved["workspace_matches_delivery"])
        (repo / "value.py").write_bytes(b"value = 3\n")
        self.assertFalse(self.cli("status")["latest"]["workspace_matches_delivery"])

    def cli(self, command):
        output = subprocess.check_output([sys.executable, "-X", "utf8", "-B", "-c",
            "from src.xinjue.interfaces.cli import main; main()", "coding", "--task-root", str(self.root),
            command, self.task], cwd=Path(__file__).resolve().parents[1], encoding="utf-8")
        return json.loads(output)

    def test_stop_from_another_cli(self):
        started, release = Event(), Event()
        def model(*args, **kwargs):
            started.set()
            release.wait(60)
            return reply("完成")
        with ThreadPoolExecutor() as pool:
            running = pool.submit(run_repair, self.task, self.root, "fix", model=model)
            try:
                self.assertTrue(started.wait(10))
                latest = self.cli("status")["latest"]
                self.assertEqual((latest["status"], latest["action"], latest["model_calls"]), ("running", "model", 1))
                self.assertEqual(self.cli("stop")["latest"]["status"], "stop_requested")
            finally:
                release.set()
            self.assertEqual(running.result()["status"], "stopped")
        self.assertEqual(self.cli("status")["latest"]["status"], "stopped")

    def test_edit_after_test_requires_retest(self):
        result = self.run_sequence(last_edit=True)
        self.assertFalse(result["full_suite_current"])
        self.assertEqual(result["status"], "budget_exhausted")
        saved = self.cli("result")["latest"]
        self.assertIn("+value = 3", saved["diff"])
        self.assertEqual(saved["tests"][-1]["workspace_version"], saved["workspace_version"])
        self.assertEqual(saved["tests"][-1]["status"], "assertion_failed")

    def test_last_edit_gets_one_full_suite_check(self):
        result = self.run_sequence(max_calls=5)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["model_calls"], 5)

    def test_model_can_deliver_specific_blocker_as_tool(self):
        model = Mock(return_value=reply(tool="report_blocker", reason="两份合同的舍入方向冲突",
                                        needed="请确认当前订单采用哪份合同"))
        result = run_repair(self.task, self.root, "fix", model=model)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("哪份合同", result["detail"])

    def test_dependency_blocked_delivery(self):
        repo = self.root / self.task / "repo"
        (repo / "value.py").write_bytes(b"value = 2\n")
        (repo / "tests/test_dep.py").write_bytes(b"import absent_stage5_dependency\n")
        model = Mock(side_effect=[reply(tool="run_tests"), reply('{"blocked":"缺少测试依赖"}')])
        run_repair(self.task, self.root, "fix", model=model)
        saved = self.cli("result")["latest"]
        self.assertEqual(saved["status"], "blocked")
        self.assertEqual(saved["tests"][0]["status"], "dependency_missing")
        self.assertTrue(Path(saved["tests"][0]["log_path"]).is_file())

    def test_final_call_completed_full_suite(self):
        result = self.run_sequence(max_calls=6)
        self.assertEqual(result["status"], "verified")
        self.assertTrue(result["full_suite_current"])

    def test_no_progress_block_and_stop(self):
        result = run_repair(self.task, self.root, "fix", model=lambda *a, **k: reply("完成"))
        self.assertEqual(result["status"], "no_progress")
        for answer, status in [(Mock(return_value=reply('{"blocked":"缺少输入"}')), "blocked"),
                               (Mock(side_effect=KeyboardInterrupt), "stopped")]:
            result = run_repair(self.task, self.root, "fix", model=answer)
            self.assertEqual(result["status"], status)
