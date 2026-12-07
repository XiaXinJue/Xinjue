"""DeepSeek 独立 OCR：只返回文本，不写入 Files，不自动重试。"""
import os
import httpx2


class DeepSeekOCR:
    def __init__(self, profile, *, client=None):
        if profile.provider != 'deepseek':
            raise ValueError('当前 OCR 后端仅支持 DeepSeek')
        key = os.getenv(profile.api_key_env, '').strip()
        if not key:
            raise ValueError('请配置 DeepSeek 密钥环境变量')
        self.client = client or httpx2.Client(timeout=180.0)
        self.url = profile.base_url.rstrip('/') + '/v1/tools/ocr'
        self.headers = {'Authorization': 'Bearer ' + key}

    def extract(self, stream):
        response = self.client.post(self.url, headers=self.headers,
            data={'purpose': 'text_recognition'}, files={'file': (stream.name, stream)})
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict) or result.get('error'):
            raise ValueError('云端 OCR 失败或超时，未生成可索引资料')
        pages = result.get('pages')
        if not isinstance(pages, list) or not pages or result.get('page_count') != len(pages):
            raise ValueError('OCR 页数或结构无效')
        for index, page in enumerate(pages):
            if not isinstance(page, dict) or page.get('index') != index or page.get('finish_reason') not in ('stop', 'length') or not isinstance(page.get('text'), str):
                raise ValueError('OCR 页面结构、编号或结束状态异常')
        return pages

    def close(self):
        self.client.close()
