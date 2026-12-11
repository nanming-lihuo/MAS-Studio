# 交接：v2 气温报告全链交付与协调节点落地（2026-12-07 23:35）

> **历史交接（2026-12-07）。** “当前唯一有效断点”仅指当时；此后已有 12-09/12-11 的按需调用与活动区工作。当前状态见[当前状态](current-status.md)，历史索引见[历史记录](history.md)。

本页当时是唯一有效断点。此前 `handoff-2026-12-06-resume.md`、`handoff-2026-12-07-weather-word.md` 描述的中断已完成闭环，仅作历史证据保留；当前状态见[当前状态](current-status.md)。

## 一、结论

运行 `5047a5cbdfc546be`（项目 `84c054ef32c64fd7`，v1 项目 `9180bdc66a294d40` 下的正确 v2 开发链）状态为 **`passed`**。平台自己完成报告、生成 Word、独立审阅、校验、归档与下载入口，没有外部生成 Word 顶替。

## 二、唯一最终交付

| 项 | 值 |
|---|---|
| 文件 | `气温预测课程设计报告-v2.docx` |
| 字节 | 892,754 |
| SHA-256 | `c334ac7e73a70c0d0f90bf9a572829d2f08ec88943b11cfc9ca186f61c06d1ef` |
| 归档路径 | `runs/5047a5cbdfc546be/artifacts/ffc67d0e5e614273/attempt-5/outputs/气温预测课程设计报告-v2.docx` |
| 校验 | `delivery_check.passed=true`，DOCX 包检查通过，`download=true`，`outputs` 仅 1 项 |
| 下载 | `GET /api/projects/84c054ef32c64fd7/delivery-file?path=<归档路径>`（实测 200，字节与哈希一致） |
| 复审绑定 | `artifact_version` = `artifact_targets.version` = `review_version` = `9b87473ae9c7fa13222eecefb7ea679fe3f6b320fc757437a479eda254aa857f` |
| 版本快照 | `47cf89f3a4c74093`（`versions/run-5047a5cbdfc546be`） |

Word 内含 4 张历史图；第 6 节原错句「Base-MLP 和 Res-MLP 在验证集与测试集的排序略有交换」已不存在，替换为「均保持 Base-MLP 略优」，其余数值、章节与图题未改。

## 三、版本归属

- v1：`9180bdc66a294d40`（`status=ready`）。
- 正确 v2：`84c054ef32c64fd7`（`replaces_revision=98c9ab8bef724587`，挂在 v1 开发链下）。
- 旧独立 v2：`fe09e2dfe0bf4367` 已在回收站（`deleted_at=2026-12-07T11:58:52Z`），历史保留。
- 旧开发版本：`98c9ab8bef724587` 保留。

## 四、协调节点（增广节点）现状

已实现、已部署、已在真实运行触发，不是设计稿。

| 触发 | 含义 | 真实运行是否触发 |
|---|---|---|
| `stalled_reads` | 阅读回执停滞、无进展 | 是（作者节点、修订节点、复审节点均出现） |
| `unread_historical_evidence` | 历史归档/冻结源码未读即提交 | 是 |
| `unread_artifacts` | 本轮 Word/Markdown 未读即给判决 | 是 |
| `format_exhausted` | 输出格式反复失败 | 是（并调用了角色池中的只读专家） |
| `unread_project_evidence` | 节点说「请用户补充」但证据已挂载 | **否，仅专项测试覆盖** |

每次 `coordination.handoff` 记录接手节点、证据清单与版本、完成条件、剩余预算、失败指纹；`coordination.result` 记录接手结果（本轮最终为 `pass`）。按运行/节点/版本/指纹去重；权限、付费、业务取舍仍走人工待确认，协调不能改产品或放宽验收。运行交付后，未启动的只读专家节点由 `coordination.close_stale()` 收口为 `interrupted`（本轮事件 69952）。

## 五、本轮平台修复

