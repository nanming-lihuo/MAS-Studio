# MAS Studio 交接 · 气温报告 v2 与按需协调

> **历史交接（2026-12-07，当日中断记录）。** 该运行随后已由[v2 全链交付交接](handoff-2026-12-07-v2-delivered.md)闭环；当前状态见[当前状态](current-status.md)。

**2026-12-07 停在同一正式运行的报告编写节点。新 v2 已正确挂在 v1 下，尚无 v2 最终 Word。下一步先离线修复历史图片跨尝试恢复，再续跑原编号。** 用户最新要求先写好交接。交接时队列 125 项全部为 done。

## 项目、运行与额度

| 对象 | 归属与状态 |
| --- | --- |
| v1 项目 `9180bdc66a294d40`，运行 `42e26f0b30724a91` | 正式交付，冻结候选 `137c0c2185ff94f9c5e0a46aaf9713efa7d195790a33e7c41bcf01d0a757466d`。本次复核 8 个冻结文件、指标 JSON、4 张 PNG 和原 Word。 |
| 新 v2 项目 `84c054ef32c64fd7`，运行 `5047a5cbdfc546be` | 父项目是上述 v1，开发编号 2，运行状态 failed，尚无交付快照。作者节点 `8634fe7fecd445be` 尝试 2 失败。独立审阅节点 `1452ad3485114094` 仍为 pending，尝试 0。 |
| 独立报告项目 `fe09e2dfe0bf4367`，运行 `42e7a4f6dcac437e` | 已通过项目回收站接口软删除，文件与运行保留。该项目只有 Markdown 交付。 |
| 旧开发版本 `98c9ab8bef724587` | 仍在开发版本回收站。替代版本通过 `replaces_revision` 与它关联。相同编号只允许一个活动版本。 |

**用户已明确授权同一运行累计最多 30 次调用，Token 总上限保留 300,000。** 已通过预算接口生效，资料读取轮次上限为 24。当前累计 15 次、189,185 Token，剩余 15 次和 110,815 Token。供应商请求会先按上下文、图像和输出预留，剩余账面额度不保证足够发出任意长度的请求。第二次尝试未新增供应商调用。未获授权提高 Token 总上限。

## 从运行记录定位当前故障

1. 原拓扑为报告作者、独立审阅者和最多两轮的文档修订循环。运行从已签名的 `historical_delivery` 绑定同族 v1 的正式交付。新 v2 没有配置实验执行入口，保留了 v1 的冻结源码，实际记录中没有实验训练、交付实跑或继承代码基线测试节点。
2. 作者首次尝试已读取指标、旧 Word、多个冻结源文件，并查看 3 张历史原图。记录包含分段读取，不能声称每个文件已全文审阅。会话压缩后作者重复读取资料，达到当时 12 轮资料上限，未提交报告正文。事件 68005 对应首次节点停止。
3. 阅读进度修复上线并按用户授权调额后，同一作者接回。协调记录 `stalled_reads` 指向仅余的 `historical-output:results/radar_comparison.png` 与 `historical-source:tests/test_data_source_truth_gate.py`，指纹 `2772d3d00512b8a327c99312081ba34026084e447b309ab448c437061e65c7d5`。这是真实协调触发；结果为 failed。
4. 第二次尝试在组装旧会话图像时抛出 **“会话图像证据已缺失，无法沿用”**。事件 68013 是本地纠错，68016 是节点失败，68017 是协调接手结果。错误发生在供应商调用之前。v1 归档哈希已经核对，当前异常不能作为原件丢失的证据。

### 下一位接手者的最短修复路径

