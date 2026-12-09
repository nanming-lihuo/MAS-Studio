# 交接：主模型按需调用架构（on_demand）

日期：2026-12-09。本文记录新增的可选协作架构 `orchestration=on_demand`，与既有「异常协调节点」是两套机制，勿混用。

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

- **不宣称增益**：能力可用，但没有与预编排在质量、成本、恢复率上的对照证据。增益评估按[研究里程碑](milestone-plan.md)的 R0/R1 进行；在拿到可重复对照前，汇报只能写「能力可用」。
- **未做真实任务端到端**：本次为能力实现 + 专项/定向验证，尚未在真实交付任务中触发按需委派完成交付。若要验证真实闭环，需在某个 adaptive 项目选 on_demand 并跑一次完整交付。
- **未做对照实验**：没有「启用/不启用协调」的 A/B 数据。
