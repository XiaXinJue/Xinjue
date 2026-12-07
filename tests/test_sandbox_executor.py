import unittest
from unittest.mock import Mock

from src.xinjue.tools.registry import SandboxExecutor, execute_tool


class SandboxDispatchTests(unittest.TestCase):
    def setUp(self):
        self.handler = Mock()
        self.tool = {
            "definition": {"function": {"parameters": {"properties": {"text": {}}}}},
            "handler": self.handler,
            "sandbox_executor": None,
        }

    def call(self, arguments='{"text":"hello"}'):
        return execute_tool("example", arguments, registry={"example": self.tool},
                            result_budget_bytes=512, runtime_context={"private": True})

    def test_missing_executor_blocks_local_handler(self):
        self.assertFalse(self.call()["ok"])
        self.handler.assert_not_called()

    def test_executor_only_receives_validated_fields(self):
        executor = Mock(spec=SandboxExecutor)
        self.tool["sandbox_executor"] = executor
        self.assertFalse(self.call('{"sandbox_executor":null}')["ok"])
        executor.execute.assert_not_called()
        executor.execute.return_value = {"ok": True}
        self.assertEqual(self.call(), {"ok": True})
        executor.execute.assert_called_once_with("example", {"text": "hello"}, result_budget_bytes=512)
        self.handler.assert_not_called()
