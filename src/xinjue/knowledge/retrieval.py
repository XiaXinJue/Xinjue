"""可替换的资料检索边界；检索结果始终定位到可回读的原文。"""
from typing import Protocol

from .documents import search_documents


class DocumentRetriever(Protocol):
    """后续语义实现也返回 matches、has_more、next_offset、scan_complete。

    每条命中须包含 path/start_line/end_line/sha256/content；分页与覆盖状态
    不得因更换检索方式而省略。关键词参数是当前查询表达，不限定底层算法。
    """

    def search(self, root, keywords, path=".", mode="any", offset=0, limit=5) -> dict: ...


class KeywordRetriever:
    def search(self, root, keywords, path=".", mode="any", offset=0, limit=5):
        result = search_documents(root, keywords, path, mode, offset, limit)
        result["retrieval_method"] = "keyword"
        return result
