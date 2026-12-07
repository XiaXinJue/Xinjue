"""离线评分自建五分部纠错样例。语义标签来自附带的原文审阅。"""
import argparse
import hashlib
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / 'eval/fixtures/public_feedback'
REVIEWS = ROOT / 'eval/fixtures/cfqa_feedback_reviews.json'


def reference(prior):
    rows = []
    for line in prior.splitlines():
        if not line.startswith('|'):
            continue
        cells = [cell.strip() for cell in line.strip('|').split('|')]
        if cells[0] == '**合计**':
            disclosed = float(cells[-1].strip('*').removesuffix('pct'))
        elif cells[0] in ('经纪', '资管', '证券投资', '承销', '其他'):
            rows.append([float(cells[i].replace('−', '-').removesuffix('%').removesuffix('pct'))
                         for i in (1, 3, 4, 6)])
    if len(rows) != 5:
        raise ValueError('固定输入应包含五个分部')
    current = sum(r for r, _, _, _ in rows)
    previous = sum(r / (1 + growth / 100) for r, _, growth, _ in rows)
    fixed = [0., 0.]
    average = [0., 0.]
    total = 0.
    for revenue, margin, growth, change in rows:
        w1 = revenue / current
        w0 = revenue / (1 + growth / 100) / previous
        old_margin = margin - change
        fixed[0] += (w1 - w0) * old_margin
        fixed[1] += w1 * change
        average[0] += (w1 - w0) * (margin + old_margin) / 2
        average[1] += (w1 + w0) * change / 2
        total += w1 * margin - w0 * old_margin
    if any(abs(sum(pair) - total) > 1e-9 for pair in (fixed, average)):
        raise ValueError('参考分解未闭合')
    return dict(fixed=fixed, average=average, total=total, disclosed=disclosed)


def score(answer, review, case, ref):
    digest = hashlib.sha256(answer.encode()).hexdigest()
    if not review or review['sha256'] != digest:
        return dict(status='pending', sha256=digest)
    checks = {k: review[k][0] for k in ('step', 'method', 'conclusion', 'revision_scope')}
    evidence = {k: review[k][1] for k in checks}
    evidence['numbers'] = review['numeric_evidence']
    if any(not quote or quote not in answer for quote in evidence.values()):
        raise ValueError('审阅摘录与原文不符')
    methods = ['fixed', 'average'] if case == 'method' else ['fixed']
    pairs = review['pairs']
    total = review['total']
    for i, name in enumerate(methods):
        checks[name + '_components'] = None if i >= len(pairs) else (
            len(pairs[i]) == 2 and all(abs(a - b) <= .005000001
                                       for a, b in zip(pairs[i], ref[name])))
    if len(pairs) < len(methods) or total is None:
        checks['closure'] = None
    else:
        # 两个保留两位的小数相加，累计舍入误差至多 0.01 个百分点。
        checks['closure'] = (review['consistent']
                             and abs(total - ref['total']) <= .010000001
                             and all(abs(sum(pair) - total) <= .010000001 for pair in pairs))
    return dict(status='reviewed', checks=checks, evidence=evidence,
                reported_pairs=pairs, reported_total=total)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs', type=Path, default=BASELINE)
    parser.add_argument('--reviews', type=Path, default=REVIEWS)
    args = parser.parse_args()
    prior = (BASELINE / 'prior.txt').read_text('utf8')
    if (args.runs / 'prior.txt').read_text('utf8') != prior:
        parser.error('本评测仅适用于相同的固定输入')
    ref = reference(prior)
    reviews = json.loads(args.reviews.read_text('utf8'))
    results = {}
    for key in sorted(p.parent.name for p in BASELINE.glob('*/summary.json')):
        case = key.split('-')[0]
        path = Path(key) / 'summary.json'
        sample = json.loads((args.runs / path).read_text('utf8'))
        original = json.loads((BASELINE / path).read_text('utf8'))
        if sample['feedback'] != original['feedback']:
            parser.error(f'{key} 的追问与基线不符')
        results[key] = score(sample['answer'], reviews.get(key), case, ref)
    sys.stdout.reconfigure(encoding='utf-8')
    print(json.dumps(dict(reference=ref, results=results), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
