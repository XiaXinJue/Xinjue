"""受workspace边界限制的文本分页工具。"""
READ_FILE_TOOL = {
    "type": "function",
    "function": {
        "name": "read_file",
        "description": (
            "需要查看已知路径的文本文件内容时使用。"
            "只能读取 workspace 目录内的 UTF-8 文本文件，"
            "不能搜索文件、写入文件或读取 PDF 和图片。"
            "path 使用相对路径，例如 notes.txt。"
            "成功返回 ok、path、带行号的 content、total_lines、"
            "has_more 和 next_start_line。"
            "has_more=true 表示尚未读完，"
            "可用 next_start_line 作为下一次的 start_line 继续读取。"
            "失败返回 ok=false 和 error。"
            "每次正文最多 2000 字符；支持大文件分段读取。返回 start_line/end_line/sha256 供引用。"
            "如果起始行本身超过上限，则返回错误，当前不支持行内分页。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": (
                        "相对于 workspace 的文件路径，例如 notes.txt。"
                    ),
                },
                "start_line": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "起始行号，从 1 开始；省略时为 1。",
                },
                "max_lines": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "description": "最多读取的行数；省略时为 100。",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
}

from ..knowledge.files import resolve_path
from ..knowledge.documents import line_range
from ..paths import PROJECT_ROOT

MAX_CONTENT_CHARS = 2000

WORKSPACE_ROOT = (PROJECT_ROOT / "workspace").resolve()


def read_file(
    path: str,
    start_line: int = 1,
    max_lines: int = 100,
    *, root=None, expected_sha256=None,
) -> dict:
    """读取workspace内UTF-8文本的一页完整行。

    path为相对路径，start_line从1开始，max_lines范围1至200。
    正文最多2000字符，返回行号、has_more和续读位置；路径越界、
    文件错误或起始行超长时抛ValueError。单支持大文件分段读取，返回版本指纹和行号。"""
    if not isinstance(path, str) or not path.strip():
        raise ValueError("path 必须是非空字符串")

    if type(start_line) is not int or start_line < 1:
        raise ValueError("start_line 必须是大于等于 1 的整数")

    if type(max_lines) is not int or not 1 <= max_lines <= 200:
        raise ValueError("max_lines 必须是 1 到 200 之间的整数")

    library_root = WORKSPACE_ROOT if root is None else root
    target = resolve_path(library_root, path)

    if not target.is_file():
        raise ValueError("文件不存在，或者路径不是普通文件")

    selected, total_lines, stats = line_range(library_root, path, start_line, start_line + max_lines - 1)
    fingerprint = stats['sha256']

    if expected_sha256 is not None and expected_sha256 != fingerprint:
        raise ValueError('资料版本不匹配，请重新检索')


    output_lines = []
    content_chars = 0

    for line_number, text in enumerate(selected, start=start_line):
        formatted_line = f"{line_number}: {text}"

        extra_chars = len(formatted_line)
        if output_lines:
            extra_chars += 1

        if content_chars + extra_chars > MAX_CONTENT_CHARS:
            # 第一层：这一行放不下了

            if not output_lines:
                # 第二层：之前一行都没装进去，无法返回有效内容
                raise ValueError(
                    f"第 {line_number} 行超过单次正文字符上限，当前不支持行内分页"
                )

            # 之前已装入一些行，结束循环，返回这些行
            break
        else:
            output_lines.append(formatted_line)
            content_chars += extra_chars

    content = "\n".join(output_lines)

    next_line = start_line + len(output_lines)
    has_more = next_line <= total_lines

    return {
        **({'coverage_gap': stats['coverage_gap']} if 'coverage_gap' in stats else {}),
        "ok": True,
        "path": target.relative_to(resolve_path(library_root, ".")).as_posix(),
        "content": content,
        "total_lines": total_lines,
        "start_line": start_line,
        "end_line": start_line + len(output_lines) - 1,
        "sha256": fingerprint,
        "has_more": has_more,
        "next_start_line": next_line if has_more else None,
    }