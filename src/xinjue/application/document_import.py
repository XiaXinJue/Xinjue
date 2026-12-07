"""显式云端 OCR 导入；原文件、转换结果双重校验，复用文本向量索引。"""
import hashlib
import json
import logging
import re
import sqlite3
from contextlib import closing
from io import BytesIO
from threading import Lock
from pathlib import Path
from ..storage.session_memory import atomic_text
from ..knowledge.documents import GAP_HEADER


# PDFium 不支持同一进程内多线程同时调用。
_pdf_lock = Lock()


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''):
            h.update(block)
    return h.hexdigest()


def manifest_path(index):
    return Path(str(index) + '.sources.json')


def read_sources(index):
    path = manifest_path(index)
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


def validate_sources(root, sources):
    root = Path(root).resolve()
    if not isinstance(sources, dict):
        raise ValueError('导入来源清单损坏')
    for name, row in sources.items():
        target = (root / name).resolve()
        if target.parent != root:
            raise ValueError('转换资料路径越界')
        try:
            valid = digest(row['source']) == row['source_sha256'] and digest(target) == row['text_sha256']
        except (OSError, KeyError, TypeError):
            valid = False
        if not valid:
            raise ValueError('原文件或OCR文本发生变化/缺失，请重新导入并重建索引；未调用embedding')


def _read_region(image, bounds, depth, page, ocr, blocks, persist, budget):
    """坐标使用半开区间。空白行切分无重叠；其他切点须核对重叠文字。"""
    top, bottom = bounds
    key = f"{top}:{bottom}"
    entry = blocks.get(key, {})
    if "text" in entry:
        return entry["text"]
    region = image.crop((0, top, image.width, bottom))
    if region.getextrema()[0] >= 245:
        return ""
    if not entry and depth:
        if not budget[0]:
            return None
        budget[0] -= 1
        with BytesIO() as stream:
            stream.name = f"page-{page}-{top}-{bottom}.png"
            region.save(stream, format="PNG")
            stream.seek(0)
            rows = ocr.extract(stream)
        if len(rows) != 1:
            return None
        if rows[0]["finish_reason"] == "stop" and rows[0]["text"].strip():
            text = rows[0]["text"].strip()
            blocks[key] = {"text": text}
            persist()
            return text
        if rows[0]["finish_reason"] != "length":
            return None
        blocks[key] = {"truncated": True}
        persist()
    if depth >= 3 or bottom - top < 64:
        # 叶块下次显式导入时可重新识别。
        if blocks.pop(key, None):
            persist()
        return None
    center = (top + bottom) // 2
    radius = (bottom - top) // 6
    candidates = sorted(range(center - radius, center + radius + 1), key=lambda y: abs(y - center))
    split = next((y for y in candidates
                  if image.crop((0, y, image.width, y + 1)).getextrema()[0] >= 245), None)
    overlap = 0
    if split is None:
        split = center
        overlap = min(32, radius)
    upper = _read_region(image, (top, split + overlap), depth + 1, page, ocr, blocks, persist, budget)
    lower = _read_region(image, (split - overlap, bottom), depth + 1, page, ocr, blocks, persist, budget)
    if upper is None or lower is None:
        return None
    if overlap:
        first, second = upper.splitlines(), lower.splitlines()
        for n in range(min(len(first), len(second)), 0, -1):
            if first[-n:] == second[:n] and any(line.strip() for line in second[:n]):
                return "\n".join(first + second[n:])
        return None
    return "\n".join(part for part in (upper, lower) if part)