- 先读仓库 `AGENTS.md`，再查 `backend/mas/engine.py` 中 `会话图像证据已缺失` 附近的图像恢复分支（交接时约第 1254 行）。资源注册见 `delivery_references.add_to_resources` 和 `Resources.view_document`。新 Worker 的页图缓存为空；恢复代码只识别 `doc:…:page:N` 和 `reply:…:page:N`，本次会话保存的是 `historical-output:results/...png:page:1`。同样检查本次产物的 `artifact:…:page:N`。
- 在临时库添加“读授权历史 PNG、丢失进程缓存、重建 Runner、续原会话”的用例。重建时从当前授权的 `resources.visual_sources` 按完整 ref 查找，重新校验来源 SHA-256、页号和重渲染图像 SHA-256。覆盖原件变更和引用未授权两种拒绝情况。既有上传文档恢复与篡改保护用例在 `backend/tests/test_node_sessions.py`。保留历史会话、图片哈希和失败记录。
- 可用正式库的一致性副本复现原节点的会话投影，把供应商调用替换为本地捕获，检查恢复后确实能到达调用边界、原件哈希正确、协调提示只剩两项。核对请求中图片数量和估算预留，避免已有图片被不必要地重复发送。副本里的项目路径可能仍指向生产文件，凡需写入运行目录，先在临时目录隔离项目文件与路径。
- 专项通过后，复核运行、助手、模型请求和队列均无活动，重新备份当前数据库及产物。使用 `scripts/manage.py stop`、`start` 管理本安装，通过正式恢复接口续跑 `5047a5cbdfc546be`。启动新运行、重新分支或重跑临时启动脚本均无必要。第三次尝试能否完成、剩余额度是否充足仍未验证。
- 最终验收应同时查作者的目标读取记录、实际生成的 Word、独立审阅判决及其绑定版本、归档字节数/SHA-256，以及项目交付页的下载响应。对照 v1 的指标与切分、四张图，渲染下载件逐页检查。唯一预期最终件为 **气温预测课程设计报告-v2.docx**。由平台作者完成，不能用维护端生成的 Word 替代。

## 已实现和验证的范围

- `backend/mas/coordination.py`、`engine.py` 与 `graph.py` 接入确认拓扑旁的文档异常协调。正常报告不会额外调用专家。缺读版本、反复格式失败、Word 正文路径不符、明确提出的归属争议有各自的触发依据。处置记录绑定运行、节点、证据版本、指纹、剩余预算和接手结果。同一会话接回。配置的文档专家仅可返回意见，不能执行工具或写文件。当前接入的是文档生产与审阅；其他阶段已有的测试争议配对复验继续走原机制。
- `word_reports.py` 在平台内把节点正文转为含表格、历史原图的 Word，归档候选字节。独立审阅必须读取当前目标。Word 核对提取正文与原包两个哈希；通过后发布唯一 Word 下载记录。项目页按当前交付快照选取最终下载。真实新 v2 尚未走到这一步。
- 本地四组后端回归 **801 项通过**（227、246、134、194）。其中模型使用夹具。随后为真实读取停滞补充阅读进度恢复，最后一批 **7 项协调专项通过**；此增量之后没有重跑整套 801 项。前端 12 项通过，类型检查和隔离构建通过。隔离场景实际生成、读取和归档 Word，且验证了未读时拒绝、原作者接回、专家无写权限，以及文档拓扑跳过继承基线测试。历史图像跨 Worker 恢复仍是未通过的真实场景。
- 正式服务已部署至本机 `http://127.0.0.1:8877`，最后启动时 API PID 为 27936。版本变更前的一致性备份为 `E:/Gdesigner/mas-studio-backups/coordination-20261207-195512`，含数据库完整性校验、文件副本、v1 哈希回执及前端。首次运行停下后的备份为 `E:/Gdesigner/mas-studio-backups/coordination-reading-20261207-200351`，含当时的数据库、项目与附件。后一个备份早于调额与第二次尝试，恢复工作应以当前正式记录为准。

## 接手环境

工作目录 `E:/Gdesigner/mas-platform`。按仓库要求用 `E:/pipInstallingCollection/conda-env-environment/ml_learning/python.exe`，PowerShell 中将 `PYTHONPATH` 设为当前仓库的 `backend`。例如：

```powershell
$env:PYTHONPATH = (Resolve-Path backend)
& 'E:/pipInstallingCollection/conda-env-environment/ml_learning/python.exe' -m pytest backend/tests/test_document_coordination.py backend/tests/test_node_sessions.py -q
```

工作树保留未提交修改。本轮接手前已有 `api.py`、`engine.py`、`prompts.py`、`providers.py`、`resources.py`、`resume.py`、多份测试与旧交接文档的修改，另有未跟踪的 `delivery_references.py`。本轮修改叠加在其上，新增的 `coordination.py`、`word_reports.py`、`test_document_coordination.py` 尚未提交。不要整体回滚或清理未跟踪文件。所有线上状态变更均应走正常本机会话、CSRF 和正式 API。
