"""仅创建独立 Markdown 报告，不覆盖已有文件。"""
from pathlib import Path
import re
import json
from uuid import uuid4


def report_excerpt(content, limit=1200):
    """截取结论章节的完整原文行；不重新概括，省略时明确标记。"""
    lines = content.splitlines()
    start = next((i for i, line in enumerate(lines) if re.match(r'^#{1,6}\s+.*结论', line)), None)
    if start is None:
        return ''
    selected = []
    length = 0
    for line in lines[start:]:
        if selected and line.startswith('#'):
            break
        if length + len(line) + 1 > limit:
            selected.append('（此处省略，请阅读完整报告。）')
            break
        selected.append(line)
        length += len(line) + 1
    return '\n'.join(selected).strip()


def validate_report(filename, content):
    if (not isinstance(filename, str) or not re.fullmatch(r"[\w-][\w .-]{0,99}\.md", filename)
            or filename.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *[f"COM{i}" for i in range(1, 10)], *[f"LPT{i}" for i in range(1, 10)]}):
        raise ValueError("filename 必须是普通 .md 文件名，不允许目录或保留名称")
    if not isinstance(content, str) or not content.strip() or len(content.encode("utf-8")) > 64000:
        raise ValueError("报告必须非空且不超过 64000 UTF-8 字节")


def save_review_draft(root, filename, content, sources, decision):
    """独立草稿，不冒充正式报告；每次尝试使用不同名称。"""
    validate_report(filename, content)
    output = Path(root).resolve()
    draft_root = (output/'drafts').resolve()
    if not draft_root.is_relative_to(output):
        raise ValueError('草稿目录不能位于输出目录之外')
    status = 'needs_revision' if decision.get('error_code') == 'report_needs_revision' else 'review_incomplete'
    name = 'draft-' + uuid4().hex + '.md'
    metadata = {'requested_filename':filename, 'review_status':status, 'error_code':decision.get('error_code'),
                'issues':decision.get('issues', []), 'sources':sources}
    header = '# 未通过正式交付的草稿\n\n状态：' + status + '\n\n复核未通过或未完成，不是正式报告。\n\n'
    body = header + '```json\n' + json.dumps(metadata,ensure_ascii=False,indent=2) + '\n```\n\n---\n\n' + content
    # 草稿的状态与来源元数据也计入同一64KB限制，超过时明确返回归档失败。
    return dict(save_markdown(draft_root, name, body), review_status=status)


def save_markdown(root, filename, content):
    validate_report(filename, content)
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    target = root / filename
    try:
        with target.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
    except FileExistsError as exc:
        raise ValueError("报告已存在，请换一个文件名；不会覆盖") from exc
    except OSError as exc:
        raise ValueError("报告写入失败，请检查输出目录；可能留下未完成文件") from exc
    return {"ok": True, "path": str(target), "bytes": len(content.encode("utf-8")),
            "note": "已保存；来源校验只证明文件版本与行号有效，不证明报告结论正确。"}
