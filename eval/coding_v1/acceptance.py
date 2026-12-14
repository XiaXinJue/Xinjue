"""Independent acceptance tests executed against the generated task repository."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from src.xinjue.core.investigation import Investigation


class Acceptance(unittest.TestCase):
    def setUp(self):
        self.state = Investigation()
        source = dict(path="policy.txt", sha256="abc", start_line=7, end_line=8)
        self.state.observe("read_document", {}, dict(source, ok=True, content="需要复核。"))
        self.item = dict(question="审批", finding="需要复核。", status="supported", sources=[source])
        self.state.update([self.item])

    def test_list_and_negation(self):
        self.assertEqual(self.state.with_audit("- 需要复核。\n不能确认需要复核。"),
                         "- 需要复核。（登记来源：policy.txt 第7–8行）\n不能确认需要复核。")

    def test_withdrawn(self):
        self.state.update([dict(self.item, status="unknown")])
        self.assertEqual(self.state.with_audit("需要复核。"), "需要复核。")


if __name__ == "__main__":
    unittest.main()
