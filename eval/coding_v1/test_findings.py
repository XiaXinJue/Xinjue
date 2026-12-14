"""Public regression and reproduction cases copied into the task repository."""
import unittest

from src.xinjue.core.investigation import Investigation


class FindingTests(unittest.TestCase):
    def test_unregistered_answer_is_preserved(self):
        self.assertEqual(Investigation().with_audit("期限未知。"), "期限未知。")

    def test_supported_finding(self):
        state = Investigation()
        source = dict(path="合同.md", sha256="v1", start_line=2, end_line=2)
        state.observe("read_file", {}, dict(source, ok=True, content="期限为三天。"))
        state.update([dict(question="期限", finding="期限为三天。", status="supported",
                           sources=[source])])
        self.assertEqual(state.with_audit("期限为三天。"), "期限为三天。（登记来源：合同.md 第2–2行）")
