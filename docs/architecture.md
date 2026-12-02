# MAS Studio 系统架构与设计规范

本文包含设计目标。当前行为及未完成工作以 [可靠性说明](reliability-status.md) 和 [实施台账](agent-guide-progress.md) 为准。尚未完成通用循环与能力声明重构，也未据此证明任意真实任务都能自主交付。

MAS Studio 是一个在本地运行的**通用多智能体成果生产工场（Universal Multi-Agent Outcome Platform）**。本文档阐明系统的顶层架构设计、核心子系统协作逻辑与关键技术规范。

---

## 核心设计哲学：成果驱动（Deliverables-First）

经典多智能体开发平台常将自身局限于“纯软件工程”，强行要求所有任务遵循软件瀑布模型（需求 $\to$ 架构 $\to$ 接口 $\to$ 数据库 $\to$ 实现 $\to$ 测试）。这导致了严重的形式主义和资源浪费。

MAS Studio 的根本定位是**通用的成果生产工场**：
$$\text{任意需求目标 + 输入资料} \overset{\text{智能体拓扑协作}}{\Longrightarrow} \text{经过严格验证的真实成果物（数据 / 图表 / 报告 / 代码）}$$

- **软件开发只是成果物的一种特例**；
- 算法实验（产出 CSV 数据与收敛图表）、商业分析（产出指标报表）、论文复现（提取公式原图与复现对比）、文档翻译整理同样是一等公民；
- **要求实跑时，声明的成果物生成并通过配置校验是必要门槛**。另须核对领域语义、真实执行来源及统计口径；合法 SVG 或非空 CSV 本身不能证明数值正确。

---

## 整体系统分层架构

```mermaid
flowchart TB
    subgraph UI ["用户层 · 交互协同"]
        Canvas[协作拓扑画布 VueFlow]
        NavigatorUI[领航共创驾驶舱 AssistantPanel]
        DocCenter[文档与报告中心 FileWorkspace]
    end

    subgraph Service ["服务与调度层 · FastAPI"]
        API[RESTful API 引擎]
        StoreDB[(SQLite 元数据与事件流)]
        Worker[持久化任务调度 Worker]
    end

    subgraph Execution ["执行与会话底座"]
        Navigator[领航中枢 Assistant]
        StateRunner[有界状态机调度 Runner]
        NodeSession[持久会话账本 NodeSession]
        DraftEngine[草稿增量引擎 NodeDraft]
    end

    subgraph Infrastructure ["基础设施与执行环境"]
        Providers[多模型协议适配 Chat / Responses / Gemini]
        Executor[执行器 Local Subprocess / Docker]
        DocEngine[直接 PDF 原页渲染 pypdfium2]
        GitStore[不可变 Git Loose-Object 快照库]
    end

    UI <--> Service
    Service <--> Execution
    Execution <--> Infrastructure
```

---

## 六大核心子系统设计规范

### 1. 拓扑编排：有界反馈状态机（Bounded Feedback Loop）

当前调度保留 `replan_N`、`fix_N`、`retest_N` 等轮次实例，以有界循环驱动返工。它们是可追溯的执行记录；实现/评审/测试之外的通用循环仍需泛化：

```mermaid
stateDiagram-v2
    [*] --> 需求与预检
    需求与预检 --> 核心实现或实跑

    state "迭代与质检反馈环（最多 max_rounds 轮）" as Loop {
        核心实现或实跑 --> 独立评审与测试: 提交冻结候选
        独立评审与测试 --> 核心实现或实跑: 打回反馈 (测试报错 / 缺陷)
    }

    独立评审与测试 --> 交付实跑与产物生成: 测试与评审双绿通过
    交付实跑与产物生成 --> 成果验收通过: 校验 CSV/图表非空且合规
    交付实跑与产物生成 --> [*]

    Loop --> 人工干预_needs_input: 超过轮次上限仍未收敛
```

- **双重退出守卫（Guards）**：
  - **成功守卫**：`all(review == pass) && tests.passed && delivery_outputs_verified` $\to$ 直达交付；
  - **安全边界守卫**：`current_round >= max_rounds` $\to$ 触发暂停，平稳进入 `needs_input`，把完整改动对比与未决日志呈送用户决断。
- **自适应工程模式**：
  - **直达实验/数据流（`profile="direct"`）**：新模板为准备实现、独立校核、回归与短测三个节点，之后由平台运行正式入口并归档成果。统计报告由入口根据实际数据生成，普通测试节点不冒充正式实验。旧确认拓扑不自动替换；
  - **轻量流（`profile="light"`）** 与 **小修复（`profile="patch"`）**：针对不同代码维护场景按需裁剪。

---

### 2. 智能体会话与心智连续性（NodeSession）

非代码任务可使用单独的 `artifact_review`。它只读已声明上游的真实文档产物，使用 `artifact_version` 绑定生产节点、尝试和内容，并通过实际读取记录及交付前复核拒绝旧结论。该版本独立于代码快照；当前支持单次文档审阅及受限文档复核循环，详见 [文档产物审阅](artifact-review.md)。

针对“新节点失忆导致推倒重写、炸毁接口、突破 32K 输出限制”的核心痛点，实现**心智连续机制**：

