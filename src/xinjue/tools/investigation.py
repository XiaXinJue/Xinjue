"""调查清单的工具协议；状态由核心管理，不在工具层保存。"""
from .documents import definition


SOURCE = {"type": "object", "properties": {
    "path": {"type": "string"}, "sha256": {"type": "string"},
    "start_line": {"type": "integer"}, "end_line": {"type": "integer"}},
    "required": ["path", "sha256", "start_line", "end_line"], "additionalProperties": False}

INVESTIGATION_TOOL = definition("update_investigation",
    "资料任务先列出待答问题（含条件/例外），调查后更新清单。items完整替换问题列表，不改实际读取记录。"
    "pending待查，supported表示模型认为有证据（sources必须来自已回读范围），unknown需说明调查后仍未知。"
    "必要项用required_ids中的item_id回填，question可写自然语言；省略的必要项保留。结束前填写finding，含期间、单位和出处或已查缺口。",
    {"items": {"type": "array", "minItems": 1, "maxItems": 6, "items": {
        "type": "object", "properties": {"question": {"type": "string", "maxLength": 160},
        "status": {"type": "string", "enum": ["pending", "supported", "unknown"]},
        "item_id": {"type": "string", "description": "必要项的固定编号，如 E1；自选问题省略。"},
        "finding": {"type": "string", "maxLength": 400, "description": "一条可独立核对的完整结论。最终答复中将该句原样单列一行，程序会附上登记的来源。"},
        "finding_kind": {"type": "string", "enum": ["fact", "calculation", "inference"],
                         "description": "分别表示原文明示、根据原文计算、根据原文推断。"},
        "sources": {"type": "array", "maxItems": 4, "items": SOURCE}},
        "required": ["question", "status", "sources"], "additionalProperties": False}}}, ["items"])
