# Xinjue 运行架构

本机单用户工作台。

## 一次提问经过哪些模块

```mermaid
flowchart TD
    Web["浏览器 · React + TypeScript"] -->|"HTTP / SSE"| API["FastAPI 本机接口"]
    Terminal["连接模式 CLI"] -->|HTTP| API
    API -->|"按会话提交"| Queue["TaskScheduler · 服务进程内队列"]
    API -->|"查看历史、原文或报告"| View["只读会话查询"]
    Queue -->|"每个非空会话队列一个执行实例"| Service["AgentService"]
    CLI["独立 CLI"] --> Service
    Service -->|"聊天 · 本会话可见问答"| Chat["无工具流式对话"]
    Chat --> Model
    Service -->|"工作 · 资料库提问"| Agent["Agent 工具循环"]
    Service -->|"工作 · 选定文档"| Doc["云端文档问答"]
    Agent --> Tools["读取、检索、保存报告"]
    Tools --> Library["资料库 / 可选 BGE 检索"]
    Agent --> Model["聊天模型"]
    Doc --> Cloud["云端文件接口"]
    Service --> Store["会话记录、检查点和事件"]
    View --> Store
    View -->|"按轮次回执核对"| Files["原文和报告文件"]
```

网页向后端提交会话编号、问题和本轮模式，取得任务编号后订阅该任务的 SSE 进度。连接模式 CLI 调用同一提交接口，按任务编号轮询并取回该轮答案。独立 CLI 直接调用自己的应用服务。[网页路由](../src/xinjue/interfaces/web.py) · [连接模式 CLI](../src/xinjue/interfaces/connected_cli.py) · [独立 CLI](../src/xinjue/interfaces/cli.py)

## 按修改目的找代码

| 要修改的行为 | 主要位置 | 职责 |
| --- | --- | --- |
| 页面、草稿、引用按钮 | [页面入口](../web/src/main.tsx)、[对话组件](../web/src/Conversation.tsx)、[前端 API](../web/src/api.ts) | React 管理标签页状态；请求类型、HTTP 错误处理、引用参数和报告链接在 API 模块 |
| 后端入口与进度 | [FastAPI](../src/xinjue/interfaces/web.py) | 参数校验、本机请求约束、HTTP 状态、SSE 和静态文件 |
| 受理任务与并发 | [任务调度](../src/xinjue/application/scheduler.py) | 按会话排队、分配线程名额、更新任务状态、释放会话写锁 |
| 会话管理与执行 | [应用服务](../src/xinjue/application/service.py) | 创建、恢复、重命名和回收会话；绑定资料目录；执行聊天、资料库 Agent 或单文档问答 |
| 聊天上下文与停止 | [聊天执行](../src/xinjue/application/chat.py)、[模型适配](../src/xinjue/models/openai_chat.py) | 限定当前会话可见文本，按预算保留近期问答，接收文本流并响应停止请求 |
| 查看历史和附件 | [会话查询](../src/xinjue/application/session_queries.py) | 组合已保存的对话与任务状态，按回执定位原文和报告 |
| 澄清、工具循环与阅读范围 | [Agent](../src/xinjue/core/agent.py)、[调查记录](../src/xinjue/core/investigation.py)、[工具注册](../src/xinjue/tools/registry.py) | 核心决定何时调用模型和工具，记录实际回读；工具按当前会话绑定目录 |
| 资料、模型与报告复核 | [资料层](../src/xinjue/knowledge/)、[模型适配](../src/xinjue/models/)、[报告复核](../src/xinjue/application/report_review.py) | 管理文本快照与版本、检索、模型调用和报告保存前的复核 |
| 对话、恢复与轨迹 | [对话存储](../src/xinjue/storage/conversation.py)、[会话存储](../src/xinjue/storage/session_memory.py)、[运行事件](../src/xinjue/storage/trace.py) | 按轮次保存用户可见记录，维护模型检查点、文件锁及运行日志 |
| 离线测试与批次评估 | [测试](../tests/)、[评估装配](../src/xinjue/evaluation/)、[固定任务](../eval/fixtures/) | 临时会话和模拟模型用于回归；批次评估有独立的会话、日志、报告目录 |

核心通过事件协议提交检查点，应用服务注入具体的 `Trace`。核心和存储共用消息校验；存储层独立于模型循环。层间导入和旧模块别名由[架构测试](../tests/test_architecture.py)检查。

