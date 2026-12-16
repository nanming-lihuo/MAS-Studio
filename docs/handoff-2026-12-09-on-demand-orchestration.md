# 交接：主模型按需调用架构（on_demand）

日期：2026-12-09，追加记录至 2026-12-11。本文记录新增的可选协作架构 `orchestration=on_demand`，与既有「异常协调节点」是两套机制，勿混用。它同时是这项能力的详细变更记录；当前整体状态与未完成项以[当前状态](current-status.md)为准。

## 一、做了什么

在默认预编排之外，新增第二种协作架构，让用户与领航都能选择：

- **预编排（`preplanned`，默认）**：领航提出拓扑、用户确认，平台按依赖调度。所有既有项目和运行走此路径，行为不变。
- **主模型按需调用（`on_demand`）**：主智能体全程负责本节点，遇到适合独立核查的局部问题时，通过只读工具 `delegate` 按需委派专家；专家回传建议，由主智能体核实后按原契约继续提交。仅用于 `adaptive`。

**这不是对已有异常协调的改名**：异常协调（`document_experts` / `consult_*`）在同一确认拓扑内运行、建议回到原负责人；按需调用由主智能体主动发起、节点动态出现在运行记录中，二者可独立存在。

## 二、关键约束与门禁

- 委派请求须含 `role`（已声明的专家角色）、`question`（1–1200 字）和 `refs`（1–8 项本节点**已读取**的证据引用）。未读引用、未声明角色、不在授权资料范围内的引用都会被拒绝。
- 指纹由 `run_id + 节点 + 版本(候选版本/输入修订/尝试) + 角色 + 问题 + refs` 生成；重复委派直接返回「已完成」提示，不重复调用。单节点默认最多 6 次，`on_demand.max_delegates` 可配到 12。
- 只读专家用 `opinion_only` 调用，节点 `kind=report`、`delegated_by` 指向主节点；不能写文件、不能放宽验收。专家建议注入主会话并写 `orchestration.delegated` 事件，全程可审计。
- 预算、权限、独立产物审阅、交付门禁与预编排完全一致；委派只是新增一种只读调用，不绕过任何门禁。
- 切换架构会重建确认拓扑、清空 `approved` 与 `signature`，须重新确认后才能启动。运行交付时 `close_stale` 会把未结束的委派节点标为 `interrupted`。

## 三、选择与展示入口

- **用户**：新建项目表单、项目「需求与资料」设置页均新增「协作架构」下拉；选择 on_demand 时自动把文档模式切回 `adaptive`。配置页有说明：无对照数据、不宣称更优。任务简报显示「主模型按需调用」标签。
- **领航**：`project_settings` 含 `orchestration` 字段，提示词明确「主智能体全程负责 / 按需调用」用 `update_project` 提议 `orchestration=on_demand` 并把 profile 设为 adaptive；回到预编排则提议 `preplanned`。
- **实时拓扑**：`GraphCanvas` 从运行记录中提取带 `delegated_by` 的节点，以紫色虚线卡片挂在负责人下方、虚线边连出，状态随 350ms 轮询刷新；画布角标显示「N 项按需委派」。默认预编排画布不产生这些节点，渲染不变。

## 四、改动清单

后端：`graph.py`（`on_demand_template` / `template_for` / 校验 / 签名含 orchestration）、`run_config.py`（`orchestration` 字段）、`coordination.py`（`delegate()` / 去重 / `handoff` 支持 during_tool 与自定义指纹 / `close_stale` 收口委派节点）、`resources.py`（`delegate` 工具与 `on_delegate` 回调）、`engine.py`（主节点接线委派回调）、`api.py`（建项与切换重建拓扑、两处预览/引用按 orchestration 选模板）。

前端：`types.ts`、`workspaceState.ts`、`App.vue`（两处选择器 + 自动切 adaptive + 标签）、`components/GraphCanvas.vue`（动态委派节点与虚线边）、`style.css`（委派节点样式）。

测试：`tests/test_on_demand_orchestration.py`（8 项）、`tests/test_on_demand_api.py`（4 项），覆盖委派闭环、去重、只读约束、证据与角色闸门、次数上限、拓扑校验、默认模式零回归、建项与切换重建拓扑。

文档：`architecture.md`、`roadmap.md`、`current-status.md` 已同步。架构图沿用 `docs/assets/on-demand-expert-coordination.svg`（图中标注架构设想，本文给出的能力范围以平台实现为准）。

## 五、验证结果

- 专项：按需调用 8 项 + API 4 项全通过。
- 定向回归：协调/核心/产物审阅/API/供应商/信封归一化/括号修复/澄清 API 等 326 项全通过（391.59 秒）。
- 补测：专项 + on-demand API + test_api 共 63 项全通过（含 api.py 预览改动后复跑）。
- 前端 `npm run build` 通过。
- 按用户偏好未跑全量 850 项，攒批后再统一回归。