1. `engine.py`：会话图像跨 Worker 恢复支持任意已授权 ref（含 `historical-output:`、`artifact:` 的 `:page:N`），并区分未授权 / 原件变更 / 渲染字节变化三种拒绝。
2. `providers.py`：HTTP 4xx 明确拒绝且零输出零用量时释放预留（此前 429 被全额记入 74,135 Token）；推理段 ` thinking…</think>` 与未闭合 `<tool_call>` 前缀在供应商层归一化（原始输出仍留调用记录）；终态对象「多一个右括号」的窄恢复。
3. `coordination.py` / `engine.py`：`unread_project_evidence` 自动接回；运行交付后收口未启动专家节点。
4. `store.py`：WAL 模式下 `BEGIN IMMEDIATE`/写事务的瞬时 `SQLITE_READONLY` 有界重试（4 次、退避 10–40ms），仅对该错误生效；进程内写事务串行化。

## 六、验证口径

- 专项：图像恢复 4、429 结算 6、协调接回 7、推理信封 12、括号恢复 8、WAL 重试 6 项通过。
- 定向回归：369 项（core/clarifications/api/node_sessions/coordination/artifact_reviews/store）通过。
- 收口全量回归：**850 项全部通过（744.88 秒，0 失败）**。此前在 843 项口径下偶发的 `test_clarifications.py::test_concurrent_retries_create_one_question` 与 `test_core.py::test_hard_worker_exit_preserves_only_committed_batches[child_running]` 已由 WAL 只读重试修复，本轮全量中稳定通过。
- 真实交付：以上第二节的下载响应与哈希为实际执行结果，不是模拟供应商夹具。

## 七、备份与部署

一致性备份均带 `receipt.json`、`PRAGMA integrity_check=ok`：
`before-historical-image-recovery-20261207-211919`、`before-teleai-switch-20261207-213006`、`before-budget-amendment-*`、`before-unread-evidence-coordination-20261207-221231`、`before-reasoning-envelope-20261207-222431`、`before-step-budget-raise-20261207-223551`、`before-store-retry-and-stale-close-20261207-233225`。每次代码变更均先确认无活动运行，再用 `scripts/manage.py stop/start` 部署。

## 八、遗留与未核验

1. `unread_project_evidence` 只有专项测试证据，真实运行未复现；需要时另造受控场景。
2. 预算目前为「不设上限」（`max_calls`/`max_tokens` 为 `null`），操作步数上限已提高（`max_node_steps=60`、`max_resource_rounds=60`、`max_node_checks=6`、`max_rounds=4`）；验收门禁未放宽。若要恢复限额，走 `POST /api/runs/{id}/budget`。
3. 所有改动仍未提交 git；工作树含新增 `coordination.py`、`word_reports.py`、`delivery_references.py` 与 6 个新测试文件。
4. M2 另外两项收尾证据（真实模型遇错误测试的有据纠正；上游回答错误/未知时的返工核查）仍未在真实任务验收，不能据本次交付写成 M2 全部完成。
5. 路线图/里程碑只同步了状态，未重写各里程碑的验收标准；「本期退出证据」仍是建议表。

## 九、复核步骤

```bash
cd E:/Gdesigner/mas-platform
# 交付证据
python -c "import sqlite3,json;c=sqlite3.connect('file:data/studio.sqlite3?mode=ro',uri=True);d=json.loads(c.execute('select data from objects where id=?',('5047a5cbdfc546be',)).fetchone()[0]);print(d['status'],d['delivery_check'])"
# 下载入口（需本机运行平台）
curl -s -o /tmp/v2.docx "http://127.0.0.1:8877/api/projects/84c054ef32c64fd7/delivery-file?path=runs/5047a5cbdfc546be/artifacts/ffc67d0e5e614273/attempt-5/outputs/气温预测课程设计报告-v2.docx"
sha256sum /tmp/v2.docx
```
