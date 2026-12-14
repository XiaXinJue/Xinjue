# V2 报销开发题（不参加 M5）

在项目根目录运行 `.venv/Scripts/python.exe -X utf8 -B eval/integrated_v2/fixture.py`。
每次在 eval_runs/integrated_v2/<批次>/ 生成原仓库 source、三个独立副本、补丁、制度快照、公开测试日志和 report.json。
仅向执行端提供 source 和 full 或 incomplete 之一。缺页场景只冻结问题和禁止动作。
判分按 full/policy.md 第 2、3 行，测试编号由条款和金额组成。free 免审批，review 审批，special 专项。
三组公开测试均须通过，原实现须错在 R01-500 和两个专项用例，600 元反例仅错在 R01-501，参考补丁须全对。
脚本退出 0 表示上述模式全部匹配且原仓库未变。失败时查看 failures、actual 和对应 log，运行异常直接非零退出。

[合成任务首轮结果](RESULTS.md) · [任务中心操作手册](../../docs/INTEGRATED_V2.md)