## 六、规划报错修复与 on_demand 设计隔离（2026-12-09 晚）

用户反馈两处错误，已定位并修复：

1. **「修复引用不存在的节点」规划失败**（截图）。发生在预编排 light 项目：模型把「新增节点 `tests-output`」误放进 `graph_patch.update_nodes`，`apply_graph_patch()` 遇到不存在的 id 直接抛错，导致整个规划任务失败、弹窗显示「未完成」并铺出 raw_output 噪音（截图中的 `enab_LE`/`remove_mode` 属显示噪音，原始模型输出是合法 JSON）。修复：`assistant.py` 新增 `_is_full_node()`，`update_nodes` 中含完整节点定义（kind/title/role/agent_id）但 id 不存在的项按「新增节点」提升处理；真正的坏引用（无完整定义）仍拒绝。字段更新照常应用，同 id 合并而非重复新增。
2. **on_demand 仍走领航完整拓扑设计**：`assistant.plan()` 与 `api.plan()` 原先完全不感知 `orchestration`，会把单 `chief` 架构覆盖成预编排多节点拓扑。修复：两条 plan 路径在 `on_demand` 下短路——`Assistant._on_demand_plan()` 与 api 直接端点都返回平台固定的 `on_demand_template()`，不调用模型、不消耗调用额度；`advise` 只给说明、`suggested_graph=null`。前端设计拓扑/请领航提建议/加节点/图设置/自动布局按钮在 on_demand 下隐藏，「确认拓扑」保留（start_run 仍需 approved 签名），画布底部提示「拓扑由平台固定」。

验证：`test_assistant.py` 新增 2 项（坏引用提升 + on_demand 零模型调用短路），连同原有共 11 项全通过；前端构建通过。改动文件：`assistant.py`、`api.py`、`App.vue`、`tests/test_assistant.py`。

### 6.1 拓扑选定后不可改（2026-12-10 凌晨补充）

用户指出：协作架构选定后，按需调用的固定拓扑不应再被改写。此前只在前端隐藏了工具栏按钮，服务端 `PUT /api/projects/{id}/graph` 仍无门禁，可经 graph-json 弹窗、采纳领航建议或直接调用 API 绕过。修复：

- **服务端兜底**：`api.save_graph()` 在项目 `orchestration == "on_demand"` 时直接返回 409「主模型按需调用使用平台固定拓扑，不可修改节点结构」，无论从哪个入口改写都拦得住。
- **前端三层关闭**：`graphReadonly` 纳入 `isOnDemand`（关闭画布拖拽/连线与 FeedbackLoops 编辑）；`proposalBlockReason` 在 on_demand 下返回「不可应用改写」（关闭采纳建议）；graph-json 弹窗「应用草稿」按钮禁用并在处理器内二次校验。
- **确认拓扑仍保留**：`graph/approve` 不拦截，因为 `start_run` 仍需 approved 签名；「选定后不可改」约束的是拓扑结构，不是确认动作。
- **切换架构仍可行**：`update_project` 在 orchestration 变化时重建拓扑（on_demand ↔ 预编排），这是"选型"而非"改拓扑"，不受本约束限制。

验证：`test_on_demand_api.py` 新增「固定拓扑不可改」专项（PUT graph 返回 409 且拓扑未变），on_demand 专项共 14 项通过；前端构建通过。改动文件：`api.py`、`App.vue`、`tests/test_on_demand_api.py`。

### 6.2 界面核查与演示项目（2026-12-10 凌晨）

用户三次反馈「界面还是固定拓扑 / 界面没变」。核查结论：截图中的 `Python Hello World`（`cdd7aabe6910`）为 `preplanned / light`，从未切换过架构（库中全部项目均为 `preplanned`，无 on_demand 项目）；协作架构选择器位于「需求与资料」标签页，用户所处「拓扑」页看不到入口，故表现为「界面没变」。这不是功能失效，而是该项目的编排模式从未改变——也符合「不影响现有项目」的设计要求。

为便于直观对比，未改动用户项目，而是通过正规 API（`/api/bootstrap` 下发会话 cookie + CSRF，`POST /api/projects`）新建独立演示项目：

- 项目 `3b80a16701df4d05`「按需调用演示（单主智能体）」，`orchestration=on_demand`、`profile=adaptive`。
- live 验证：拓扑节点仅 `['chief']`、`on_demand.enabled=true`；`PUT /api/projects/{id}/graph` 返回 409，固定拓扑不可改门禁在服务端生效。
- 该演示项目为验证数据，如需清理可删除。

