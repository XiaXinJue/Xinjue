"""安装经校验的官方 DeepSeek V4 tokenizer 数据，不执行下载包中的代码。"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import urllib.request
import zipfile
from ..paths import PROJECT_ROOT

URL = 'https://cdn.deepseek.com/api-docs/deepseek_v4_tokenizer.zip'
SHA256 = '89085f12ef79460ac5f66d1119325ddfc694b4ab209d80bbd81d35f081dc9614'


def install(archive=None):
    if archive is None:
        with urllib.request.urlopen(URL, timeout=30) as response:
            raw = response.read(32 * 1024 * 1024 + 1)
    else:
        raw = Path(archive).read_bytes()
    if len(raw) > 32 * 1024 * 1024:
        raise ValueError('tokenizer压缩包超过大小上限')
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        member = package.getinfo('deepseek_v4_tokenizer/tokenizer.json')
        if member.file_size > 32 * 1024 * 1024:
            raise ValueError('tokenizer解压大小超过上限')
        data = package.read(member)
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError('官方tokenizer内容已变化；请核对版本后更新指纹，不自动接受新数据')
    target = PROJECT_ROOT / 'data/tokenizers/deepseek-v4'
    target.mkdir(parents=True, exist_ok=True)
    temporary = target / 'tokenizer.json.tmp'
    temporary.write_bytes(data)
    os.replace(temporary, target / 'tokenizer.json')
    (target / 'provenance.json').write_text(json.dumps({'url': URL, 'sha256': SHA256}, indent=2), encoding='utf-8')
    return target / 'tokenizer.json'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', help='已下载的官方zip路径；省略时访问官方CDN')
    args = parser.parse_args()
    print(install(args.archive))


if __name__ == '__main__':
    main()
