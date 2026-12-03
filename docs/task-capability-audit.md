# 节点类型耦合清单与能力改造边界

本清单按当前源码生成比较表达式索引；它是重构审计入口，不表示比较表达式彼此都是独立业务规则。现有冻结、测试保护、只读评审和版本绑定必须保留。

当前索引为 54 个比较点。已新增受限的 `artifact_review` 预设及文档有限复核循环，审阅绑定实际文档版本；尚未开放自定义能力对象、任意命令权限或任意节点循环组合。工程轮次生成已提取为纯函数，旧实例标识保留。

## 能力边界

| 边界 | 现有入口 | 后续拆分方向 |
| --- | --- | --- |
| 工作区写入及草稿 | Runner.model、validate_draft_files、NodeDraft | 显式编辑能力与路径归属；普通实现仍不能修改测试 |
| 真实执行 | Runner.stage、check_development_draft、executors.execute | 配置化执行动作与输出/证据契约，区分测试、实验和导出 |
| 审阅协议 | Runner.model、validate_stage_files、stage | 通用 verdict/issues，审阅文档或数据时不强制代码快照 |
| 候选及证据绑定 | resources、seal、deliver | 代码候选与文档/数据版本分别绑定，不复用旧结论 |
| 有限反馈 | Runner.repair、graph.validate | 保持旧轮次实例，扩展到通用 driver/reviewers |
| 提示词预设 | stage_instruction | kind 保留为兼容预设，能力控制工具与权限 |

## 能力拆分方向（设计目标）


```mermaid
flowchart TD
 A[现有 kind 兼容预设] --> B[待研究的显式能力声明]
 B --> C[编辑与路径权限]
 B --> D[执行与证据契约]
 B --> E[只读审阅]
 B --> F[版本绑定与有限反馈]
```
能力声明尚未开放；不得通过此设计绕过现有权限。

## 通用任务的目标、工具与环境（M4 设计要求，未实现）

领航按任务需要选择节点和工具，不按用户是否懂编程套固定流程。规划至少关联目标、目标设备/工作区、可用工具、允许变更范围及验收方式。PPT 制作使用平台提供的制作/渲染工具，电脑配置使用用户选定设备上的受控执行工具；开发机已有 Python 或 Node 不代表平台已向用户提供这些能力。

成果分为文件与目标状态：PPT 应交付可编辑文件并核对正式文件的渲染；环境配置应验证实际解释器、依赖和样例可用，不能靠安装报告或容器内通过冒充目标电脑已配置。两种验收共享执行来源、版本/状态身份、未知结果核查及有界恢复机制，现有文档审阅不因此自动获得系统修改能力。

### 环境配置的交互与安装位置

用户已明确要求：先检查相关电脑配置，提供有说明和前置条件的方案，由用户选择环境/配置及安装目录；不能把开发依赖默认塞进 C 盘。节点可在这条边界内自主规划，不能以“工作区已建立”推断有整机修改权限。

1. **先检查再给方案**：确认目标设备身份、系统/架构、相关现有环境、权限和目标磁盘可用空间；内存、GPU 等仅在任务相关时检查，不扫描无关私人资料。方案说明复用/隔离安装的区别、版本依据、依赖、预计下载及占用、是否需提权或重启。未知占用明确标注估计，不能伪造精确数字。
2. **用户选择关键条件**：提供有理由的推荐方案和可行替代方案；安装前让用户指定目录，也可确认已保存的明确位置偏好。不能把未答复当作同意，不擅自替用户挑 C 盘。用户不需要逐条确认已选方案内的常规命令。
3. **位置覆盖整个安装过程**：分别记录运行时/软件、项目隔离环境、包缓存、下载文件与临时目录。用户指定非系统盘时，适配器应在工具允许的范围内为该任务设置对应目录；不为了换缓存位置静默修改全局环境变量。系统组件或安装器确实必须写系统盘时，执行前说明例外、范围及预计占用，让用户选择；不承诺完全不写 C 盘。
4. **范围落实到工具**：安装前复核目录解析、剩余空间、已有内容及执行权限；工作区、安装目录和设备身份共同界定允许范围。禁止模型借安装机会清理未知文件、覆盖其他环境或静默更改全局 PATH。系统级改动、提权、重启和范围扩大需明确选择，已有范围内操作自主完成。
5. **记录与恢复**：保存选定方案、授权范围、目录、工具版本及实际变更；已有配置需保留可核查的恢复信息。中断或未知安装结果先检查进程和实际状态，不能盲目重放安装器；清理只针对已确认由本任务产生且可安全移除的内容。后续节点绑定实际设备/环境身份，避免换解释器或重复安装。

验收需覆盖目录选择未完成时不安装、磁盘不足、已有同名目录、仅缓存仍写系统盘、必须写系统盘的例外选择、越界路径、提权需求、中断后状态未知及环境可用性。隔离环境与权限约束在执行器中实现，不能把模型承诺当作保护机制；无法可靠限制的安装器不自动执行。上述为后续能力设计，不意味着当前已有通用远程执行端或自动安装功能。

## 源码比较点索引