def recover_pdf_page(source, number, page_count, partial_text, ocr, checkpoint):
    """优先从文字页取文本；扫描页只尝试一轮分区 OCR。"""
    import pypdfium2 as pdfium

    with _pdf_lock, pdfium.PdfDocument(source) as pdf:
        if len(pdf) != page_count:
            return None
        page = pdf[number]
        text_page = page.get_textpage()
        text = text_page.get_text_bounded().strip()
        # 带图片的页面可能只有页眉或隐藏的局部文字层。
        has_images = any(page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]))
        if (partial_text is not None and not has_images and text and "\ufffd" not in text
                and len("".join(text.split())) >= len("".join(partial_text.split()))):
            return text, "pdf_text"
        width, height = page.get_size()
        scale = min(2, 2400 / max(width, height))
        image = page.render(scale=scale).to_pil().convert("L")
    # 渲染结果变化时旧坐标失效。
    image_key = hashlib.sha256(image.tobytes()).hexdigest()
    path = checkpoint / f"page-{number + 1}-{image.width}x{image.height}-{image_key}.json"
    blocks = json.loads(path.read_text("utf8")) if path.exists() else {}
    def persist():
        atomic_text(path, json.dumps(blocks, ensure_ascii=False))
    combined = _read_region(image, (0, image.height), 0, number + 1, ocr, blocks, persist, [14])
    return (combined, "region_ocr") if combined else None


def _previous_pages(previous, target, source):
    """从旧版导入文件还原已成功的页；缺页继续走区域恢复。"""
    missing = set(previous["missing_pages"])
    count = previous["pages"]
    contents = [[] for _ in range(count)]
    pattern = re.compile(r"^\[文件 " + re.escape(source.name) + r" \| 页 (\d+)\] (.*)$")
    for line in target.read_text("utf8").splitlines()[1:]:
        match = pattern.fullmatch(line)
        if not match or not 1 <= int(match[1]) <= count:
            raise ValueError("旧转换文本缺少有效页码，无法续读")
        contents[int(match[1]) - 1].append(match[2])
    return [{"index": i, "finish_reason": "length" if i + 1 in missing else "stop",
             "text": None if i + 1 in missing else "\n".join(lines)}
            for i, lines in enumerate(contents)]


