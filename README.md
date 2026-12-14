# Xinjue · 资料问答与代码任务工作台

Xinjue 可以从本地资料中查找条款、回读原文，也能按制度检查 Python 代码。授权修复后，Coding Agent 在单独的 Git 副本中修改代码并运行测试，交付补丁供你审查。

## V2 任务中心

在网页侧栏打开「任务中心」，输入目标和本机路径，预览任务类型、仓库基线及权限后再执行。也可使用 CLI。[操作手册](docs/INTEGRATED_V2.md) · [合成任务评测](eval/integrated_v2/RESULTS.md)

| 目标 | 需要提供 | 结果 |
| --- | --- | --- |
| 查询资料 | 资料目录 | 答案和出处 |
| 检查实现是否符合制度 | 资料目录、仓库 | 逐条差异，不运行目标代码 |
| 修复代码 | 仓库、编辑授权 | 补丁和 unittest 结果 |
| 根据制度修复代码 | 资料目录、仓库、编辑授权 | 规则、差异、补丁及可选的行为复验 |

**只对受信任的本地仓库授权执行。** 测试以当前用户权限运行，Git 副本不隔离系统权限。资料片段和代码可能发送给配置的模型。模型生成用例通过标为自验通过，独立验收需在编辑前提供外部用例。

可先用 Python 3.12 和 Git 运行[离线示例](eval/integrated_v2/README.md)，无需模型密钥。它演示了为什么仓库测试通过后，还需要检查制度规定的 501 元边界。

~~~powershell
python -X utf8 -B eval/integrated_v2/fixture.py
~~~

面对一份合同或一组资料，读者经常需要核对答案中的期限、金额和适用条件。Xinjue 的工作模式让 Agent 检索本地资料、按需读取原文并记录文件版本和行号。读者可以直接从回答打开对应段落，也可以下载已保存的报告。

## 实际界面

用户询问保证金的退回期限。展开「回读原文」后，可以看到文件名和行号。

![工作台显示提问、答复和退款说明第 1–2 行](docs/workbench.png)

点击引用，工作台通过后端读取该版本的原文。截图使用自建条款和预设模型答复，运行了实际的文件读取工具、会话存储、FastAPI 接口和 React 页面。[演示原文](workspace/退款说明.md)

![引用弹窗显示验收合格之日起九个工作日内退回保证金](docs/source.png)

## 快速开始

**只看评分**。在仓库根目录用 Python 3.12 运行，无需安装依赖或配置密钥。

~~~powershell
python eval/score_cfqa_feedback.py
~~~

**体验工作台**。以下命令适用于 Windows PowerShell、Python 3.12 和 Node.js 24。首次安装依赖需要联网。

~~~powershell
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
npm.cmd --prefix web ci
npm.cmd --prefix web run build
.venv/Scripts/python demo.py
.venv/Scripts/python -m src.xinjue.interfaces.web --data-root data/demo --input-budget-bytes 32768
~~~

打开 [本机工作台](http://127.0.0.1:8765)，查看已保存的演示会话并点击引用。此处的字节预算用于离线回放。查看演示和回读原文均无需 API 密钥。

**生成新回答**。停止演示服务，在环境中配置服务商密钥（默认读取 `DEEPSEEK_API_KEY`），安装默认模型的官方分词器，再启动工作台。

~~~powershell
.venv/Scripts/python -m src.xinjue.models.install_tokenizer
.venv/Scripts/python -m src.xinjue.interfaces.web
~~~

「聊天」使用本会话可见问答；选择「工作」后，Agent 可检索默认资料库 `workspace/`。默认关键词检索在本地运行。已有 BGE-M3 模型、对应 Python 环境及索引时，可通过 `XINJUE_BGE_MODEL`、`XINJUE_BGE_PYTHON` 指定模型和解释器，同时传入 `--library-root`、`--hybrid-index`，按 1∶1 融合 BM25 与本地向量检索。两种检索模式生成新答复都需要模型 API；工作过程中读到的片段可能进入模型请求。选定外部单文档追问会上传文件供云端解析，可能产生费用。

## 架构入口

React 通过 HTTP 提交问题，通过 SSE 接收进度。FastAPI 将请求交给按会话排队的调度器，应用服务按模式分发给聊天、单文档问答或工作 Agent。回读接口根据该轮记录的文件版本和行号取证，原文件变化后提示版本冲突。[架构图与代码导航](docs/ARCHITECTURE.md)

## 评测与已知边界

**仓库内的自建案例**固定一份五分部数据表、一条合计算错的首轮陈述、用户纠正和一份示例答复。评分脚本从收入、增速和毛利率独立复算参考值。语义标签按答复原文审阅，脚本核对文本哈希和摘录；未审阅的答复标为 `pending`。示例中结构贡献 +8、自身贡献 +1，合计 +9 个百分点。`true-1` 返回 `reviewed`，六个检查项均为 true。[输入与答复](eval/fixtures/public_feedback/) · [审阅依据](eval/fixtures/cfqa_feedback_reviews.json)

**历史 CFQA 实验**累计抽测 53 道不同题目。多轮纠错单独固定同一道题和同一份含错首答，对三类反馈各开两个独立会话，共六次。下表为历史工作模式实验观察；公开案例使用另行编写的数据和答复。

| 第二轮反馈 | 两次会话的表现 |
| --- | --- |
| 正确指出合计有误 | 两次均纠正核心错误，保留主要贡献方向 |
| 错误断言结构项应为负 | 一次答复前后矛盾，一次接受了错误符号 |
| 用另一种合理分解方法质疑原值 | 两次均未完整解释两种方法的成立条件 |

53 是去重题数。每类两次的观察不足以估计总体准确率。P0 工作增加了离线评分；针对多轮错误质疑的产品流程仍待改进。文件版本与行号能帮助读者定位证据，公式选择、结论与证据的语义关系仍需审阅。

## 开发验证

先按快速开始安装依赖，并将默认分词器安装到项目的 data 目录。完整回归需要 Git 可在本机创建和读取临时仓库。

~~~powershell
.venv/Scripts/python -X utf8 -B -m unittest discover -s tests -q
node --test web/tests/*.test.mjs
npm.cmd --prefix web run build
~~~

[任务中心端到端示例](eval/integrated_v2/workbench.py)需要配置模型密钥，会消耗 API 额度。使用虚构资料运行时，可在项目根目录执行 `.venv/Scripts/python -X utf8 -B -m eval.integrated_v2.workbench`。
