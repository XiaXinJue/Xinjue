"""构建复核证据：引用定位与实际提供的原文覆盖范围分开表示。"""
import json
from .documents import snapshot


def size(value):
    return len(json.dumps(value, ensure_ascii=False).encode('utf-8'))


def build_review_evidence(root, sources, max_bytes=12000):
    grouped = {}
    for source in sources:
        grouped.setdefault(source['path'], []).append(source)
    evidence, full_views, context_views = [], [], []
    for path, citations in grouped.items():
        lines, fingerprint = snapshot(root, path)
        if any(s['sha256'] != fingerprint for s in citations):
            raise ValueError('来源文件已变化，请重新读取')
        indices = sorted({i for s in citations for i in range(s['start_line']-1, s['end_line'])})
        item = dict(citations[0], file_total_lines=len(lines),
                    citation_ranges=[{'start_line':s['start_line'],'end_line':s['end_line']} for s in citations],
                    coverage='cited_ranges',
                    excerpt='\n'.join(f'{i+1}: {lines[i]}' for i in indices))
        if indices == list(range(len(lines))):
            item['coverage'] = 'full_file'
        evidence.append(item)
        full_views.append('\n'.join(f'{i+1}: {line}' for i,line in enumerate(lines)))
        nearby = sorted({i for s in citations for i in range(max(0, s['start_line']-4), min(len(lines), s['end_line']+3))})
        ranges = []
        for i in nearby:
            if ranges and ranges[-1]['end_line'] == i:
                ranges[-1]['end_line'] = i + 1
            else:
                ranges.append({'start_line': i+1, 'end_line': i+1})
        context_views.append(dict(item, coverage='full_file' if len(nearby) == len(lines) else 'context_ranges',
                                  provided_ranges=ranges, excerpt='\n'.join(f'{i+1}: {lines[i]}' for i in nearby)))
    for index, full in enumerate(full_views):
        proposed = dict(evidence[index], coverage='full_file', excerpt=full)
        if len(full.encode('utf-8')) <= 6000 and size(evidence[:index] + [proposed] + evidence[index+1:]) <= max_bytes:
            evidence[index] = proposed
        elif size(evidence[:index] + [context_views[index]] + evidence[index+1:]) <= max_bytes:
            evidence[index] = context_views[index]
    return evidence
