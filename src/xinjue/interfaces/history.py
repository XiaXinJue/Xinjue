def show_history(rows):
    for row in rows:
        speaker = '你' if row['role'] == 'user' else 'Xinjue'
        print(f"{speaker}：{row['text']}")
        if row.get('document'):
            print(f"  文档：{row['document']['path']}")
        for ref in row.get('reads', []):
            print(f"  原文：{ref['path']} 第 {ref['start_line']}–{ref['end_line']} 行")
        for name in row.get('reports', []):
            print(f"  报告：{name}")
        if row.get('evidence_unavailable'):
            print('  此旧回答的回读或报告回执可能不完整。')
