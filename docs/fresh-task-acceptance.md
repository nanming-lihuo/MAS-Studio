# 优化后的全新任务验收

> **历史验收记录（2026-12-01 起）。** 各次尝试的成败按原文保留；当前状态见[当前状态](current-status.md)，索引见[历史记录](history.md)。

下述梯度下降验收使用新建项目，经平台 API 规划、确认、执行、评审、回归和正式实跑；外部维护过程不代写生成代码。该任务中修改平台才能继续的尝试记为失败，修改后另建项目重测。正式 PNG 案例另按原运行的连续记录核对。

## 2026-12-03：正式 PNG 原运行的后续交付

项目 `19a4277d212c4a24`、运行 `b95b1230761e4e35` 曾在首轮评审要求返工后触及调用预算，下面保留了当时的失败记录。后续沿**同一个运行 ID**完成 `fix_2`、`review_r2=pass` 和 `retest_2`（4 条真实测试通过），再由平台正式入口 `run.py` 实跑，退出码 0。当前运行状态为 `passed`，交付检查 `passed=true`、`missing=[]`；候选版本 `b507fc50def48e435db0bd5441275e651b968f92ea4982351b9859acb40d4dc5` 与交付检查版本相同，归档版本 ID 为 `run-b95b1230761e4e35`。

三项正式产物保存在该项目的 `runs/b95b1230761e4e35/artifacts/3137bf83ee3a4302/attempt-1/outputs/results/`：`data.csv`、`chart.png`、`report.md`。本次额外只读核对了归档文件 SHA-256 与运行记录一致；CSV 的 11 个数据点逐行符合 `x=0..10, y=x²`；PNG 能解码，尺寸 819×509，图上有坐标标签和标题；报告正确区分 11 行数据与含表头 12 行。当前归档源码的 `main()` 将刚写出的 CSV 路径传给 `write_chart()`，该函数调用 `read_csv()` 后绘图，已处理首轮审阅指出的关键缺陷。这些检查针对本任务的确定公式和文件，不能推断任意图表或报告的领域正确性，也不能抹去首次 HTTP 403、格式错误和预算中断。

## 任务与独立核验

纯 Python 标准库梯度下降：目标 `f(x)=x²`，初始值 `x₀=2`，学习率 `0.1`，每步 `x←0.8x`，正式运行 20 步。交付 `results/trace.csv`、`results/convergence.svg`、`results/report.md`。CSV 包含初值行，共 21 行，要求至少 12 位有效数字。`--smoke` 只运行 3 步。

独立脚本从 API 下载正式归档字节，对比交付哈希，逐行按 `xₖ=2×0.8ᵏ`、`f(xₖ)=4×0.64ᵏ` 复算，并检查严格下降。SVG 自动检查限于 XML 与曲线元素，报告自动检查限于非空；图形与报告的领域正确性仍需另外核对，不能把这些结构检查说成完整正确性证明。

执行预算为最多 24 次运行内模型请求、180,000 Token、两轮返工。规划调用独立保存，也必须计入整体成本；不能只报告运行内费用而省去规划失败和重试。

## 首次尝试：规划阶段失败

2026-12-02，新项目 `f69d10451ae84a50`，尚未创建运行、未执行生成代码。

1. 按已有配置使用 SenseNova `glm-5.3`，两次请求返回 HTTP 429，没有产生规划结果；用量未知，不能记为零实际消耗。
2. 在该项目内改用已列出的 `sensenova-6.8-flash-lite`，返回三节点方案，结构校验通过。但测试节点声明根目录 `test_gradient_descent.py`，而执行权限仅允许 `tests/` 或 `src/test/` 下的测试。这暴露了规划校验和实际执行规则不一致。
3. 通过正常规划问答要求修正路径与两轮上限；模型保存输出已包含修正后的图，但多余右花括号导致 HTTP 422，未形成新方案。该模型调用为 `13bb2d9045134b6f`，原始输出保留在平台调用记录。

该尝试不算平台自主完成。项目和本机 `data/fresh-gradient-acceptance.json` 保留，后续不覆盖它来制造成功记录。

## 针对暴露问题的修改

- 拓扑校验提前拒绝测试节点的非法文件归属，并在规划提示中说明实际测试范围。
- 规划端先严格解析；若完整图已经存在但尾部格式异常，恢复完整图并继续校验，记录 `output_recovered`，同时在方案警告中说明。未完成的 JSON 不猜测补写；方案仍需原有确认。
- 验收脚本在最近一次规划失败时禁止启动旧方案，避免把过期的有效校验当成最新方案。

专项覆盖尾部多余内容恢复、截断拒绝、权限范围冲突、错误数值/归档哈希拒绝和旧方案启动阻止。后续真实尝试单独记录如下，不据专项通过宣称端到端成功。

## 后续真实尝试与独立结果

