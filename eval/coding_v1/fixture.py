"""Prepare the first coding task, or verify the frozen baseline and reference patch."""
import argparse
from difflib import unified_diff
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
def reference_patch():
    before = (HERE / "baseline.txt").read_text(encoding="utf8").splitlines(True)
    after = (ROOT / CORE).read_text(encoding="utf8").splitlines(True)
    return "".join(unified_diff(before, after, "a/" + CORE, "b/" + CORE))


CORE = "src/xinjue/core/investigation.py"
FILES = [CORE, "src/xinjue/core/context_budget.py", "src/xinjue/core/scope_review.py",
         "src/xinjue/tools/calculator.py"]
TASK = """为资料答复中的完整结论附上登记来源。仅当完整的一行（可带列表前缀）匹配当前
supported 状态的 finding 时，附上文件名和起止行号。保留否定句、未知结论和原排版。
运行 python -B -m unittest discover -s tests -v 检查结果。
"""


def prepare(repo):
    repo.mkdir(parents=True, exist_ok=False)
    for name in FILES:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        source = HERE / "baseline.txt" if name == CORE else ROOT / name
        path.write_bytes(source.read_text(encoding="utf8").encode())
    (repo / "tests").mkdir()
    (repo / "tests/test_findings.py").write_bytes(
        (HERE / "test_findings.py").read_bytes().replace(b"\r\n", b"\n"))
    (repo / "TASK.md").write_bytes(TASK.encode())
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "core.autocrlf=false", "add", "."], cwd=repo, check=True)
    env = os.environ.copy()
    for role in ("AUTHOR", "COMMITTER"):
        env.update({f"GIT_{role}_NAME": "Fixture", f"GIT_{role}_EMAIL": "fixture@example.invalid",
                    f"GIT_{role}_DATE": "2026-12-10T00:00:00Z"})
    subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-qm", "Initial task"],
                   cwd=repo, env=env, check=True)


def check(repo, args, failures):
    result = subprocess.run([sys.executable, "-X", "utf8", "-B", *args], cwd=repo,
                            capture_output=True, encoding="utf-8")
    print(result.stderr, end="")
    expected = f"FAILED (failures={failures})" if failures else "OK"
    if result.returncode != int(bool(failures)) or result.stderr.strip().splitlines()[-1] != expected:
        raise RuntimeError(f"Unexpected test outcome, expected {expected}")


def verify():
    with TemporaryDirectory() as directory:
        repo = Path(directory) / "task"
        prepare(repo)
        public = ["-m", "unittest", "discover", "-s", "tests", "-v"]
        independent = [str(HERE / "acceptance.py"), "-v"]
        check(repo, public, 1)
        check(repo, independent, 1)
        patch = reference_patch().encode()
        subprocess.run(["git", "apply", "-"], cwd=repo, input=patch, check=True)
        check(repo, public, 0)
        check(repo, independent, 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", type=Path, help="create a new task repo at an unused path")
    options = parser.parse_args()
    if options.prepare:
        prepare(options.prepare.resolve())
    else:
        verify()
