# MAS Studio 系统架构与运行原理

> **本文描述仓库当前代码能够核实的实现**，用于解释平台由哪些部分组成、一次任务如何运行、数据保存在哪里。它是 [系统架构设计规范](architecture.md) 的实现视角补充；设计目标、未完成事项和可靠性边界另见[当前状态](current-status.md)、[可靠性说明](reliability-status.md)与[能力矩阵](requirements.md)。

## 1. 一页概览

MAS Studio 是一个本地优先的多智能体成果生产平台。前端负责项目配置、拓扑确认、运行控制与证据浏览；后端 API 处理请求并持久化任务；后台 Worker 领取队列任务，Runner 执行确认后的工作流。项目元数据和运行事件放在 SQLite，工作区、运行文件和快照放在本地文件系统。

```mermaid
flowchart LR
    Browser[浏览器\nVue 3 + TypeScript] <-->|同源 HTTP / SSE\n/api + CSRF| API[FastAPI API\n本机端口 8877]
    API -->|提交/查询| DB[(SQLite\n对象、事件、队列、版本)]
    API -->|应用生命周期启动| Worker[后台 Worker\n独立本机进程]
    Worker <-->|领取租约、写事件、恢复任务| DB
    Worker --> Runner[Runner\n有界工作流调度]
    Runner --> Providers[模型协议适配器\n外部模型服务]
    Runner --> Tools[受限资料工具\n读取、草稿、检查、委派]
    Runner --> Executor[本地子进程或 Docker\n按项目模式]
    API --> Files[(本地文件系统\n项目 / workspace / runs / artifacts / snapshots)]
    Runner <--> Files
```

**部署形态要点：** 前端和后端是分开的代码目录、构建过程与模块边界；当前本机生产启动方式则由一个 FastAPI/Uvicorn 服务提供构建后的前端静态文件和 `/api`，API 生命周期再启动一个同仓库的 Worker 进程。API 与 Worker 不是独立服务器上的微服务，目前共同依赖本机数据目录、SQLite 与文件路径。

## 2. 技术栈与进程

| 部分 | 当前实现 | 主要入口/代码 |
|---|---|---|
| 前端 | Vue 3、TypeScript、Vite；Vue Flow 拓扑画布，CodeMirror 编辑器，并配合 DOMPurify、KaTeX、Marked、Mermaid 等 | [`frontend/src/main.ts`](../frontend/src/main.ts)、[`frontend/src/App.vue`](../frontend/src/App.vue)、[`frontend/package.json`](../frontend/package.json) |
| HTTP API | Python、FastAPI、Pydantic；路由覆盖项目、图、运行、文件、资料、模型配置和控制操作 | [`backend/mas/api.py`](../backend/mas/api.py) |
| 后台执行 | 独立 Python Worker 进程；轮询并领取带租约的持久化任务，执行 Assistant 或 Runner | [`backend/mas/worker.py`](../backend/mas/worker.py) |
| 持久化 | SQLite；结构化对象、JSON 状态、事件、任务队列和 schema 版本 | [`backend/mas/store.py`](../backend/mas/store.py)、[`backend/mas/schema.py`](../backend/mas/schema.py) |
| 文件与快照 | 本地文件系统；项目工作区、运行隔离工作区、阶段产物、日志、候选快照和交付版本；快照内容可由 Git loose-object 风格对象库复用 | [`backend/mas/files.py`](../backend/mas/files.py)、[`backend/mas/git_objects.py`](../backend/mas/git_objects.py) |
| 模型服务 | 后端 Provider 适配器封装多种协议，凭据留在服务端；模型服务是外部依赖 | [`backend/mas/providers.py`](../backend/mas/providers.py)、[`backend/mas/security.py`](../backend/mas/security.py) |
| 代码执行 | 可选择 trusted-local 或 Docker 路径；trusted-local 明确是可信主机执行，不是沙箱 | [`backend/mas/executors.py`](../backend/mas/executors.py)、[`README.md`](../README.md) |

前端以同源方式调用 `/api`，携带浏览器会话凭据及 CSRF token；Vite 开发服务器仅在开发时把 `/api` 代理到本机 API。参见 [`frontend/src/api.ts`](../frontend/src/api.ts) 与 [`frontend/vite.config.ts`](../frontend/vite.config.ts)。

本机运维脚本 [`scripts/manage.py`](../scripts/manage.py) 负责识别、启动或停止**本仓库安装**的 API/Worker；默认本机工作台为 `http://127.0.0.1:8877`。API 挂载已构建的 `frontend/dist`，生产使用不需要单独开放 Vite 端口。配置可通过 `MAS_DATA_DIR` 指定数据目录、`MAS_PORT` 指定端口，见 [`backend/mas/config.py`](../backend/mas/config.py)。

