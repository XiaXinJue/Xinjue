"""Run the trusted local Python unittest profile and retain its output per task."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from time import monotonic
from uuid import uuid4


class CodingTestRunner:
    def __init__(self, repo):
        self.repo = repo
        self.runs = repo.parent / "test-runs"

    def run_tests(self, selector="", timeout_seconds=60):
        if not isinstance(selector, str) or (selector and not re.fullmatch(r"\w+(?:\.\w+)*", selector)):
            raise ValueError("selector 应为 unittest 用例名、类名与方法名组合或完整用例 ID")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 300:
            raise ValueError("timeout_seconds 范围为 1–300")
        run_id = uuid4().hex
        folder = self.runs / run_id
        folder.mkdir(parents=True)
        outcome = folder / "outcome.json"
        log = folder / "output.log"
        command = [sys.executable, "-I", "-X", "utf8", "-B", "-u",
                   str(Path(__file__).with_name("unittest_worker.py").resolve()), str(outcome), selector]
        started = monotonic()
        record = dict(run_id=run_id, cwd=str(self.repo), command=command, selector=selector,
                      exit_code=None, tests_run=None, failed_tests=[])
        with log.open("wb") as output:
            try:
                process = subprocess.Popen(command, cwd=self.repo, stdin=subprocess.DEVNULL, stdout=output,
                                           stderr=subprocess.STDOUT, start_new_session=os.name != "nt")
            except OSError as exc:
                record.update(status="launch_failed", error=str(exc))
            else:
                try:
                    process.wait(timeout=timeout_seconds)
                except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                    if os.name == "nt":
                        subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"),
                                        "/PID", str(process.pid), "/T", "/F"], stdout=output,
                                       stderr=subprocess.STDOUT, check=False)
                    else:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    if process.poll() is None:
                        process.kill()
                    process.wait()
                    if isinstance(exc, KeyboardInterrupt):
                        raise
                    record["status"] = "timeout"
                else:
                    if outcome.is_file():
                        record.update(json.loads(outcome.read_text(encoding="utf-8")))
                    else:
                        record["status"] = "runner_error"
                record["exit_code"] = process.returncode
        record.update(ok=record["status"] == "passed" and record["exit_code"] == 0,
                      elapsed_seconds=round(monotonic() - started, 3), log_bytes=log.stat().st_size)
        (folder / "run.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        with log.open("rb") as stream:
            stream.seek(max(0, record["log_bytes"] - 4000))
            record["log_tail"] = stream.read(4000).decode("utf-8", "replace")
        return record

    def read_test_log(self, run_id, offset=0, limit=8192):
        if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("无效运行编号")
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 32768:
            raise ValueError("需要非负字节偏移量，limit 范围为 1–32768")
        folder = self.runs / run_id
        record = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        with (folder / "output.log").open("rb") as stream:
            stream.seek(offset)
            data = stream.read(limit)
            # Finish the last UTF-8 code point so sequential pages preserve the output.
            for _ in range(3):
                following = stream.peek(1)[:1]
                if not following or following[0] & 0xc0 != 0x80:
                    break
                data += stream.read(1)
        end = offset + len(data)
        return dict(ok=True, run=record, content=data.decode("utf-8", "replace"),
                    next_offset=end, has_more=end < record["log_bytes"])
