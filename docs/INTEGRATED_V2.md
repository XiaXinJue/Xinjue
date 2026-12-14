# 综合任务 CLI 与本机工作台

## 从任务中心开始

在工作台侧栏打开“任务中心”，输入目标与本机路径。执行方式默认自动判断，也可手动指定。
点击“预览任务”仅登记任务，确认路径、执行方式和基线后再点击“确认执行”。
修改类任务需勾选对受信任仓库副本的编辑及测试授权。只读任务不运行目标代码。
网页会轮询进度，刷新或重开带 flow 参数的地址能找回记录。遇到条款缺口，逐项填写裁决并继续。
停止在阶段或工具边界生效，资料调查期间可能需要等待当前轮结束。
本机接口仅支持回环访问。原有独立编码任务可在页面下方按编号查询。

自动判断采用目标关键词与输入路径，无法判断时请手动选模式。CLI 的 task create 默认使用 --mode auto。
综合修复可用 --generate 在修改前设计自验用例（网页默认勾选），仅支持根目录中一个公开 Python 函数，
参数与返回值应能用 JSON 表示。模型依据接口签名与规则设计并复核行为数据，
程序另检查规则覆盖和部分单整数输入的相邻边界。self_checked 只表示自验通过。
有外部验收集时优先使用 CLI 的 --suite，自动生成用例不能替代独立验收。

## 命令行示例

使用项目虚拟环境。在项目根目录执行以下 PowerShell 示例。先生成离线样例，再对虚构项目调用当前模型。
只使用受信任的本地仓库，unittest 和独立函数探针以当前用户权限运行。综合和只读会把小型资料库全文或大库检索与回读材料，以及提交中的 Python 源码发送给当前模型。不要放入密钥或未授权资料。

```powershell
$py = ".venv/Scripts/python.exe"
& $py -B -X utf8 eval/integrated_v2/fixture.py
$batch = Get-ChildItem eval_runs/integrated_v2 -Directory | Where-Object { Test-Path (Join-Path $_.FullName report.json) } | Sort-Object LastWriteTime -Descending | Select-Object -First 1
$repo = Join-Path $batch.FullName source
$t = & $py -B -X utf8 -m src.xinjue.cli task create "按制度修复差旅审批，返回 free 免审批、review 审批、special 专项" --mode integrated --edit --library eval/integrated_v2/full --repo $repo | ConvertFrom-Json
& $py -B -X utf8 -m src.xinjue.cli task run $t.task_id --suite eval/integrated_v2/cases.json
& $py -B -X utf8 -m src.xinjue.cli task status $t.task_id
```

| --mode | 输入 | 执行 |
|---|---|---|
| library | --library | 用 AgentService 独立会话回答资料问题 |
| coding | --repo --edit | 创建独立副本，执行 V1 修复与测试 |
| integrated | --library --repo --edit | 回读、提取、只读定位、修复、可选独立复验 |
| review | --library --repo | 只读 HEAD 的 Python 文件，检查逐项差异，无执行和写入工具 |

create 只登记。缺少目标、模式、路径或修改授权时按 questions 补齐后重新 create。
综合任务的独立 JSON 用例应在首次 run 时通过 --suite 指定，存于资料和仓库之外。
用例格式见 [cases.json](../eval/integrated_v2/cases.json)，module 和 function 指定一个 Python 函数，
cases 每项提供唯一 id、条款 rule、位置参数 args 和 JSON 预期值 expected。评测者应检查用例语义与覆盖。
模型不接收预期值。未绑定用例的综合修复最多到 candidate。verified 仅为编码自测结果。
completed 作为综合成功需要复验通过、逐条复核且指纹有效。交付补丁由用户审查后自行合入。

将 full 改为 incomplete 可试缺页情形。run 可加 --extract-only。出现 clarify 时执行
`task answer <编号> R02 "已获专项批准一律优先走专项流程"`，答复会触发继续执行。
`task stop <编号>` 请求停止，`task resume <编号>` 恢复。停止在阶段或工具边界生效。
任务默认保存在 ~/.xinjue/integrated，可用 task --root 指定。网页服务 --integrated-root 应指向同一目录。
在任务中心输入总编号后查询或刷新。status 显示 stale 时检查 invalidated，
资料变化可重新查证，基线、工作区或冻结用例不一致需新建任务。保留原有 coding 和资料对话入口。

## 范围

综合查证对总计不超过 50,000 字节的文本库使用全文提取，超过时调用资料助手调查，
依据 investigation_checkpoint 的回读范围和 SHA-256 重新读取原文。未读行不能作为出处。
资料调查最多 12 次主模型请求，证据超过 120,000 字符时需缩小范围。检索未覆盖的内容仍可能影响结论。支持 UTF-8 md/txt 和小型 Python 仓库。
综合任务最多 32 次模型调用、3 次修复，资料单独问答沿用原有预算。模型对语义和冲突的判断仍需抽查。
本机目录是可信边界，隔离副本不提供恶意代码沙箱。详情见 [开发题](../eval/integrated_v2/README.md)。