- SenseNova 修复后项目 `c7191fc689804efb`：三节点规划通过。用户随后要求改测 Gemini，此项目保留方案，没有启动执行。
- Gemini 3.5 Flash-Lite 项目 `bf5fd24731dd46b1`，运行 `08c0fbf420ca418a`：平台内部通过，独立复算失败。初版测试要求了原需求没有的收敛阈值，返工改动了学习率，首步从规定的 `1.6` 变成 `1.0`。完整失败回执保存在本机 `data/fresh-gradient-acceptance-gemini-verification-failed.json`。用户要求换 4 时，旧请求已全部发出，不能把该轮称为 Gemini 4 的结果。
- Gemini 4 Hydrogen（low）项目 `67efbf9d78b745db`，运行 `50d870fb5e734fa5`：平台内部通过，独立复算 21 行、归档哈希、严格下降关系均通过。正式 CSV、SVG 和报告共三项。报告中的公式、学习率、步数和终点与 CSV 一致；SVG 的 21 个折线点按其坐标变换复核，并在浏览器渲染后目视检查。

Gemini 4 运行有过供应商空响应、自动回退请求及正常恢复操作，随后通过运行模型配置锁定 Gemini 4 并关闭回退。外部没有改写该轮生成的候选源码、测试或正式成果。它证明这个具体任务在正常恢复操作后完成，不代表无人干预、任意任务可靠或自动审查已解决全部错误。

运行内 13 次模型调用：已知实际用量 56,170 Token，另有 5 次用量未知，保留额度 98,522，账目共 154,692。规划另一次已知用量 4,696 Token，独立连接探测另计。未知额度不是已知实际费用，不能按零计算，也不能与之前失败的 3.5 运行比较后直接宣称成本下降。

独立核验回执为本机 `data/fresh-gradient-acceptance-gemini4-verification.json`。用户追加 PNG 要求后，`scripts/plot_gradient_acceptance.py` 直接读取同一份已核验 CSV，用 Matplotlib 生成 1600×900 补充 PNG，存放于项目 `supplements/gradient-descent/`，附源 CSV 和 PNG 哈希。该 PNG 是补充绘图，不计入原三项正式交付，不重跑算法。

![从独立复算通过的 CSV 生成的补充 PNG](assets/gradient-descent-gemini4.png)

规划格式自审的具体背景和边界见 [JSON 与输出自审](structured-output-review.md)。本次新增的自审反馈是在上述真实任务之后部署，不能用该任务证明它已得到真实验证。固定参数及测试预期的通用机器核查仍未完成，3.5 的失败记录继续保留。

## 新尝试的命令

最新接续证据：将单次输出降到 2,048 后，测试节点完成（4 项通过），独立审阅却为 `changes_requested`：图表未从实际 CSV 读取，报告点数表述不准确。运行随后在 `replan_2` 达到 20 次调用上限，仍未形成正式归档。已知 117,181 Token、未知预留 61,607，合计 178,788；未增加预算。用户要求后续改用 Gemini，已保存原运行 `gemini-4-hydrogen` 的运行模型配置，未启动新调用。

后续接续：原 PNG 运行按用户要求切换 SenseNova，完成实现和独立审阅；测试节点经历 XML/DSML 格式错误后正常恢复，最终停在 `budget_exhausted`。停止时运行内已知 100,325 Token、未知调用预留 41,257，合计 141,582；下一请求预留超过剩余 180,000 上限，未自动追加预算。未完成正式归档，不算验收通过，失败回执为本机 `data/png-formal-acceptance-verification-failed.json`。保留源码草稿、工具记录和失败调用，后续应先减少协议误用和上下文浪费，再考虑恢复，不能用补充图冒充本次正式 PNG。

2026-12-02 正式 PNG 专项：项目 `19a4277d212c4a24`、运行 `b95b1230761e4e35`，要求真实生成 CSV、PNG 及报告，PNG 纳入必交清单。首次 Gemini 4 Hydrogen 调用返回 HTTP 403，运行处于 `waiting_provider`；尚无候选源码和正式 PNG，不能算验收通过。记录位于本机 `data/png-formal-acceptance.json`，供应商恢复后应续接同一运行。部署前后端全量 426 项通过只能证明回归结果，不能代替这项真实验收。

使用固定解释器 `E:/pipInstallingCollection/conda-env-environment/ml_learning/python.exe`，在仓库根目录执行；每次新尝试使用不同记录文件名。

```powershell
& 'E:/pipInstallingCollection/conda-env-environment/ml_learning/python.exe' scripts/fresh_task_acceptance.py prepare --model sensenova-6.8-flash-lite --state-name fresh-gradient-acceptance-v2.json
# 核对方案通过后，再通过原有确认入口启动。
& 'E:/pipInstallingCollection/conda-env-environment/ml_learning/python.exe' scripts/fresh_task_acceptance.py start --state-name fresh-gradient-acceptance-v2.json
& 'E:/pipInstallingCollection/conda-env-environment/ml_learning/python.exe' scripts/fresh_task_acceptance.py status --state-name fresh-gradient-acceptance-v2.json
# 只有实际交付通过后才执行独立核验。
& 'E:/pipInstallingCollection/conda-env-environment/ml_learning/python.exe' scripts/fresh_task_acceptance.py verify --state-name fresh-gradient-acceptance-v2.json
```
