"""有界目录枚举与共享路径检查。"""
import json
import os
from pathlib import Path


def resolve_path(root, path):
    """只接受资料根目录内的相对路径，包括解析链接后的边界。"""
    if not isinstance(path, str) or not path.strip():
        raise ValueError("path 必须是非空字符串")
    relative = Path(path)
    if relative.anchor or ":" in path:
        raise ValueError("path 必须是普通相对路径")
    root = Path(root).resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise ValueError("不能访问资料目录之外的路径")
    return target


class TextLibrary:
    """通过实例指定资料根目录；不跟随目录链接，扫描有硬上限。"""
    def __init__(self, root):
        self.root = Path(root).resolve()

    def list_files(self, path=".", name_contains="", recursive=False,
                   offset=0, limit=20, *, scan_limit=2000):
        if not isinstance(name_contains, str) or type(recursive) is not bool:
            raise ValueError("name_contains 必须是字符串，recursive 必须是布尔值")
        if type(offset) is not int or offset < 0:
            raise ValueError("offset 必须是非负整数")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("limit 必须在 1 到 50 之间")
        directory = resolve_path(self.root, path)
        if not directory.is_dir():
            raise ValueError("目录不存在或不是目录")
        entries, pending = [], [directory]
        scanned = skipped = 0
        complete = True
        try:
            while pending:
                current = pending.pop()
                with os.scandir(current) as stream:
                    for entry in stream:
                        if scanned >= scan_limit:
                            complete = False
                            break
                        scanned += 1
                        child = Path(entry.path)
                        # Windows junction 与符号链接都不遍历，防止循环或越界。
                        if entry.is_symlink() or (hasattr(child, "is_junction") and child.is_junction()):
                            skipped += 1
                            continue
                        target = resolve_path(self.root, child.relative_to(self.root).as_posix())
                        is_dir = entry.is_dir(follow_symlinks=False)
                        if is_dir and recursive:
                            pending.append(target)
                        if not is_dir and (not entry.is_file(follow_symlinks=False)
                                           or child.suffix.lower() not in (".md", ".txt")):
                            continue
                        if name_contains.casefold() not in entry.name.casefold():
                            continue
                        entries.append({"path": child.relative_to(self.root).as_posix(),
                                        "type": "directory" if is_dir else "file"})
                if not complete:
                    break
        except OSError as exc:
            raise ValueError("目录扫描失败，请检查权限或文件是否变化") from exc
        entries.sort(key=lambda item: (item["path"].casefold(), item["path"]))
        page = []
        for item in entries[offset:offset + limit]:
            if len(json.dumps(page + [item], ensure_ascii=False).encode("utf-8")) > 3000:
                if not page:
                    raise ValueError("单条路径超过输出限制，请缩小目录范围")
                break
            page.append(item)
        more = offset + len(page) < len(entries)
        return {"ok": True, "entries": page, "has_more": more,
                "next_offset": offset + len(page) if more else None,
                "scan_complete": complete, "scanned_entries": scanned,
                "skipped_links": skipped,
                "note": "分页基于本次扫描；目录变化可能影响分页。扫描不完整时请缩小目录范围。"}