## 3. 一次任务如何从界面走到交付

```mermaid
sequenceDiagram
    actor U as 用户
    participant UI as Vue 工作台
    participant API as FastAPI
    participant DB as SQLite Store
    participant W as Worker
    participant R as Runner
    participant P as Provider / 执行器
    U->>UI: 填写需求、资料和预算
    UI->>API: 创建/更新项目，读取图与配置
    API->>DB: 保存项目对象、图版本和事件
    U->>UI: 确认拓扑并启动运行
    UI->>API: 确认签名 / POST runs
    API->>DB: 校验设置、签名与交付配置，入队
    W->>DB: 领取任务租约并周期性心跳
    W->>R: 执行已确认的运行
    loop 依赖就绪的节点与受限返工轮次
        R->>DB: 写入节点状态和事件
        R->>P: 调用模型、工具或已配置执行器
        P-->>R: 返回建议、草稿、检查/执行结果
        R->>DB: 保存证据、调用记录与阶段结果
    end
    R->>R: 冻结候选并执行适用的审阅、测试、实跑门禁
    R->>DB: 保存验收状态、交付版本和产物索引
    UI->>API: 通过轮询或 SSE 读取运行状态/证据
    UI-->>U: 展示状态、报告、文件与运行记录
```

### 3.1 项目与确认版本

项目设置包括需求、资料、执行器、预算、交付配置及协作模式。拓扑包含节点类型、负责人、依赖和相关契约；校验通过后，用户确认的图与关键项目设置会形成签名。需求、资料、工作区或配置发生相关变化时，旧签名不再代表当前执行版本，启动会要求重新确认。实现入口可从 [`backend/mas/api.py`](../backend/mas/api.py)、[`backend/mas/graph.py`](../backend/mas/graph.py) 和 [`backend/mas/run_config.py`](../backend/mas/run_config.py) 查看。

### 3.2 持久队列与 Runner

API 将运行写入持久化 Store；Worker 负责领取任务、心跳和过期租约恢复。`Runner` 按确认图中的依赖调度节点，将运行使用的项目配置和候选工作区绑定到该次运行，保存节点状态、工具步骤、模型调用与事件。UI 负责提交控制请求和展示进度，不在浏览器中执行后台工作流。入口分别是 [`backend/mas/worker.py`](../backend/mas/worker.py) 与 [`backend/mas/engine.py`](../backend/mas/engine.py)。

### 3.3 节点、上下文与工具

Runner 为节点准备已授权资料索引和执行上下文；`Resources` 管理受限读取、搜索、草稿编辑、检查、澄清等工具；`NodeSession` 保存可续接的对话与事件；`NodeDraft` 将未发布修改作为持久检查点。工具并非通用任意文件/主机访问接口，各动作仍受项目权限、路径规则、预算与节点契约约束。参考 [`backend/mas/resources.py`](../backend/mas/resources.py)、[`backend/mas/node_session.py`](../backend/mas/node_session.py) 和 [`backend/mas/node_draft.py`](../backend/mas/node_draft.py)。

### 3.4 模型、审阅与实跑

Provider 层把模型配置转换为各自的请求协议并记录调用信息；工具结果和模型输出回到 Runner 后，平台按节点类型执行相应校验。视任务配置，运行可能包含实现、独立评审、测试、文档产物审阅或交付实跑；不应把“某个节点完成”或“单元测试通过”自动等同于正式任务已交付。需要正式成果运行时，入口、输出路径和校验条件须在运行配置与冻结候选之间绑定。相关代码见 [`backend/mas/providers.py`](../backend/mas/providers.py)、[`backend/mas/delivery.py`](../backend/mas/delivery.py) 和 [`backend/mas/acceptance.py`](../backend/mas/acceptance.py)。

**按需委派由主节点自行决定**：是否调用专家取决于具体证据与不确定性，不以调用次数为目标；单次调用等待返回，批次并行执行并 `gather` 汇合后再回到主节点。失败、结果未知、取消等状态有明确记录，不自动重放。对软件任务，按需主节点使用统一的代码与配套文档交付契约；旧版 `code`/`document` 记录保存设置迁移并重新确认前不能作为新契约启动。详见[按需调用交接记录](handoff-2026-12-09-on-demand-orchestration.md)。

