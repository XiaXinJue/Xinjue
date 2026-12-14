from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from src.xinjue.application.coding_workspace import create_workspace, git, inspect_workspace


class CodingWorkspaceTests(unittest.TestCase):
    def test_isolation_and_reopen(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "项目"
            root = Path(tmp) / "tasks"
            source.mkdir()
            git(source, "init", "-q")
            tracked = source / "example.py"
            tracked.write_bytes(b"original\n")
            git(source, "add", ".")
            git(source, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "commit", "-qm", "base")
            baseline = git(source, "rev-parse", "HEAD").strip()
            tracked.write_bytes(b"staged\n")
            git(source, "add", ".")
            tracked.write_bytes(b"unstaged\n")
            (source / "private.txt").write_bytes(b"private")
            with ThreadPoolExecutor(max_workers=2) as pool:
                first, second = list(pool.map(lambda _: create_workspace(source, baseline, root), range(2)))
            repo = Path(first["workspace"])
            self.assertNotEqual(first["task_id"], second["task_id"])
            self.assertTrue(first["source_dirty"])
            self.assertFalse((repo / "private.txt").exists())
            self.assertEqual((repo / "example.py").read_text(), "original\n")
            (repo / "example.py").write_bytes(b"changed\n")
            (repo / "new.py").touch()
            output = subprocess.check_output(
                [sys.executable, "-X", "utf8", "-B", "-c",
                 "from src.xinjue.interfaces.cli import main; main()", "coding",
                 "--task-root", str(root), "show", first["task_id"]],
                cwd=Path(__file__).resolve().parents[1], encoding="utf-8")
            reopened = json.loads(output)
            self.assertEqual(reopened["baseline"], baseline)
            self.assertIn("+changed", reopened["diff"])
            self.assertEqual(reopened["untracked_files"], ["new.py"])
            self.assertEqual(inspect_workspace(second["task_id"], root)["diff"], "")
            self.assertEqual(tracked.read_bytes(), b"unstaged\n")
            self.assertEqual(git(source, "show", ":example.py").strip(), "staged")
            self.assertEqual((source / "private.txt").read_bytes(), b"private")
            with self.assertRaises(ValueError):
                create_workspace(source, "HEAD", source / "nested")
            with self.assertRaises(ValueError):
                create_workspace(source, "missing-branch", root)
            self.assertEqual(len(list(root.iterdir())), 2)
