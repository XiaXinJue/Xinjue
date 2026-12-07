"""资料发现工具，默认只访问 workspace。"""
from ..knowledge.reading import list_with_scale
from ..paths import PROJECT_ROOT

LIST_FILES_TOOL = {
    "type": "function",
    "function": {
        "name": "list_files",
        "description": "列出资料目录及md/txt；服务工具自动附带当前页最多10项的规模及读取建议，无需再统计同版本文件。name_contains按文件名子串筛选，默认不递归。小文件优先全文读；大文件先扩展近义词搜索再回读。has_more用next_offset翻页；scan_complete=false不可声称查全。链接跳过。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "相对目录，默认 ."},
                "name_contains": {"type": "string"},
                "recursive": {"type": "boolean"},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50}
            },
            "additionalProperties": False
        }
    }
}


def list_files(path=".", name_contains="", recursive=False, offset=0, limit=20, *, max_result_bytes=6000):
    return list_with_scale(PROJECT_ROOT / "workspace", path, name_contains, recursive, offset, limit,
                           max_result_bytes=max_result_bytes)