**失败恢复、输出兼容与可观察性**：专家输出未通过解析时，平台在同一专家节点与会话内纠正一次；仍失败时主节点可按失败类型恢复同一节点（供应商/额度/资源、结果未知、格式错误分别有上限），恢复会复用已读证据并受运行预算约束。供应商输出支持 `<think>` 包裹和只读 XML 工具调用的窄范围归一化，写操作与不完整块仍拒绝且原始输出保留。运行详情提供按节点的实时活动流（模型调用、工具参数/结果、文件写入、检查与委派），并对工具观察做有界摘要。交付会更新工作区哈希，因此拓扑页把“当前工作区已确认”和“执行版本已确认并运行”分开显示；再次运行仍要求确认签名有效。

**待改进：** 预编排与按需调用是协作方式，不应和“只产代码/只产文档”混为选择项。按需主节点现已统一契约；两种协作方式下的通用产物清单、跨类型追踪和适用的代码/文档联合验收，仍须按交付目标继续完善。

## 4. 后端代码如何分工

当前后端更接近**模块化单体（modular monolith）**，而非严格的 Controller / Service / Repository 三层：

- **HTTP/API 边界**：`api.py` 定义 FastAPI 路由、会话与 CSRF 检查、输入校验、响应以及部分用例编排。部分路由仍直接协调 Store 和领域模块。
- **应用调度**：`worker.py` 是队列消费者；`engine.py` 中的 `Runner` 承担运行状态机、节点调度、恢复、候选与阶段执行。
- **领域模块**：诸如 `delivery.py`、`coordination.py`、`artifact_reviews.py`、`clarifications.py`、`knowledge.py`、`workspaces.py` 分别封装相关规则，但没有一套覆盖全项目的统一 service 接口层。
- **持久化入口**：`store.py` 封装 SQLite 连接、对象读写、乐观版本、事件及队列操作；领域代码仍直接使用 Store。它不是可无配置替换 SQLite/PostgreSQL 的完整 Repository 抽象。
- **适配器/基础设施**：`providers.py`、`executors.py`、`files.py`、`git_objects.py` 对接模型协议、代码执行及文件/快照存储。

所以前端与 API 的代码边界已经分开，但 API 与 Worker 之间共享同一个 Python 包、配置、SQLite schema 和本地文件系统；“进程分离”不等于“可水平扩容的微服务”。

## 5. 数据放在哪里

| 数据 | 当前保存位置 | 说明 |
|---|---|---|
| 项目、图、运行和节点元数据 | SQLite `objects` 表 | JSON 数据与版本字段；Store 提供事务及乐观更新 |
| 事件流 | SQLite `events` 表 | 运行/节点状态变化、会话消息及调用相关事件，按序读取 |
| 队列和租约 | SQLite `jobs` 表 | Worker 领取、所有者、心跳及租约恢复状态 |
| schema 版本 | SQLite `meta` 表 | 由 [`backend/mas/schema.py`](../backend/mas/schema.py) 迁移 |
| 当前项目工作区 | `data/projects/<project-id>/workspace`（或项目显式配置的本地根目录） | 用户导入文件及已交付当前工作区；具体根路径以项目记录为准 |
| 运行工作区与阶段文件 | `.../runs/<run-id>/` | 隔离候选、阶段报告、执行日志及文件产物；运行之间通过快照/路径关联 |
| 冻结候选与历史版本 | 项目数据目录中的 snapshots/versions 和本地内容对象库 | 内容哈希与清单用于版本追踪与去重，不是远端 GitHub 仓库 |

平台的主业务数据库是 **SQLite**，不是 MySQL/PostgreSQL。代码中可选的 MySQL 配置是特定任务的外部数据库执行能力，不是平台元数据存储。项目文件也不是整体塞进 SQLite；数据库记录索引、状态和证据引用，实际文件字节保存在文件系统中。

这意味着当前 API 与 Worker 必须能访问同一套数据目录和文件内容。仅将 SQLite 文件放到网络共享盘，不是安全的多服务器数据库方案；SQLite WAL/本机连接池并不提供跨主机数据库服务器能力。

## 6. 安全与执行边界

- Provider 凭据由服务端保存并加密保护；API 响应面向前端时只给是否配置及掩码信息。模型请求可能向用户选择的外部模型服务发送需求、资料片段或代码，具体取决于用户配置和运行读取内容。
- 浏览器修改请求使用同源会话和 CSRF 防护；API 还实施项目权限、路径、预算和输入约束。参见 [`backend/mas/api.py`](../backend/mas/api.py) 与 [`backend/mas/security.py`](../backend/mas/security.py)。
- `trusted_local` 会在平台宿主环境运行命令，是**可信执行而不是沙箱**。Docker 模式采用容器执行适配，但 Docker 镜像可用性、系统依赖和实际隔离效果取决于部署环境；不能据代码分支就推断所有环境已联调通过。详情见 [`backend/mas/executors.py`](../backend/mas/executors.py) 和[能力矩阵](requirements.md)。
- 输入证据、候选版本、草稿与交付输出通过路径/版本/哈希等记录关联；哈希证明内容身份/一致性，不证明任务语义正确。独立评审、测试、实跑配置和人工确认分别解决不同问题，不能互相替代。

