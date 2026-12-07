"""云端文件登记；不保存凭据，不宣称备份了服务端解析正文。"""
import json
from .session_memory import atomic_text


class DocumentRegistry:
    def __init__(self, directory):
        self.path = directory / 'documents.json'
        self.records = json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {}
        if not isinstance(self.records, dict):
            raise ValueError('文档登记损坏')

    def put(self, key, record):
        self.records[key] = record
        atomic_text(self.path, json.dumps(self.records, ensure_ascii=False, indent=2))