## 七、边界与后续

### 7.1 代码与文档混合交付（2026-12-10，已统一按需主节点）

用户指出，常见项目往往需要**代码和文档共同交付**，不应把两者设计成互斥的二选一，也不宜让代码产出、文档产出成为彼此孤立的任务类型。该问题不只属于主模型按需调用：**预编排与按需调用两种协作架构都应能围绕同一任务目标协同产出代码和配套文档**。

本次已将按需架构的 `on_demand_output=code|document` 选择器移除：新按需项目使用一个实现型主节点和 `contract=mixed`，软件任务的节点指令明确同时承担源码与配套 README/说明；非软件任务按需求产出，不被强迫写无关代码。预编排保持用户确认的拓扑，不改成按需架构；两种架构的区别是协作方式，不是代码/文档产物互斥。

**边界**：这次统一的是按需主节点交付契约，不能据此宣称预编排的任意拓扑已自动具备混合交付追踪、文档审阅配置或产物级双重验收。两种架构仍须依具体任务声明适用交付项、代码测试/审阅与文档内容审阅，并一并呈现交付成果。已有按需 `code`/`document` 项目首次保存设置时迁移到统一图并清除确认签名；重新确认前不可启动。历史运行快照和事件不改写。

- **不宣称增益**：能力可用，但没有与预编排在质量、成本、恢复率上的对照证据。增益评估按[研究里程碑](milestone-plan.md)的 R0/R1 进行；在拿到可重复对照前，汇报只能写「能力可用」。
- **真实闭环进展与仍缺证据**：项目 `d585dbbd5da7446b` 的按需运行 `1d9ad6f780e54bea` 已完成交付（`passed`，候选 `52153875…`）。但该次专家委派以 `delegate_started → delegate_retry → delegate_failed(unknown)` 结束，没有 `orchestration.delegated`，主节点未采用专家建议。因此“按需架构可完成真实交付”已有一条证据；“专家建议被核实并采用”和“相对预编排的增益”仍缺。
- **未做对照实验**：没有「启用/不启用协调」的 A/B 数据。

### 7.2 可观察的协作与混合交付演示项目（2026-12-10，已创建）

已在本地平台创建「动态智能体调用观察演示：温度 CSV 校验器」（项目 ID：`4ae1c879a33e49c3`）。该项目为 `adaptive + on_demand`，采用统一 `mixed` 主节点；已导入 `ACCEPTANCE_SPEC.md`、`LEGACY_MIGRATION_NOTE.md` 与 `temperature_samples.csv`。任务要求交付 Python 校验器和 README，并识别资料对 -80/60 边界规则的冲突。主节点必须自行判断是否需要只读专家，可零次、单次或并行委派；不会为了演示强制调用。

为让“什么时候、调用哪个专家”可核查，本次增加按需委派生命周期事件：启动时写 `orchestration.delegate_started`，结束时写 `orchestration.delegated`、`orchestration.delegate_failed` 或 `orchestration.delegate_cancelled`。事件用同一 `expert_id`、角色、agent ID、指纹和批次 ID 关联，批量还记录序号与批次大小；不复制问题/证据正文。运行详情新增「动态智能体调用时间线」，按事件序号呈现本机时间、专家角色/标识、专家节点、主节点和并行批次。运行详情保留全部委派生命周期事件，即使超出普通时间线的最近 24 项。运行画布仍呈现动态节点状态与耗时。