## 7. 代码地图

| 想了解什么 | 从这里看 |
|---|---|
| 前端启动、主工作台、接口调用 | [`frontend/src/main.ts`](../frontend/src/main.ts)、[`frontend/src/App.vue`](../frontend/src/App.vue)、[`frontend/src/api.ts`](../frontend/src/api.ts) |
| 拓扑、文件和运行结果界面 | [`frontend/src/components/GraphCanvas.vue`](../frontend/src/components/GraphCanvas.vue)、[`frontend/src/components/FileWorkspace.vue`](../frontend/src/components/FileWorkspace.vue)、[`frontend/src/components/AssistantPanel.vue`](../frontend/src/components/AssistantPanel.vue) |
| API、项目创建、审批和启动入口 | [`backend/mas/api.py`](../backend/mas/api.py) |
| 拓扑模板及结构/签名校验 | [`backend/mas/graph.py`](../backend/mas/graph.py) |
| 领航助手与项目对话动作 | [`backend/mas/assistant.py`](../backend/mas/assistant.py) |
| 队列 Worker 与运行引擎 | [`backend/mas/worker.py`](../backend/mas/worker.py)、[`backend/mas/engine.py`](../backend/mas/engine.py) |
| 节点工具、会话和草稿 | [`backend/mas/resources.py`](../backend/mas/resources.py)、[`backend/mas/node_session.py`](../backend/mas/node_session.py)、[`backend/mas/node_draft.py`](../backend/mas/node_draft.py) |
| SQLite、schema、配置与文件快照 | [`backend/mas/store.py`](../backend/mas/store.py)、[`backend/mas/schema.py`](../backend/mas/schema.py)、[`backend/mas/config.py`](../backend/mas/config.py)、[`backend/mas/git_objects.py`](../backend/mas/git_objects.py) |
| 模型、执行器、交付门禁 | [`backend/mas/providers.py`](../backend/mas/providers.py)、[`backend/mas/executors.py`](../backend/mas/executors.py)、[`backend/mas/delivery.py`](../backend/mas/delivery.py) |
| 本地启动/停止 | [`scripts/manage.py`](../scripts/manage.py)、[`start.cmd`](../start.cmd)、[`stop.cmd`](../stop.cmd) |

## 8. 若将来拆成前端、后端、数据库服务器

这是**可演进方向，不是当前部署能力**。代码目录分离不等于已经能把三部分直接放到三台机器。

若未来采用“静态前端 + API/Worker 后端 + 独立数据库”，至少还需要：

1. **数据库迁移**：把 Store 的 SQLite 行为、schema 迁移、JSON 查询、事务/锁和分页语义迁移并验证到 PostgreSQL 等服务端数据库；不能把 SQLite 文件放到网络文件系统后让多机共用。
2. **共享文件存储**：把项目文件、运行产物、日志和候选快照从隐含的本地路径契约迁移到对象存储/共享文件服务，并为 API 与 Worker 统一处理授权、版本、校验和预览/下载。
3. **队列与 Worker 协调**：明确多 Worker 抢占、租约、幂等、取消、任务恢复、并发和数据库事务边界；当前 SQLite jobs 表和本机进程管理不是跨机器任务队列。
4. **运行配置与运维**：集中管理加密密钥、模型凭据和配置；提供 HTTPS/反向代理、域名与 CORS/同站策略、数据库备份恢复、文件保留、监控、日志、健康检查及迁移回滚方案。
5. **分层重构（可渐进）**：逐步把 `api.py` 中的用例编排移至明确的应用服务，并定义可替换的数据访问与文件存储接口，再迁移数据后拆部署。

建议先保持当前本机模式可用，再以接口和迁移工具逐步解耦；本页不代表数据库服务器、对象存储或多机 Worker 已实现。

## 9. 延伸阅读

- [系统架构设计规范](architecture.md)：设计原则、状态机与系统演进约束。
- [存储升级与连接复用](storage-upgrades.md)：当前 SQLite 迁移、分页及连接处理。
- [模型配置](model-settings.md)：Provider、协议和预算设置。
- [执行验收与回归](platform-validation.md)：验证入口及验收边界。
- [可靠性说明](reliability-status.md)：能力成熟度与已知限制。
- [文档导航](index.md)：更多操作说明、历史交接与规划文档。