def import_document(source, root, index, *, ocr):
    from .semantic_index import index_path
    index = index_path(root, index)
    index.parent.mkdir(parents=True, exist_ok=True)
    # 同一索引共用来源清单。进程退出后 SQLite 自动释放写锁。
    with closing(sqlite3.connect(str(index) + ".import-lock", timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise ValueError("无法锁定导入索引，请检查是否已有导入任务") from exc
        return _import_document(source, root, index, ocr=ocr)


def _import_document(source, root, index, *, ocr):
    root = Path(root).resolve()
    source = Path(source).resolve(strict=True)
    if source.is_relative_to(root):
        raise ValueError('原文件须放在转换文本资料库之外')
    if source.suffix.lower() not in {'.pdf','.doc','.docx','.ppt','.pptx','.png','.jpg','.jpeg','.webp','.gif','.bmp','.tiff'}:
        raise ValueError('此导入入口仅接受 OCR 支持的文档；md/txt可直接放入文本资料库')
    if not 0 < source.stat().st_size <= 100*1024*1024:
        raise ValueError('OCR 原文件须为1字节至100MiB')
    before = digest(source)
    name = hashlib.sha256(str(source).encode()).hexdigest() + '.md'
    sources = read_sources(index)
    target = root/name
    previous = sources.get(name)
    # 文本与来源清单是两个文件。中断后仅在目标内容精确匹配待发布指纹时完成提交。
    publication = Path(str(index) + ".ocr") / name / "publication.json"
    if publication.exists():
        pending = json.loads(publication.read_text("utf8"))
        if target.exists() and digest(target) == pending["text_sha256"]:
            sources[name] = previous = pending
            atomic_text(manifest_path(index), json.dumps(sources, ensure_ascii=False, indent=2))
        publication.unlink()
    if previous and previous['source_sha256'] == before and not previous.get('missing_pages') and target.exists() and digest(target) == previous['text_sha256']:
        return {'path': str(target), 'cached': True, 'pages': previous['pages'], 'missing_pages': [], 'recovered_pages': previous.get('recovered_pages', {})}
    if target.exists() and (not previous or digest(target) != previous['text_sha256']):
        raise ValueError('转换文件已被修改，不自动覆盖，请先保留或移走该文件')
    is_pdf = source.suffix.lower() == ".pdf"
    pdf_bytes = source.read_bytes() if is_pdf else None
    if is_pdf and hashlib.sha256(pdf_bytes).hexdigest() != before:
        raise ValueError("读取期间原 PDF 变化，请重新导入")
    checkpoint = Path(str(index) + ".ocr") / name / before
    page_file = checkpoint / "pages.json"
    recovered = {}
    if is_pdf and page_file.exists():
        progress = json.loads(page_file.read_text("utf8"))
        pages, recovered = progress["pages"], progress["recovered"]
    else:
        if is_pdf and previous and previous["source_sha256"] == before and target.exists():
            pages = _previous_pages(previous, target, source)
            recovered = dict(previous.get("recovered_pages", {}))
        elif is_pdf:
            with BytesIO(pdf_bytes) as stream:
                stream.name = str(source)
                pages = ocr.extract(stream)
        else:
            with source.open('rb') as stream:
                pages = ocr.extract(stream)
        if is_pdf:
            checkpoint.mkdir(parents=True, exist_ok=True)
            atomic_text(page_file, json.dumps({"pages": pages, "recovered": recovered}, ensure_ascii=False))
    if digest(source) != before:
        raise ValueError('OCR期间原文件变化，未保存转换文本')
    pieces=[]
    missing = []
    for page in pages:
        number = page['index'] + 1
        body = page['text']
        if page['finish_reason'] == 'length':
            repair = None
            if source.suffix.lower() == '.pdf':
                try:
                    repair = recover_pdf_page(pdf_bytes, number - 1, len(pages), body, ocr, checkpoint)
                except Exception as exc:
                    # 回执记录缺页，诊断日志仅记录故障类型。
                    logging.getLogger(__name__).warning("第 %d 页补读失败 (%s)", number, type(exc).__name__)
            if not repair:
                missing.append(number)
                continue
            body, method = repair
            recovered[str(number)] = method
            page.update(text=body, finish_reason='stop')
            atomic_text(page_file, json.dumps({'pages': pages, 'recovered': recovered}, ensure_ascii=False))
        # 每行都带来源页，确保现有按行分块后仍可定位；长OCR行拆分不丢字符。
        for line in body.splitlines():
            if line.strip():
                for start in range(0,len(line),1200):
                    pieces.append(f"[文件 {source.name} | 页 {page['index']+1}] " + line[start:start+1200])
    if previous and previous['source_sha256'] == before and target.exists():
        if not set(missing).issubset(previous.get('missing_pages', [])):
            raise ValueError('再次导入新增缺页，已保留之前的转换资料')
    if not pieces:
        raise ValueError('OCR没有可索引文字')
    if missing:
        page_labels = "、".join(f"第{n}页" for n in missing)
        pieces.insert(0, f"{GAP_HEADER}原文共{len(pages)}页；缺失{len(missing)}页；缺失页码：{page_labels}")
    if digest(source) != before:
        raise ValueError('补读期间原文件变化，请重新导入')
    text='\n'.join(pieces)+'\n'
    root.mkdir(parents=True,exist_ok=True)
    receipt = {'path': str(target), 'cached': False, 'pages': len(pages),
               'missing_pages': missing, 'recovered_pages': recovered}
    if previous and previous['source_sha256'] == before and target.exists():
        if target.read_text('utf8') == text and previous.get('recovered_pages', {}) == recovered:
            return receipt
    # 先将索引标为不可用，再更新文本和来源，避免中断后误用旧索引。
    if index.exists():
        atomic_text(index, json.dumps({'version': 'rebuild_required'}))
    # atomic_text 使用平台换行；先在同目录生成候选文本，再记下实际磁盘指纹。
    import tempfile
    with tempfile.NamedTemporaryFile(dir=root, suffix=".importing", delete=False) as handle:
        candidate = Path(handle.name)
    atomic_text(candidate, text)
    sources[name] = {'source': str(source), 'source_sha256': before,
                     'text_sha256': digest(candidate), 'pages': len(pages),
                     'missing_pages': missing, 'recovered_pages': recovered}
    publication.parent.mkdir(parents=True, exist_ok=True)
    atomic_text(publication, json.dumps(sources[name], ensure_ascii=False))
    candidate.replace(target)
    atomic_text(manifest_path(index),json.dumps(sources,ensure_ascii=False,indent=2))
    publication.unlink()
    return receipt
