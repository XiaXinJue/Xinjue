"""持久化与检索的离线集成测试，所有文件写入临时目录。"""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.xinjue.core import agent
from src.xinjue.interfaces import cli
from src.xinjue.storage import trace as trace_module
from src.xinjue.storage.session_memory import (Session, search_memory, list_sessions,
    SUMMARY_MARKER)
from src.xinjue.core.request_context import with_retrieved_context


def response(content="正常回答", calls=None, reason="stop"):
    """构造不访问API的模型响应替身。"""
    message = Mock(content=content, tool_calls=calls or [])
    message.model_dump.return_value = {"role": "assistant", "content": content}
    return SimpleNamespace(message=message, finish_reason=reason, model="fake", usage=None)


class MemoryTests(unittest.TestCase):
    """验证 MemoryTests。"""
    def setUp(self):
        """建立隔离临时目录和依赖补丁。"""
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name) / "sessions"
        self.sessions = []
        self.patch_runs = patch.object(trace_module, "RUNS_DIR", Path(self.temp.name) / "runs")
        self.patch_runs.start()

    def tearDown(self):
        """释放锁、恢复补丁并清理临时目录。"""
        for session in self.sessions:
            session.close()
        self.patch_runs.stop()
        self.temp.cleanup()

    def session(self, sid=None):
        """在临时目录创建或恢复会话，并登记清理。"""
        session = Session(sid, root=self.root)
        self.sessions.append(session)
        return session

    def event(self, session, event, **data):
        """用真实Trace向测试会话写入事件。"""
        trace = trace_module.Trace(session=session)
        trace.record(event, **data)
        return trace

    def test_save_restore_and_notes(self):
        """验证 save restore and notes。"""
        session = self.session()
        trace = trace_module.Trace(session=session)
        messages = session.messages + [{"role": "user", "content": "压缩预算是多少"}]
        trace.record("run_start", user_input="压缩预算是多少")
        trace.record("history_checkpoint", messages=messages)
        messages.append({"role": "assistant", "content": "输入预算6656"})
        trace.record("history_checkpoint", messages=messages)
        trace.record("final_answer", content="输入预算6656")
        trace.record("run_end", status="completed")
        sid = session.session_id
        session.close()
        restored = self.session(sid)
        self.assertEqual(restored.messages, messages)
        self.assertEqual(restored.state["status"], "completed")
        self.assertIn(sid, restored.state["latest_answer"]["source"])
        self.assertIn("未核验", (restored.directory / "SESSION.md").read_text(encoding="utf-8"))
        self.assertEqual(len(list_sessions(self.root)), 1)

    def test_invalid_path_and_parallel_writer(self):
        """验证 invalid path and parallel writer。"""
        with self.assertRaises(ValueError):
            self.session("../outside")
        with self.assertRaises(ValueError):
            self.session("0" * 32)
        session = self.session()
        with self.assertRaises(ValueError):
            self.session(session.session_id)

    def test_incomplete_tool_group_never_saved(self):
        """验证 incomplete tool group never saved。"""
        session = self.session()
        original = session.messages
        invalid = original + [{"role": "assistant", "tool_calls": [{"id": "pending"}]}]
        with self.assertRaises(ValueError):
            session.checkpoint(invalid)
        self.assertEqual(session.messages, original)

    def test_interruption_restores_checkpoint_without_replay(self):
        """验证 interruption restores checkpoint without replay。"""
        session = self.session()
        trace = trace_module.Trace(session=session)
        messages = session.messages + [{"role": "user", "content": "读取订单"}]
        trace.record("run_start", user_input="读取订单")
        trace.record("history_checkpoint", messages=messages)
        trace.record("tool_result", name="read_file", result={"content": "订单120元"})
        sid = session.session_id
        session.close()
        restored = self.session(sid)
        self.assertEqual(restored.state["status"], "interrupted")
        self.assertEqual(restored.messages, messages)
        self.assertTrue(search_memory("订单", root=self.root))

    def test_cross_session_retrieval_and_scope(self):
        """验证 cross session retrieval and scope。"""
        one, two = self.session(), self.session()
        self.event(one, "final_answer", content="压缩预算是6656，来源为配置。")
        self.event(two, "final_answer", content="文件分页最多2000字符")
        hits = search_memory("压缩预算", root=self.root)
        self.assertTrue(hits)
        self.assertTrue(hits[0]["source"].startswith(one.session_id))
        self.assertEqual(hits[0]["kind"], "model_answer_unverified")
        self.assertEqual(search_memory("压缩预算", root=self.root, session_id=two.session_id), [])
        self.assertEqual(search_memory("完全无关的火星", root=self.root), [])

    def test_matching_excerpt_and_truncated_tail(self):
        """验证 matching excerpt and truncated tail。"""
        session = self.session()
        self.event(session, "tool_result", name="read_file", result={"text": "a" * 2200 + "唯一订单编号ZX987"})
        with (session.directory / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write('{"broken":')
        self.event(session, "final_answer", content="新增恢复记录")
        hits = search_memory("订单编号ZX987", root=self.root)
        self.assertIn("ZX987", hits[0]["text"])
        self.assertGreater(hits[0]["offset"], 0)
        self.assertTrue(search_memory("恢复记录", root=self.root))

    def test_retrieval_ephemeral_and_budgeted(self):
        """验证 retrieval ephemeral and budgeted。"""
        messages = [{"role": "system", "content": "规则"}, {"role": "user", "content": "当前问题"}]
        before = copy.deepcopy(messages)
        hits = [{"source": "example:1", "text": "历史内容", "kind": "model_answer_unverified"}]
        kwargs = dict(context_budget_tokens=8192, max_output_tokens=1024, safety_margin_tokens=512)
        candidate, selected = with_retrieved_context(messages, [], hits, **kwargs)
        self.assertEqual(messages, before)
        self.assertEqual(candidate[1]["role"], "assistant")
        self.assertTrue(selected)
        candidate, selected = with_retrieved_context(messages, [{"description": "x" * 6400}], hits, **kwargs)
        self.assertEqual(candidate, messages)
        self.assertFalse(selected)

    def test_compression_summary_saved_with_provenance(self):
        """验证 compression summary saved with provenance。"""
        session = self.session()
        summary = {k: [] for k in ("goal", "constraints", "facts_with_sources", "completed", "failures", "pending")}
        summary["goal"] = ["测试任务"]
        messages = session.messages + [{"role": "assistant", "content": SUMMARY_MARKER + json.dumps(summary)},
                                       {"role": "user", "content": "继续"}]
        self.event(session, "context_compression_end", status="completed", messages=messages)
        self.assertEqual(session.state["summary"]["content"], summary)
        self.assertEqual(session.state["summary"]["verification"], "model_summary_unverified")
        self.assertEqual(session.messages, messages)

    def test_agent_retrieval_not_persisted(self):
        """验证 agent retrieval not persisted。"""
        session = self.session()
        trace = trace_module.Trace(session=session)
        messages = session.messages + [{"role": "user", "content": "预算多少"}]
        trace.record("run_start", user_input="预算多少")
        trace.record("history_checkpoint", messages=messages)
        hits = [{"source": "old:1", "text": "预算6656"}]
        with patch.object(agent, "chat", return_value=response("6656")) as chat:
            self.assertEqual(agent.run_turn(messages, trace, retrieved_hits=hits), "6656")
            request = chat.call_args.args[0]
            self.assertTrue(any("历史检索资料" in (m.get("content") or "") for m in request))
        self.assertFalse(any("历史检索资料" in (m.get("content") or "") for m in session.messages))
        self.assertEqual(session.state["status"], "completed")

    def test_normal_tool_cycle_persists_paired_checkpoint(self):
        """验证 normal tool cycle persists paired checkpoint。"""
        session = self.session()
        trace = trace_module.Trace(session=session)
        call = SimpleNamespace(id="c1", function=SimpleNamespace(name="calculate", arguments="{}"))
        first = response(None, [call], "tool_calls")
        first.message.model_dump.return_value = {"role": "assistant", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "calculate", "arguments": "{}"}}]}
        messages = session.messages + [{"role": "user", "content": "计算"}]
        with patch.object(agent, "chat", side_effect=[first, response("结果3")]) as chat, \
             patch.object(agent, "execute_tool", return_value={"value": 3}) as execute, patch("builtins.print"):
            self.assertEqual(agent.run_turn(messages, trace), "结果3")
        self.assertEqual(chat.call_count, 2)
        execute.assert_called_once()
        self.assertEqual([m["role"] for m in session.messages], ["system", "user", "assistant", "tool", "assistant"])

    def test_cli_round_trip_without_api(self):
        """验证 cli round trip without api。"""
        with patch("sys.argv", ["xinjue"]), \
             patch("builtins.input", side_effect=["记住测试编号ABC123", "/exit"]), \
             patch.object(agent, "chat", return_value=response("已记录ABC123")), patch("builtins.print"):
            cli.main(session_root=self.root)
        sid = list_sessions(self.root)[0]["session_id"]
        with patch("sys.argv", ["xinjue", "--session", sid]), \
             patch("builtins.input", side_effect=["编号是什么", "/exit"]), \
             patch.object(agent, "chat", return_value=response("ABC123")) as chat, patch("builtins.print"):
            cli.main(session_root=self.root)
            self.assertTrue(any("ABC123" in (m.get("content") or "") for m in chat.call_args.args[0]))
        self.assertEqual(list_sessions(self.root)[0]["status"], "completed")

    def test_corrupt_state_refuses_restore(self):
        """验证 corrupt state refuses restore。"""
        session = self.session()
        sid = session.session_id
        session.close()
        (session.directory / "state.json").write_text("broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.session(sid)


if __name__ == "__main__":
    unittest.main(verbosity=2)
