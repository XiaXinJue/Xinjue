import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from eval.coding_v1 import fixture
from src.xinjue.application.coding_tools import coding_registry
from src.xinjue.application.coding_workspace import create_workspace
from src.xinjue.tools.registry import execute_tool


class CodingToolTests(unittest.TestCase):
    def setUp(self):
        clean_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
        self.enterContext(patch.dict(os.environ, clean_env, clear=True))
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.source = Path(temporary.name) / "source"
        fixture.prepare(self.source)
        root = self.source.parent / "tasks"
        task = create_workspace(self.source, "HEAD", root)
        self.repo = Path(task["workspace"])
        self.registry = coding_registry(task["task_id"], root)

    def call(self, tool, **kwargs):
        return execute_tool(tool, json.dumps(kwargs), registry=self.registry)

    def test_first_task_and_diff(self):
        before = self.call("run_tests", selector="FindingTests.test_supported_finding")
        self.assertEqual(before["status"], "assertion_failed", before)
        self.assertEqual(before["tests_run"], 1)
        self.assertTrue(before["failed_tests"][0]["id"].endswith("FindingTests.test_supported_finding"))
        matches = self.call("search_code", query="with_audit")["matches"]
        self.assertIn(fixture.CORE, {row["path"] for row in matches})
        self.assertIn("tests/test_findings.py", {row["path"] for row in matches})
        original = self.call("read_code", path=fixture.CORE, start_line=100, limit=30)
        patch = fixture.reference_patch()
        files = [dict(path=fixture.CORE, expected_sha256=original["sha256"], operation="modify",
                      hunks=patch[patch.index("@@ "):]),
                 dict(path="tests/test_extra.py", expected_sha256=None, operation="add",
                      hunks="@@ -0,0 +1,2 @@\n+from src.xinjue.core.investigation import Investigation\n"
                            "+assert Investigation().with_audit('unknown') == 'unknown'\n")]
        result = self.call("apply_patch", files=files)
        self.assertTrue(result["ok"], result)
        diff = "\n".join(self.call("show_diff")["lines"])
        self.assertIn("+assert Investigation()", diff)
        self.assertIn("finding_kind", diff)
        after = self.call("run_tests")
        self.assertTrue(after["ok"], after)
        self.assertEqual(after["tests_run"], 2)
        subprocess.run([sys.executable, "-B", str(fixture.HERE / "acceptance.py")],
                       cwd=self.repo, check=True, capture_output=True)
        self.assertFalse((self.source / "tests/test_extra.py").exists())
        self.assertFalse(self.call("apply_patch", files=files)["ok"])

    def test_failed_second_hunk_leaves_first_file_absent(self):
        addition = dict(path="new.py", expected_sha256=None, operation="add", hunks="@@ -0,0 +1 @@\n+ok\n")
        bad = dict(path="TASK.md", expected_sha256=self.call("read_code", path="TASK.md")["sha256"],
                   operation="modify", hunks="@@ -1 +1 @@\n-never present\n+different\n")
        self.assertFalse(self.call("apply_patch", files=[addition, bad])["ok"])
        self.assertFalse((self.repo / "new.py").exists())
        for path in ("../outside", ".git/config", "sub/../../outside", "C:/outside"):
            self.assertFalse(self.call("read_code", path=path)["ok"])
            self.assertFalse(self.call("apply_patch", files=[dict(addition, path=path)])["ok"])

    def test_external_edit_outside_hunk_invalidates_fingerprint(self):
        name = "临时 记录.py"
        path = self.repo / name
        path.write_bytes(b"before\ncontext\nold tail\n")
        version = self.call("read_code", path=name)["sha256"]
        path.write_bytes(b"before\ncontext\nnew tail\n")
        change = dict(path=name, expected_sha256=version, operation="modify",
                      hunks="@@ -1,2 +1,2 @@\n-before\n+after\n context\n")
        result = self.call("apply_patch", files=[change])
        self.assertFalse(result["ok"])
        self.assertIn("版本冲突", result["error"])
        self.assertEqual(path.read_bytes(), b"before\ncontext\nnew tail\n")
        change.update(expected_sha256=self.call("read_code", path=name)["sha256"], operation="delete",
                      hunks="@@ -1,3 +0,0 @@\n-before\n-context\n-new tail\n")
        result = self.call("apply_patch", files=[change])
        self.assertTrue(result["ok"], result)
        self.assertFalse(path.exists())
