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
