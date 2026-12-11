# MAS Studio 文档导航

[返回 README](../README.md)

> 先读[当前状态](current-status.md)。带日期的交接、事故和验收文档是历史证据，当前能力与未完成项以状态页为准；历史索引见[历史归档](history.md)。

| 阅读目的 | 文档 |
|---|---|
| **当前状态** | [当前状态与未完成项](current-status.md) · [历史归档](history.md) |
| **进度与规划** | [统一里程碑与执行顺序](milestone-plan.md) · [演进路线图](roadmap.md) · [实施台账（历史）](agent-guide-progress.md) |
| 快速上手 | [操作示例](workflow.md) · [项目版本与运行上限](controller.md) · [模型与预算](model-settings.md) · [交付验收配置](platform-validation.md) |
| 理解系统 | [系统架构与运行原理（当前实现）](system-overview.md) · [架构设计规范](architecture.md) · [能力矩阵](requirements.md) · [通用反馈设计](general-feedback-design.md) |
| 协作与审阅能力 | [文档产物审阅](artifact-review.md) · [下游向上游澄清](upstream-clarification.md) · [测试冲突处理](test-conflict-routing.md) · [结构化输出复核](structured-output-review.md) · [角色知识与技能](role-knowledge.md) |
| 按需委派 | [交接记录、恢复预算与实时活动区](handoff-2026-12-09-on-demand-orchestration.md) |
| 维护与排障 | [恢复事务](runtime-recovery-notes.md) · [存储升级](storage-upgrades.md) · [文件保留](file-retention.md) · [前端加载性能](frontend-performance.md) · [节点能力审计](task-capability-audit.md) |
| 演示与验收 | [验收演示手册（2026-12-15）](demo-runbook-2026-12-15.md) |
| 真实证据 | [最优化案例](optimization-case-study.md) · [全新任务验收](fresh-task-acceptance.md) · [首版验收记录（历史）](acceptance.md) · [Token 用量核查](iteration-cost-audit.md) |
| 可靠性边界 | [可靠性与验收边界](reliability-status.md) |

架构示意图使用 SVG，流程图使用 Mermaid。蓝色用于中心治理，绿色用于智能体协作；图中角色和节点数量仅为示例。研究方案与现有功能分别标注，历史记录不作为最新验收证据。

## 文档维护约定

- 当前状态只写一页：能力、未完成项和验证口径更新到[当前状态](current-status.md)。
- 功能变化在对应主题文档更新，并在最新交接文档追加日期小节；不改写旧证据。
- 已被取代的计划和阶段汇报移入[历史归档](history.md)，主导航不再作为当前入口。
