"""应用服务集成测试：验证UI解耦、事件、错误恢复及运行中并发保护。"""
import io
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.xinjue.application.service import AgentService
from src.xinjue.core import agent
from src.xinjue.storage import trace as trace_module
from tests.test_session_memory import response


class ServiceTests(unittest.TestCase):
    """通过真实存储、模拟模型测试服务，所有文件写入临时目录。"""
    def setUp(self):
        """初始化隔离存储和事件收集器。"""
        self.temp = TemporaryDirectory()
        self.events = []
        self.service = AgentService(session_root=Path(self.temp.name)/"sessions", on_event=self.events.append)
        self.run_patch = patch.object(trace_module, "RUNS_DIR", Path(self.temp.name)/"runs")
        self.run_patch.start()

    def tearDown(self):
        """释放会话锁、恢复补丁并清除临时文件。"""
        self.service.close()
        self.run_patch.stop()
        self.temp.cleanup()

    def test_result_events_and_no_console_output(self):
        """服务返回结构化结果并发出事件，核心不输出终端文字。"""
        self.service.open_session()
        output = io.StringIO()
        with patch.object(agent, "chat", return_value=response("你好")), redirect_stdout(output):
            result = self.service.send_message("你好")
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.answer, "你好")
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(self.events[0]["event"], "run_start")
        self.assertEqual(self.events[-1]["event"], "run_end")
        self.assertTrue(result.trace_path.exists())

    def test_model_failure_can_be_followed_by_new_request(self):
        """模型异常返回失败结果、释放任务锁，下一次提交仍可运行。"""
        self.service.open_session()
        with patch.object(agent, "chat", side_effect=RuntimeError("simulated")):
            result = self.service.send_message("测试")
        self.assertEqual(result.status, "error")
        self.assertEqual(result.error_type, "RuntimeError")
        question, failed = self.service.conversation_history(self.service.session)
        self.assertEqual([question['text'], failed['text']], ['测试', result.answer])
        self.assertEqual(failed['status'], 'error')
        with patch.object(agent, "chat", return_value=response("继续")):
            self.assertEqual(self.service.send_message("继续").status, "completed")

    def test_reopen_recovers_pending_turn_once_without_replay(self):
        from src.xinjue.storage import conversation

        session = self.service.open_session()
        run_id = '1' * 32
        conversation.begin_turn(session, run_id, '待核对', {})
        self.service.close()
        with patch.object(agent, 'chat') as model:
            for _ in range(2):
                session = self.service.open_session(session.session_id)
                rows = self.service.conversation_history(session)
                self.assertEqual([row['turn_id'] for row in rows], [run_id, run_id])
                self.assertEqual(rows[-1]['status'], 'interrupted')
                self.service.close()
            model.assert_not_called()

    def test_legacy_browser_then_cli_keeps_repeated_turns_and_original_file(self):
        import json

        session = self.service.open_session()
        rows = [{'role': 'user', 'text': '重复问题'}, {'role': 'assistant', 'text': '相同答复',
                 'reports': ['旧报告.md'], 'reads': []}]
        path = session.directory / 'browser-history.json'
        path.write_text(json.dumps({'run_id': 'old', 'messages': rows}), encoding='utf-8')
        original = path.read_bytes()
        run_id = '2' * 32
        prefix = f'{session.session_id}/{run_id}:'
        session.state.update(last_run_id=run_id, latest_request={'text': '重复问题', 'source': prefix+'1'},
                             latest_answer={'text': '相同答复', 'source': prefix+'2'})
        pairs = [{'role': row['role'], 'content': row['text']} for row in rows]
        session.checkpoint(session.messages + pairs + pairs)
        session.save()
        with patch.object(agent, 'chat', return_value=response('新答复')):
            self.service.send_message('新问题')
        history = self.service.conversation_history(session)
        self.assertEqual([row['text'] for row in history], ['重复问题', '相同答复'] * 2 + ['新问题', '新答复'])
        self.assertEqual(history[1]['reports'], ['旧报告.md'])
        self.assertEqual(history[1]['source_paths'], {})
        self.assertTrue(history[3]['evidence_unavailable'])
        self.assertEqual(path.read_bytes(), original)

    def test_reentrant_submission_and_switch_are_rejected(self):
        """事件到来时再次提交、切换、关闭必须被拒绝，不破坏当前任务。"""
        session = self.service.open_session()
        def callback(entry):
            """模拟UI在任务开始时重复触发按钮。"""
            if entry["event"] == "run_start":
                for action in (lambda: self.service.send_message("重复"),
                               self.service.open_session, self.service.close):
                    with self.assertRaises(RuntimeError):
                        action()
        self.service.on_event = callback
        with patch.object(agent, "chat", return_value=response("完成")):
            result = self.service.send_message("开始")
        self.assertEqual(result.status, "completed")
        self.assertEqual(self.service.session.session_id, session.session_id)

    def test_display_failure_does_not_abort_task(self):
        """界面监听器失败不得导致已执行工具被重试，错误通过结果返回。"""
        self.service.open_session()
        def broken(entry):
            """模拟界面渲染失败。"""
            raise ValueError("display error")
        self.service.on_event = broken
        with patch.object(agent, "chat", return_value=response("完成")):
            result = self.service.send_message("开始")
        self.assertEqual(result.status, "completed")
        self.assertTrue(result.observer_errors)

    def test_failed_switch_preserves_current_session(self):
        """不存在的会话切换失败后仍可继续原会话。"""
        session = self.service.open_session()
        with self.assertRaises(ValueError):
            self.service.open_session("0" * 32)
        self.assertIs(self.service.session, session)

    def test_input_validation(self):
        """缺少会话或输入为空时，在发送模型请求前拒绝。"""
        with self.assertRaises(ValueError):
            self.service.send_message("hello")
        self.service.open_session()
        with self.assertRaises(ValueError):
            self.service.send_message(" ")

    def test_injected_runs_root_and_session_snapshot(self):
        from dataclasses import FrozenInstanceError
        runs = Path(self.temp.name) / 'isolated_runs'
        service = AgentService(session_root=Path(self.temp.name) / 'isolated_sessions', runs_root=runs)
        try:
            service.open_session()
            info = service.session_info()
            with self.assertRaises(FrozenInstanceError):
                info.status = 'changed'
            with patch.object(agent, 'chat', return_value=response('ok')):
                result = service.send_message('hello')
            self.assertEqual(result.status, 'completed')
            self.assertEqual(result.trace_path.parent, runs)
            self.assertTrue(result.trace_path.is_file())
            self.assertEqual(info.status, 'new')
            self.assertEqual(service.session_info().status, 'completed')
        finally:
            service.close()
