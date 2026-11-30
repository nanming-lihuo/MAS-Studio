# MAS Studio

MAS Studio 是一个在自己电脑上运行的多智能体开发工作台。你给出需求或导入现有代码，领航提出分工。确认后，平台按顺序完成代码修改、评审和测试。项目要求 CSV、图表或报告时，还可以在代码验收后运行交付脚本并归档实际生成的文件。

**适用环境**：单用户 Windows。已验证小型 Python 项目、局部 Bug 修复和小规模实验。语言工具链及其他环境的验证范围见[执行验收](docs/platform-validation.md#验证范围)。

## 启动

在含有 `backend/` 和 `frontend/` 的仓库根目录打开 PowerShell。已验证的开发环境为 Python 3.10.20、Node.js 22.14.0 和 npm 10.9.2。先激活你要使用的 Python 环境，再执行：

```powershell
python -m pip install -r backend/requirements.txt
Push-Location frontend
npm ci
npm run build
Pop-Location

Set-Location backend
python -m uvicorn mas.api:app --host 127.0.0.1 --port 8877
```

打开 [MAS Studio 本地工作台](http://127.0.0.1:8877)。在「设置 → 模型服务」填写供应商协议、地址、API Key 和模型 ID，保存后做连接测试，并选定默认供应商。[模型与预算设置](docs/model-settings.md)

新项目默认「按任务规划」。领航根据成果、依赖和验收设计拓扑，适用于资料报告、数据分析、算法实验和软件项目。需要固定工程阶段时，可在项目设置中选择工程预设。已确认的拓扑变动后需要重新确认。

保持服务进程运行即可在关掉网页后继续执行。默认数据目录是仓库下的 `data/`；可以在启动前设置 `MAS_DATA_DIR`。开发前端时，在 `frontend/` 下运行 `npm run dev`，保留后端 8877 端口提供 API。

## 第一次使用

| 你想做什么 | 在工作台怎么选 |
| --- | --- |
| 从零做一个小工具 | 「新建项目」→ 选「轻量」。写出输入、输出和至少一个验收样例。 |
| 修已有代码的 Bug | 「新建项目」时填写源项目目录，选「小修复」。平台使用源码副本。 |
| 改公共接口、数据库或多个模块 | 根据交接需要选「轻量」或「完整」，并在「需求与资料」写明现有契约和约束。 |
| 还需要生成数据、图片或报告 | 在「需求与资料」选择「必须实跑并校验成果」，填运行入口和每个必交文件，或请领航提出配置再确认。 |

默认执行方式是「隔离执行」，需要 Docker 和对应语言镜像。运行自己信任的本地项目时，也可显式选「可信本地执行」，脚本会以当前用户权限运行。

进入「协作拓扑」，点击「领航设计拓扑」。检查分工后应用方案、确认拓扑，再点击「开始运行」。小修复的默认分工是**定位并修复 → 独立评审和回归验证并行**。可在方案里继续向领航反馈。

**建议先走一遍[文本统计器示例](docs/workflow.md)**。它从导入一份已有源码开始，展示短测、正式 CSV 和实际界面。

## 怎么判断跑完了

| 界面上看到的状态 | 现在可以确认什么 |
| --- | --- |
| 节点「已完成」 | 该节点结束。其他节点和整次交付仍看运行状态。 |
| 「代码验收通过 · 实跑成果待交付」 | 评审和测试已经通过，正式脚本还需要调度或补跑。 |
| 「验收通过 · 已交付」 | 已满足本次配置的验收条件。要求实跑的任务需同时通过成果检查。 |

从运行栏的「查看运行总报告」看整体结果，在「文档与代码」的报告中心查看日志和文件。停在某一步时，先用「查看运行诊断」定位失败原因。可恢复的运行通常沿用已保存的代码、草稿和用量。[状态与恢复操作](docs/workflow.md#遇到中断从哪一步继续)

## 文档和源码

| 想找什么 | 入口 |
| --- | --- |
| 照着操作、看截图 | [文本统计器示例与完整流程](docs/workflow.md) |
| 正式参数、短测、批次和输出校验 | [执行验收](docs/platform-validation.md) |
| 模型怎么继承，Token 和轮次怎么设 | [模型和预算](docs/model-settings.md) |
| 运行如何保存、如何返工 | [平台架构](docs/architecture.md) |
| 支持哪些功能，还有什么待验证 | [能力清单](docs/requirements.md)、[路线图](docs/roadmap.md) |
| 后端与前端源码 | `backend/mas/`、`frontend/src/` |
| 自动测试 | `backend/tests/`、`frontend/tests/` |

## 开发检查和本机数据

从仓库根目录运行后端与前端检查：

```powershell
Push-Location backend
python -m pytest tests -q
Pop-Location

Push-Location frontend
npm test
npm run build
Pop-Location
```

[浏览器回归命令](docs/platform-validation.md#运行平台自己的测试)说明了 Edge 和 Playwright 的用法。开发或发布源码时，项目运行数据、供应商配置和日志留在本机。导出、备份和文件位置见[平台架构](docs/architecture.md#文件和备份)。

## 许可

MAS Studio 的原创源码和文档采用 [PolyForm Noncommercial 1.0.0](LICENSE)。分发时请保留许可和 [NOTICE](NOTICE) 中的署名声明。超出许可范围的商业使用须另行取得著作权人授权。第三方依赖和素材适用各自的许可。