| 文件与位置 | 符号 | 比较条件 |
| --- | --- | --- |
| `engine.py:308` | `Runner.run_job` | `n['kind'] == 'implementation'` |
| `engine.py:337` | `Runner.run_job` | `definition['kind'] in {'review', 'tests'}` |
| `engine.py:670` | `Runner.resources` | `definition['kind'] == 'artifact_review'` |
| `engine.py:675` | `Runner.resources` | `state.get('definition', {}).get('kind') in {'review', 'tests', 'artifact_review'}` |
| `engine.py:750` | `Runner.resources` | `definition['kind'] == 'review'` |
| `engine.py:781` | `Runner.model` | `definition['kind'] == 'report'` |
| `engine.py:849` | `Runner.model` | `definition['kind'] in {'implementation', 'tests'}` |
| `engine.py:850` | `Runner.model` | `definition['kind'] in {'implementation', 'tests', 'review'}` |
| `engine.py:926` | `Runner.model` | `definition['kind'] == 'artifact_review'` |
| `engine.py:947` | `Runner.model` | `definition['kind'] in {'document', 'report'}` |
| `engine.py:1208` | `Runner.model.call` | `definition['kind'] == 'review'` |
| `engine.py:1673` | `Runner.model` | `definition['kind'] == 'review'` |
| `engine.py:1716` | `Runner.validate_draft_files` | `kind not in {'implementation', 'tests', 'review'}` |
| `engine.py:1720` | `Runner.validate_draft_files` | `kind == 'implementation'` |
| `engine.py:1722` | `Runner.validate_draft_files` | `kind == 'review'` |
| `engine.py:1747` | `Runner.implementation_checks` | `sum((node['kind'] == 'implementation' for node in self.data()['graph']['nodes'])) == 1` |
| `engine.py:1748` | `Runner.implementation_checks` | `node['kind'] == 'implementation'` |
| `engine.py:1856` | `Runner.check_development_draft` | `current['definition']['kind'] == 'review'` |
| `engine.py:1896` | `Runner.check_development_draft` | `current['definition']['kind'] == 'review'` |
| `engine.py:2197` | `Runner.stage` | `kind == 'artifact_review'` |
| `engine.py:2224` | `Runner.stage` | `kind == 'implementation'` |
| `engine.py:2249` | `Runner.stage` | `kind == 'implementation'` |
| `engine.py:2307` | `Runner.stage` | `kind == 'implementation'` |
| `engine.py:2324` | `Runner.stage` | `kind in {'implementation', 'tests'}` |
| `engine.py:2332` | `Runner.stage` | `kind == 'implementation'` |
| `engine.py:2338` | `Runner.stage` | `kind == 'tests'` |
| `engine.py:2362` | `Runner.stage` | `kind != 'implementation'` |
| `engine.py:2369` | `Runner.stage` | `kind == 'implementation'` |
| `engine.py:2447` | `Runner.stage` | `kind == 'requirements'` |
| `engine.py:2454` | `Runner.stage` | `kind in {'document', 'report'}` |
| `engine.py:2456` | `Runner.stage` | `kind == 'artifact_review'` |
| `engine.py:2459` | `Runner.stage` | `kind == 'review'` |
| `engine.py:2465` | `Runner.stage` | `kind == 'tests'` |
| `engine.py:2540` | `Runner.stage` | `kind in {'review', 'tests', 'artifact_review'}` |
| `engine.py:2681` | `Runner.validate_stage_files` | `definition['kind'] == 'artifact_review'` |
| `engine.py:2689` | `Runner.validate_stage_files` | `kind == 'tests'` |
| `engine.py:2692` | `Runner.validate_stage_files` | `kind == 'implementation'` |
| `engine.py:2701` | `Runner.validate_stage_files` | `kind == 'implementation'` |
| `engine.py:2703` | `Runner.validate_stage_files` | `kind == 'tests'` |
| `engine.py:2720` | `Runner.validate_stage_files` | `kind == 'tests'` |
| `engine.py:2726` | `Runner.validate_stage_files` | `kind not in {'implementation', 'tests'}` |
| `engine.py:2727` | `Runner.validate_stage_files` | `kind == 'review'` |
| `engine.py:2734` | `Runner.validate_stage_files` | `kind == 'requirements'` |
| `engine.py:2741` | `Runner.validate_stage_files` | `kind == 'review'` |
| `engine.py:2755` | `Runner.stage_deletions` | `definition.get('kind') in {'review', 'tests', 'artifact_review'}` |
| `engine.py:2869` | `Runner.repair` | `r['data']['definition']['kind'] == 'review'` |
| `engine.py:2875` | `Runner.repair` | `r['data']['definition']['kind'] == 'tests'` |
| `engine.py:3086` | `Runner.repair` | `r['data']['definition']['kind'] == 'implementation'` |
| `engine.py:3271` | `Runner.correct_tests` | `node['kind'] == 'review'` |
| `prompts.py:28` | `stage_instruction` | `kind == 'artifact_review'` |
| `prompts.py:30` | `stage_instruction` | `kind == 'implementation'` |
| `prompts.py:32` | `stage_instruction` | `kind == 'review'` |
| `prompts.py:36` | `stage_instruction` | `kind == 'tests'` |
| `prompts.py:50` | `stage_instruction` | `kind == 'architecture'` |

## 实施约束

先为旧行为建立回归，再提取循环展开逻辑；不在同一个修改中同时重写循环和权限。新字段用兼容默认值，不要求旧运行迁移后才能读取。

不把问题数连续两轮不变直接等同于无进展：优化任务的数值指标可能改善，而问题项数不变。收敛保护应结合候选内容、失败签名和新验证证据，仍保留最大轮次/预算边界。
