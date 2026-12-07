"""Session-scoped visual attachments and DeepSeek speech requests."""
from base64 import b64encode
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import uuid4
import os
import re

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError


def image_path(directory, key):
    if not re.fullmatch('[a-f0-9]{64}', key):
        raise ValueError('图片编号无效')
    path = directory / 'images' / (key + '.jpg')
    if not path.is_file():
        raise ValueError('会话中找不到这张图片')
    return path


def save_image(directory, raw):
    try:
        with Image.open(BytesIO(raw), formats=('JPEG', 'PNG', 'WEBP', 'GIF')) as original:
            if original.width * original.height > 24_000_000:
                raise ValueError('图片超过 2400 万像素')
            original.thumbnail((1536, 1536))
            normalized = ImageOps.exif_transpose(original).convert('RGB')
            out = BytesIO()
            normalized.save(out, 'JPEG', quality=88)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError('请选择有效的 JPEG、PNG、GIF 或 WebP 图片') from exc
    data = out.getvalue()
    key = sha256(data).hexdigest()
    folder = directory / 'images'
    folder.mkdir(exist_ok=True)
    target = folder / (key + '.jpg')
    if not target.exists():
        tmp = folder / uuid4().hex
        try:
            tmp.write_bytes(data)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
    return key


def visual_content(directory, key, text):
    encoded = b64encode(image_path(directory, key).read_bytes()).decode('ascii')
    return [{'type': 'text', 'text': text}, {'type': 'image_url',
            'image_url': {'url': 'data:image/jpeg;base64,' + encoded}}]


async def speech_request(profile, endpoint, **kwargs):
    if profile.provider != 'deepseek':
        raise ValueError('语音功能需要 DeepSeek 服务')
    key = os.getenv(profile.api_key_env, '').strip()
    if not key:
        raise ValueError('请配置模型密钥')
    async with httpx.AsyncClient(timeout=90) as client:
        try:
            response = await client.post('https://api.deepseek.com/v1/tools/' + endpoint,
                                         headers={'Authorization': 'Bearer ' + key}, **kwargs)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise ValueError(f'语音服务返回 HTTP {exc.response.status_code}') from exc
        except httpx.RequestError as exc:
            raise ValueError('语音服务连接失败') from exc
    return response


def speech_parts(text):
    parts, chars, size = [], [], 0
    for char in text:
        cost = 1 if char.isascii() else 2
        if size + cost > 9500:
            parts.append(''.join(chars))
            chars, size = [], 0
        chars.append(char)
        size += cost
    if chars:
        parts.append(''.join(chars))
    return parts