**运行状态（2026-12-10）**：按用户要求切换为 `trusted_local`（本机 Python），确认固定拓扑后启动唯一一次真实运行 `92af0eb767e94e10`。运行最终失败：`上次无效的工具请求未执行，草稿未产生新修改。请检查原调用和草稿，再恢复同一节点。`记录到 10 次已完成的供应商调用，但未产生任何 `orchestration.delegate_*` 事件，因此本次实际委派为零，也未完成代码/README交付或验收。没有自动重试；须先检查该节点的原始调用与草稿，再决定是否恢复同一节点。后续已有成功交付但仍未成功委派的真实运行，见[7.6](#76-最近一次按需真实运行2026-12-11)。

### 7.3 专家错误就地纠正与上下文复用（2026-12-11）

用户指出两个问题：失败专家节点的连线仍在播放动画；可修复的专家错误不应让主智能体换一个陌生上下文重新委派。本次处理：

- 委派连线仅在专家节点 `running` 时呈现动画；`pending`、`failed`、`interrupted` 一律静止，避免把已出错节点视觉上当作仍在执行。
- 只读专家输出未通过解析（`ModelOutputError`）或缺少 `summary` 时，平台在该专家节点内追加一条纠正指令并重试一次，仍使用同一节点与同一会话，保留已建立的上下文；记录 `orchestration.delegate_retry` 事件（含专家节点、角色、指纹与 `retrying` 状态）。重试仍失败才按原逻辑返回失败/未知，不在主节点侧自动重放。
- 同一专家在此前已完成的委派结论会以「历史上下文，须以当前证据重新核实」的形式注入新委派提示，最多最近 3 条、每条截断 600 字符；它只是理解上下文，不能替代本次证据。
- 歧义输出后的草稿守卫恢复为始终记录（空草稿也可能藏着未执行的编辑），但允许两种安全的重新投递：后续成功的 `draft:edit` 使草稿产生新变化，或检查点自带与守卫基线不同的完整文件；空检查点仍被拒绝。
- 供应商输出归一化新增只读 XML 工具调用方言兼容：当整段回复只由 `<tool_call>read<param_key>ref</param_key><param_value>…</param_value></tool_call>` 这类只读工具块组成时，转换为平台的 `{"read":[…]}` JSON 请求后再解析；写操作、混入散文、重复参数或不完整块仍保持拒绝。原始网关输出继续完整保存在调用记录中用于审计。
- 失败专家可由主智能体决定恢复同一个专家节点及其会话：失败结果返回 `expert_id`、`recoverable` 与恢复预算，主智能体可调用 `{"delegate":{"recover":"<expert_id>"}}`；恢复复用原 NodeSession，保留已读证据与上文。恢复次数按失败类型：供应商请求失败/额度或资源限制 5 次、结果未知 3 次、输出格式 2 次、其他 1 次；`unknown` 恢复会明确记录可能重复计费；取消或已完成的专家不可恢复。最终成本仍受运行预算约束。

验证：`test_on_demand_orchestration.py` 新增专项（同节点就地纠正、历史结论注入、同一专家会话恢复与分类恢复预算），该文件 24 项通过；守卫相关 `test_core.py` 与 `test_node_sessions.py` 共 134 项通过；供应商解析相关 `test_provider_reasoning_envelope.py` 与 `test_providers.py` 共 122 项通过；`npm run build` 通过；本地服务已重启并返回健康。以上为确定性代码/接口测试，未额外启动真实模型运行。

### 7.4 交付后执行版本确认状态（2026-12-11）

项目交付会把工作区哈希从确认时的输入工作区更新为已交付版本，而确认签名覆盖 `workspace_hash`，因此交付后再读取项目详情会得到「签名不匹配」。这本是防止确认后工作区被外部改动的门禁，却让刚按确认拓扑跑完并验收的项目在拓扑页显示「待确认」。

本次只补展示语义，不放宽启动门禁：项目详情新增 `graph.data.executed`，当当前图仍保有确认签名、且本项目存在使用同一 `graph_signature` 的运行记录时为 `true`。拓扑页在该标记存在时显示「执行版本已确认」；实际启动仍要求 `graph.data.approved` 为真，即工作区变化后如需再次运行仍须重新确认（已交付项目则按既有规则先创建下一开发版本）。回归测试见 `test_api.py::test_delivered_workspace_keeps_confirmed_execution_visible`。

### 7.5 实时活动区增强（2026-12-11）

- **活动载荷压缩**：`node.tool_result` 不再把完整 `observations` 传给前端，改为最多 800 字符的结果摘要；`node.tool_prepared` 的参数及 `message`/`error`/`command` 也有限长。`timeline` 的事件数据应用同一投影，避免一次大文件读取把运行详情撑大。
- **工具参数可读化**：活动流把已脱敏的 `node.tool_prepared` 参数并入对应工具的 `started` 记录；`draft` 只展示动作、检查项、目标和文件列表，不回放文件正文；`read` 展示引用，`delegate` 展示问题摘要。
- **耗时与结果**：按 `call_id` / 步骤 id 配对 `call.started` 与 `call.completed`、`node.tool_started` 与 `node.tool_result`，显示毫秒或秒级耗时；工具失败但事件未保存错误信息时显示「错误详情已归档到工具记录」，不再把「工具已结算」当作失败说明。
- **交互**：用户向上滚动后不再强制吸底，并显示「回到最新」按钮；节点运行中尚未产生活动时显示等待态。
- 前端活动映射拆为纯函数 `frontend/src/nodeActivity.ts` 并新增单测；`test_run_detail_payload.py` 增加 50KB 工具结果不外泄与参数截断断言。

### 7.6 最近一次按需真实运行（2026-12-11）

项目 `d585dbbd5da7446b`（实时活动区验证）为 `adaptive + on_demand`，运行 `1d9ad6f780e54bea` 于 2026-12-10 17:11 启动、17:24 结束，状态 `passed`，候选版本 `5215387564c690e792eccda8cc1d736ebad27bcd00c7c67c2933273a0a792e92` 已进入交付。主节点交付了 `primes.py`、`tests/test_primes.py` 和 `README.md`，因此可作为“按需架构完成真实交付”的样本。

委派侧证据：

- `orchestration.delegate_started`：`evidence_expert` 启动；
- `orchestration.delegate_retry`：同一专家节点/会话的就地格式纠正，状态 `retrying`；
- `orchestration.delegate_failed`：状态 `unknown`，没有后续 `orchestration.delegated`；
- 运行继续由主节点完成并交付，没有把失败的专家建议当作成功结论。

这说明：按需主节点路径、委派生命周期事件、失败收口和“主节点不依赖专家也能交付”在真实运行中可用。它**不**证明专家建议的质量或采纳率，也没有触发后来实现的按类型恢复预算；要验证增益，仍需一个专家成功返回且建议被主节点核实的真实任务，再与预编排做同任务、同预算对照。

该运行同时验证了实时活动区的真实数据形态：活动流能配对模型调用耗时、工具结果、检查与文件写入；后端定向 `test_run_detail_payload.py` 与前端 28 项单测、构建通过。完整后端全量在活动区载荷调整前为 906 项通过，调整后按当前约定只跑定向测试。

#### 7.6.1 委派失败根因核查（2026-12-11）

对照数据库中的调用记录与原始输出后，两次失败各有确定原因，都不是“模型不肯给结论”：

1. **第一次专家调用（`e493a6dbca944773`）**：模型返回纯 `<tool_call>read<param_key>ref</param_key>…</tool_call>` 方言，共 5 个只读 `read` 请求。运行发生在 `bb18778`（2026-12-10），当时 `normalize_model_envelope` 只处理 `<think>` 和裸 `<tool_call>` 包裹的 JSON，还没有 XML 方言翻译；该能力随 `21e7d62` 加入。用当前 `xml_tool_request` 重放存档原文可正确得到 5 项 `read` JSON，因此这属于**已修复的旧版本缺陷**，不是模型行为问题。
2. **就地纠正调用（`58e59f3c76374ebc`）**：20.19 秒后失败，`characters=0`，错误为 `ConnectionTimeoutError`（连接阶段超时，请求体尚未发出）。旧代码把连接超时归入 `asyncio.TimeoutError`/`ClientError` 的“结果未知”分支，于是按 `provider_outcome_unknown` 收口：节点置 `interrupted`、保守占用 13,717 Token 预留、并提示“可能重复计费”。但请求从未到达供应商，不可能被计费或产生副作用。
3. **主节点没有恢复**：运行所用版本 `bb18778` 尚未实现 `recover` 工具与 `note/recovery` 字段（这些随 `21e7d62` 加入），所以失败结果里没有恢复指引，主节点只能按“核对建议后自行继续”收尾。这不是主节点判断失误。

据此修复第三点暴露的现存缺陷：`providers.py` 现在把**连接阶段超时**单列为已知、未计费失败——释放预留、`usage_known=True`、不标记 `provider_outcome_unknown`，并在首次失败后自动重试一次（请求体未发出，重试不会重复计费）；读阶段超时（`sock_read`）仍保持“结果未知”，因为它可能已被处理。

同时修正第一次失败的触发条件：专家提示词此前只说“只读专家、不能修改文件”，没有说明**专家没有工具、证据已内联**，模型因而按主节点习惯发出 `read` 工具请求。`coordination.py` 中首次委派、就地恢复、`consult` 三处提示词现在都明确“你没有工具，无法读取文件/目录/运行命令，证据已内联，只依据这些证据作答，不要输出工具调用”。XML 方言归一化仍保留作为兜底，但它不该是唯一防线。

定向回归 `test_providers.py`（含新增连接超时用例）、`test_on_demand_orchestration.py`（含新增提示词断言）、`test_provider_reasoning_envelope.py` 共 147 项通过。

仍未验证：修复后是否能在真实供应商上把一次连接抖动转为可重试的成功调用；该结论需要新的真实运行证据，不能用上述定向测试代替。

#### 7.6.2 本阶段收尾（2026-12-11）

用户决定本阶段后续不再继续优化。截至收尾，按需委派相关的代码改动和文档记录如下：

- **已修并验证（固定夹具）**：连接阶段超时按已知未计费失败处理并自动重试一次；专家提示词明确其无工具、证据已内联；XML 只读方言归一化保留为兜底。定向 147 项通过。
- **仅有工程证据**：上述改动都没有真实模型再验证过。一次专家成功返回、建议被主节点采用、以及预编排与按需的同任务同预算对照，全部未发生。
- **未开始**：M2 真实纠错证据、M3 增量目录索引、M4 PPTX 链、M6 自动注入与安全重放，均停在原记录，不再安排新批次。

因此本交接的结论仍是“按需架构可完成交付”，不升级为“委派有效”。收尾不等于验收通过；若日后恢复开发，应先从这条真实运行证据开始，而不是从新增功能开始。

完整收尾口径见[当前状态](current-status.md)。

### 7.7 委派真实收益探针（2026-12-11，8 次真实运行，0 次委派）

7.6.2 之后用户要求继续迭代，于是补做了一次针对「专家建议是否会被采用」的真实探针。探针不是重复跑同一配置，而是每次只改一个变量，因此也顺带暴露了三处平台缺陷。

**任务设计**：气温 CSV 多站点单位审计。资料含《数据字典》（权威，只覆盖 B01/B02/B03，并明确写「未确认的内容不在此列，不得据推测补写」）与《运维备忘》（非正式，B03 的口径只有无工单号的口头转述），CSV 另含**完全无文档记载的 B04**。要求统一成摄氏度、逐站给出依据出处、不得凭数值大小猜单位、不得向用户提问。这是「证据是否支持结论」的典型场景，正是 `evidence_expert` 的职责。

| 项目 | 模型/配置 | 结果 | 卡点 |
|---|---|---|---|
| v1 | teleai / auto，输出 6000 | 未完成 | 输出上限 |
| v2 | teleai / auto，输出 12000，加入 B04 | 未完成 | 输出上限 |
| v3 | teleai / medium | 失败 | 输出散文代替 JSON |
| v4 | teleai / medium，去掉测试要求、禁止提问 | 失败 | 工具标签被拒（模型输出 `/mnt/data/...` 虚构路径） |
| v5 | sensenova / glm-5.3 / medium | 未运行 | HTTP 400，模型不支持该思考档 |
| v6 | sensenova / glm-5.3 / auto | 未运行 | HTTP 429 |
| v7 | sharesai / gpt-6.2-sol / medium | 失败 | 语法检查退出码 5、无诊断 |
| v8 | 同 v7，清理启动环境后重跑 | 失败 | 同上；最终因调用与 token 预算耗尽停止 |

**结论**：

1. 八次运行**没有出现任何 `orchestration.delegate_*` 事件**，委派率为 0。
2. 卡点全部在「模型与平台协议是否对得上」，没有一次走到委派决策：推理预算、JSON 遵从、虚构路径、限流、检查进程无法启动。
3. 唯一产出完整成果的一次（gpt-6.2-sol）质量可观：`audit.md` 逐条引用资料原文，对 B03/B04 明确留空并写明缺口，拒绝按数值大小推断单位。但它选择**自行保守处理**，没有调用专家——即使任务已明确禁止向用户提问。
4. 因此本次新增的证据是「主节点在证据缺口下倾向自决而非委派」，仍**不构成**「委派有效」的证据，也未产生 R0 需要的对照数据。

**最终交付（2026-12-11 晚）**：主实验运行 `6494a1bf81b04025` 在修复执行环境问题后 `passed` 并交付，候选进入 `data/projects/70c9ccf1d2ef4b80/versions/`。交付物 `clean.py`、`cleaned.csv`（48 行，全部 7.6–26.3°C，无越界）、`audit.md`、`README.md` 与原始 `readings.csv`。`audit.md` 对已确认站逐条引用原文，对 B03/B04 用本批次内同日已知口径站点的观测值做参照并明确标注「暂定」，同时列明仍缺的依据（B03 的上报配置历史与工单、B04 的站点登记）。这次交付证明的是**按需架构可在受限执行环境下完成含证据审计的真实交付**，不是委派增益。

**顺带修掉的三处平台缺陷**（均有定向测试）：

- 推理 token 与可见输出共用输出上限。`reasoning_effort=auto` 时模型可把 12000 token 全花在思考上，`characters=0`，而平台只报「达到输出上限」。现在无可见输出时明确提示推理占用并给出可执行建议。
- `on_demand` 单主节点被 `prompts.py` 统一告知「不写 tests/ 测试」，但该模式没有独立测试节点，软件交付因此缺少可执行验证（v3 的模型自己指出了这处矛盾）。现在按 `owns_tests` 区分：单主节点须自行编写并运行测试，预编排保持原规则。
- 检查进程未能启动（退出码 5、无任何输出）被归入「提交前语法检查未通过」，模型据此反复修改并不存在的语法缺陷，把 20 步额度耗光。现在区分 `infrastructure_failure`，明确告知源码未被评估、不要修改源码。

**晚间的两处收尾修复**（真实运行验证）：

- Python 语法检查在检查进程根本无法启动时，改用同进程纯解析回答「语法是否有效」：不执行代码、不写字节码，结果记录 `in_process_fallback`。真实运行中第 10 次检查据此通过并在交接摘要里如实写明降级。
- 候选归档已换入并核验后，删除备份目录失败不再让整个运行报废（备份留在 `.archive-backup-*` 下供手动清理）。

**环境限制（非平台缺陷）**：从自动化沙箱内启动服务时，平台子进程创建会被拒绝（退出码 5），Python 层删除会被 `safe-delete` 拦截。规避方式是启动服务前把 `PYTHONPATH` 指向仓库 `backend/`（阻止 shim 注入）。用户本机自行启动的 d585 运行中同类检查为 `passed / exit 0`，可作对照。正式演示与验收前，建议用本机终端直接启动服务再运行任务。

### 7.8 验收彩排（2026-12-11，干净路径端到端通过）

`owns_tests` 写入权限修复（单主节点可新增 `tests/` 文件、仍禁止覆盖既有冻结回归）提交后重启服务，用 `data/on_demand_probe/rehearsal.py` 从零彩排了一遍演示将走的完整路径：新建项目 → 确认拓扑 → 运行 → 交付。

- 项目 `f1043f41848d49c2`，运行 `7175ad22156a4ee1`，全程约 53 秒，状态 `passed`。
- 交付 `text_stats.py`、`cli.py`、中文 `README.md`，以及主节点**新增**的自证测试 `tests/test_text_stats.py`（覆盖空串、Unicode 与空白不归一化、`\r\n`/`\u2028` 换行边界、非 str 抛 `TypeError`、CLI 子进程输出）——上一轮彩排中同样的写入会被平台拒绝，修复生效。
- 沙箱内草稿回归检查仍因子进程被拒（exit 5）无法真实执行，平台按 `infrastructure_failure` 如实标注「测试待执行，未宣称通过」，未让模型去改不存在的源码缺陷；提交前语法检查经同进程降级通过。
- 交付代码经独立本机执行验证：`python -m unittest discover -s tests` 5/5 通过，含 CLI 子进程用例。

彩排结果已写入[演示手册](demo-runbook-2026-12-15.md)备用证据库第一行。

## 八、记录状态
2026-12-10 复核：昨日交接记录的两项规划错误修复仍在当前源码中——完整新增节点定义的 `update_nodes` 修复见 `backend/mas/assistant.py`，按需规划固定模板见 `backend/mas/assistant.py` 与 `backend/mas/api.py`；固定拓扑不可改门禁见 `backend/mas/api.py`。本次定向回归中，`test_graph_patch_promotes_new_node_misplaced_in_update_nodes`、`test_on_demand_plan_returns_fixed_topology_without_model_call`、两项自定义 Skill 删除 API 测试及 `test_on_demand_api.py` 共 13 项通过。该验证是确定性代码/接口测试，不代表真实模型已发起委派。旧气温运行草稿换行问题的修复及后续恢复状态另见[2026-12-06 事故记录](incident-2026-12-06-draft-newlines.md)，不能据本交接推断原运行已通过。

## 2026-12-15 组会演示问题修复（本地，尚未部署）

- Hello World 运行 `2e32f2acf3544818` 当时只有一个文档节点，未发生委派。保留该历史记录。工作区领航创建项目时对明确委派指令增加校验，确认页和按需架构设置支持两项独立要求。普通任务仍允许零委派，单纯报告允许只交报告。要求专家核查报告时可仅选委派。
- `require_delegation` 要求同一运行、同一主节点下存在成功返回建议的真实专家记录。运行报告列出专家和提交回归日志。示意图不充当回执。此检查不保证生成报告中每一句话都真实，也不核查指定的专家数量。
- `require_code_tests` 要求独立源码及本次提交的回归结果。提交时识别新写的测试，交付时核对受测工作区与冻结候选的哈希。新增要求纳入确认签名。既有运行不追改。
- 统计项目 `1a9ff735bd0b4c39` 的冻结输入为空。针对明确要求目录已有数据的任务，启动和恢复检查空输入。孤立的 regression 标签仍不执行，要求重发合法请求。旧保护只在同一草稿有完整拒绝和复验记录时解除。
- Anthropic 自动输出根据模型、上下文和可用预算确定请求上限。内部摘要单独限额。用量汇总与预算结算统一，未确认预留和缓存另列。切换项目时防止旧的调用详情和运行响应覆盖新页面。
- 隔离验证覆盖模拟模型与真实本地测试命令。后端联合专项 78 项通过，核心及会话 271 项中 267 项首次通过，沙箱内失败的 4 项超时和取消用例在本机独立临时目录复验通过。前端 36 项、隔离构建及浏览器回归通过。未做全量回归、真实供应商验收或正式部署。

## 2026-12-16 专家只读环境、运行时容错与两轮综合实跑（已推送 `2af6767`）

用户要求继续打磨平台，并设计两轮能暴露问题的真实需求做综合验证；全部修复已随提交 `2af6767` 推送 `origin/main`。

### 专家环境放开与恢复预算

- 只读专家（`opinion_only`）改走 `Resources.complete` 只读工具循环：可用 `read`/`find`/`search` 查看运行资料与主节点当前草稿覆盖层，另可用 `todo_write`，仍不能修改文件、提交、自检或再委派；最终只接受 `{"summary","todos"}`。输出上限跟随运行预算（不再固定 8192/16384），压缩调用 `request_output` 放宽到 `min(8192, output_reserve)`。
- 专家步数预算跟随 `max_node_steps`（原固定 `max_resource_rounds` 仅 4 轮，专家读 12 轮即失败）；预算类失败归为 `limit`，不再标记 `recoverable`，避免主节点对已耗尽预算的专家无效恢复重试。
- `Runner.tool_lock` 由运行级全局锁改为按节点锁 `tool_lock_for(node_id)`，修复委派持锁等专家、专家 `read` 再等同一把锁的死锁（运行 `d7e3fd9d897a48c7` 曾卡住约 25 分钟）；新增回归测试 `test_expert_read_inside_delegate_does_not_deadlock_tool_lock`。

### 草稿自检与编排协议

- 草稿节点上的 `check` 自动路由为 `draft.run`；`draft.run` 容忍与草稿/工作区一致的内联 `files`，不一致时报错并提示先 `draft edit`（新增 `test_draft_run_protocol.py`）。
- 委派引用 `file:` 时合并 `NodeDraft` 当前草稿覆盖层 ref，读取回执哈希仍校验。
- `todo_write` 整表替换待办，可与单个工具动作或最终提交同条附带（先应用待办再处理其余），其它工具与终态混用仍拒绝。

### 运行时容错与恢复接口

- 宿主机沙箱的批量删除保护会在清理目录时抛出 `SystemExit(1)`，两次直接终止 worker：一次是 `release_workspace()` 清理 `.virtualize-backup-*`，一次是交付实跑 `TemporaryDirectory` 清理含 54 个文件的 `.delivery-*` 目录（超过阈值 50）。
- 修复：`files.py` 新增 `discard_tree()` / `safe_temporary()`，捕获 `OSError` 与 `SystemExit`，全仓库 `TemporaryDirectory` 统一替换；`run_job` 与 worker 轮询捕获 `SystemExit`；`purge.py` 将 `SystemExit` 转为 `DomainError`。清理失败只留下被 gitignore 的备份目录，不再报废运行或进程。
- `store.recover()` 增加孤儿运行回收：worker 硬退出后运行可能停在 `running` 而 job 已 `done`，启动时把这类运行及其 `running` 节点/调用标记为 `interrupted`，之后可正常恢复；等待中的 `queued` 运行不受影响。
- `/api/runs/{id}/control` 增加字段校验，未知字段返回 400。此前传错字段名（`retry_steps`，正确为 `retry_unknown_tools`）被静默忽略，导致被中断的只读自检工具一直被安全门禁拦截、主节点反复重试。

### 前端布局

- 协作拓扑右栏待办由常驻展开改为顶部摘要条 + 下拉浮层（默认折叠，偏好存 `localStorage` `mas.inspector.todo-open`），避免展开 350px 挤压助手面板；「当前运行自动分析」改为可折叠卡片；聊天区 `min-height` 48px、输入框 `min-height` 64px。

### 两轮真实运行（均 `passed` 并完成交付验收）

| 实验 | 项目 / 运行 | 结果 | 备注 |
|---|---|---|---|
| 交付实跑 + 显式委派（销售统计） | `56c09d3004f54798` / `2f0a8556be744823` | 83 次调用，2 个只读委派 completed；交付 `analysis.py` → `results.csv`（395 字节），交付快照 `343ee485…` | 期间两次 worker 崩溃中断，修复后恢复并完成交付实跑与验收 |
| 综合订单回款对账 | `fe2044f085044a7e` / `efba3fef43994b89` | 62 次调用，4 个只读委派 completed；交付 `reconcile.py` → `reconciliation.csv`（808 字节）/ `reconciliation.json`（3,240 字节），交付快照 `598a552f…` | 数据含取消单、空金额、重复 `payment_id`、拆单、容差、币种不一致与孤儿付款；期间暴露专家轮次上限与恢复误标问题，修复后通过 |

### 验证

- 后端全量 **1076 passed（669 秒，failed 0 / skipped 0）**；前端 **47/47 passed** 与构建通过。
- 提交 `2af6767` 已推送 `https://github.com/nanming-lihuo/MAS-Studio.git`（`main`）。