- **会话锚点继承（Session Anchor）**：
  当前交付修复设置 `fresh_rework_context`，按新冻结候选建立会话和草稿；普通恢复沿用已保存会话。跨轮连续性应保留约束、修改、未决项与版本绑定，不能宣称始终完整继承原作者全部历史。
- **结构化打回反馈注入（`qa_feedback`）**：
  当前修复会话接收本轮定位、失败摘要、问题清单和原始证据引用；普通恢复保留已有反馈。模型仍须核对当前候选，不能把历史失败当作新候选已失败。
- **增量草稿（`NodeDraft`）**：
  同一节点恢复时复用已保存检查点；新的交付修复轮以本轮冻结候选为底稿，旧修改通过已冻结内容与历史交接延续。可用精确 `replace` 提交局部补丁，但不保证每次修复耗时。

---

### 3. Token 效率与上下文治理

针对长任务反复读取相同文件、重复输入增长的问题，提供以下机制：

1. **历史工具结果自动脱水剪枝（Tool Result Pruning）**：
   - `read` 返回预算内的所选正文片段，供当步核对；
   - 当前在上下文有压力时，对较早长结果投影为可回查引用；空间充足时保留必要正文。引用形态例如：
     `[已于第 1 步读取 experiment.py (41KB)，见 artifact:xxx。代码已存盘，请局部打补丁]`；
   - 压力下的投影不删除原始记录，模型仍可按引用回读；实际 Token 效果需测量。
2. **大文件有界视窗阅读（Bounded Window Read）**：
   - 长文件优先用 `outline`/`symbol` 或字面 `search` 定位，再按范围读取；当前有单次片段上限，尚不能把所有读写和重读都归因于一条 300 行规则。
3. **前缀缓存对齐（KV Cache Prefix Reuse）**：
   - 稳定规范与动态工作状态应分离，缓存效果以供应商真实明细和固定回放度量比较；当前没有证据支持固定的成本下降比例。
4. **跨轮内容核验与问题清单**：
   - 新读取记录保存片段和全文哈希及候选版本，下一轮重新计算所选范围的哈希。索引只带位置、哈希和证据引用，新会话仍可核对正文；没有哈希的旧记录仅作定位。
   - `manifest:delta` 列出文件变化，`candidate-diff:<路径>` 按需返回上一候选到当前候选的真实差异；它不复用旧候选的验收结论。
   - 评审与实际回归观察归一到问题清单。问题有来源、版本和重开记录；旧候选问题须复核，未再次提及不会自动解决。当前清单为执行时维护的证据索引，不代替验收守卫或用户决定。

---

### 4. 领航双向共创驾驶舱（Interactive Navigator Engine）

领航助手不再是一个冷冰冰的单向答题机，而是全局协同交互中枢：

- **方案上下文感知（Context-Aware）**：
  领航在对话中能够读取当前正在审核的待决拓扑方案（`pending_proposal`）与最新运行诊断；
- **弹窗内双向交流微调**：
  用户在拓扑方案弹窗中可直接输入微调建议（如“太复杂了，只要预检、实跑和出图3个节点”），点击发送后自动呼叫领航更新方案，形成双向协商闭环；
- **鲁棒容错解析与平滑降级**：
  领航可对可识别正文和只读请求有限恢复，不把含糊的结构推断成写入或权限操作。流式重复闭合字符保护可提前停止明显无效生成并保留原文与未知用量；参数是否允许回退仍遵循用户配置，HTTP 400 不等于某个参数必然不受支持。

---

#### 领航方案确认时序


```mermaid
sequenceDiagram
 participant U as 用户
 participant N as 领航助手
 participant P as 平台
 U->>N: 提出需求与约束
 N-->>U: 候选拓扑
 loop 需要调整时
 U->>N: 修改意见
 N-->>U: 更新方案
 end
 U->>P: 应用并确认拓扑
 U->>P: 开始运行
 P-->>U: 运行状态与证据
```
当前是领航主导规划、用户确认、平台调度；未来自组织方案不属于现有实现，见 [路线图](roadmap.md)。

### 5. 文档原件直接解析与视觉多模态（Document Engine）

- **零 Office 进程依赖**：
  内置 `pypdfium2`，直接在 Python 进程内完成 PDF 矢量栅格化为高分辨率 PNG 图像，不唤起 Word、PowerPoint 或外部宏进程；
- **全平台共享证据（Shared Visual Evidence）**：
  任意节点提取的文档原页或转写记录自动沉淀为项目级共享资产，后续所有阶段与返工轮次可直接复用，不重复消耗视觉模型额度。

---

### 6. 不可变成果快照与安全隔离（Storage & Git Objects）

- **Git Loose-Object 内容去重**：
  项目历史交付与多版本快照统一存入底层的 `.mas-git-objects` 对象库，相同文件跨轮次零拷贝存储，避免磁盘空间膨胀；
- **执行环境双模隔离**：
  - **隔离执行模式（Docker）**：适用于不受信的外部代码与复杂环境隔离；
  - **可信本地模式（Trusted Local）**：由平台 Python 环境以子进程直接运行，通过 `execution_manifest` 进行执行前后文件指纹（SHA-256）校验，严防测试代码篡改被测源码的作弊行为。
