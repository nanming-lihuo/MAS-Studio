# MAS Studio · 通用多智能体成果工场

MAS Studio 是一个在本地运行的**通用多智能体成果生产工场（Universal Multi-Agent Outcome Platform）**。

它的核心理念是**「输入需求，输出经过真实检验的成果物」**。它绝不仅局限于编写代码，而是面向所有需要多角色协作、严密验证和真实产出的复合任务：
- **算法实验与数值计算**：基准函数寻优、超参搜索、多轮实验、原始数据（CSV）记录与收敛图表绘制；
- **数据分析与专业报表**：数据清洗、统计指标计算、图表渲染与数据真实性自验；
- **学术研究与文档复现**：直接解析 PDF 原页、公式提取、原著比对与复现实验报告；
- **软件研发与故障自愈**：从需求契约、增量编码、独立评审到真实自动化测试。

流程及运行记录保存在本机，模型调用使用你配置的 API（Chat / Responses / Anthropic Messages / Gemini）。选中的需求、资料和源码片段会发送给所选模型服务；无需安装额外的外部编码 CLI。

项目参考资料支持现有的 PDF、DOCX、PPTX、Markdown、文本及代码文件，也可导入 PNG、JPEG、WebP 图片。图片原件保留，可预览和下载；智能体可按需查看原图，手动触发的图片描述会生成 Markdown 并消耗模型额度。图片索引不代替图表原件或自动 OCR。

**当前边界**：通用任务支持仍在完善。课程 PPT 的正式制作/渲染、目标电脑上的受控环境安装及状态验收尚未实现；开发环境所需的 Python/Node 不等于平台已携带这些任务工具。环境配置的设计要求包括先提供方案/前置条件，再由用户选择配置与安装目录，缓存和临时文件也不默认堆入 C 盘。详见 [能力矩阵](docs/requirements.md) 和 [路线图](docs/roadmap.md)。

---

## 平台工作原则

- **成果先于过程**：要求实跑时，真实入口和成果校验是交付门槛；文件存在、格式正确或单元测试通过都不能单独证明领域结果正确。
- **按任务组织协作**：流程由目标、资料、工具、授权和验收方式决定；简单任务不强制套用软件开发全流程。
- **有限且可追溯**：返工受轮次、预算和权限边界约束；候选、运行证据和正式产物保持版本关联，无法核实的结果不会当作通过。

本机运行链路见[系统概览](docs/system-overview.md)，操作示例见[执行与交付流程](docs/workflow.md)，验收边界见[可靠性说明](docs/reliability-status.md)。

## 本地部署教程

支持从源码在 **Windows、Linux 和 macOS** 上部署。先准备 **Git、Python 3.12、Node.js 24（含 npm，与 CI 一致）**，并确保能下载 Python 和 npm 依赖。浏览器界面可以先启动，不需要模型 Key；实际调用模型时再配置。

在 GitHub 仓库页面点 **Code → HTTPS**，复制地址，用 `git clone <复制的仓库地址>` 克隆，然后进入克隆目录。以下命令都在**仓库根目录**（能看到 `backend/`、`frontend/` 和 `scripts/`）运行。任选与你系统对应的一组；如果某一步报错，先解决再执行下一步。

### Windows（PowerShell）

```powershell
$projectPython = if (Test-Path 'E:/pipInstallingCollection/conda-env-environment/ml_learning/python.exe') {
    'E:/pipInstallingCollection/conda-env-environment/ml_learning/python.exe'
} else {
    py -3.12 -c "import sys; print(sys.executable)"
}
$env:MAS_PYTHON = $projectPython
& $projectPython --version
node --version
npm --version

& $projectPython -m pip install -r backend/requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
& $projectPython scripts/manage.py start
```

如果未安装 `py` 启动器，把 `$projectPython` 直接设为本机 Python 3.12 的 `python.exe` 完整路径，再从设置 `MAS_PYTHON` 的一行继续。上述 `E:/...` 仅用于已有该环境的维护机，不是新安装必须创建的目录。

### Linux / macOS（终端）

```bash
PYTHON_BIN="$(python3.12 -c 'import sys; print(sys.executable)')"
export MAS_PYTHON="$PYTHON_BIN"
"$PYTHON_BIN" --version
node --version
npm --version

"$PYTHON_BIN" -m pip install -r backend/requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
"$PYTHON_BIN" scripts/manage.py start
```

如果已有 Python 3.12 环境，但命令名不是 `python3.12`，把第一行换成 `PYTHON_BIN=/你的解释器完整路径`。如果系统 Python 不允许用 pip 安装软件包（例如报 `externally-managed-environment`），请选用一个允许安装依赖的 Python 3.12 环境，不要强制修改系统 Python。

### 验证启动与配置模型

1. 看到 `MAS Studio ready` 后，在本机浏览器打开 **[http://127.0.0.1:8877](http://127.0.0.1:8877)**。如果显示 `already running`，说明该端口已有 MAS Studio 在响应，不代表这次启动了新克隆的代码。也可打开 [健康检查](http://127.0.0.1:8877/api/health) 查看 API 是否返回 JSON。
2. 在「设置 → 模型服务」填写服务地址、模型 ID 和 Key，保存并测试连接。**测试连接会发起真实模型请求，可能计费。** 不要把 Key 写进仓库。[模型配置说明](docs/model-settings.md)
3. API 默认只监听本机 `127.0.0.1`，并直接提供构建好的前端；无需另起前端开发服务器。Docker、Java、数据库等只在具体任务需要时另行配置；「在资源管理器中显示」和 PowerPoint COM 预览仅 Windows 可用。

### 停止、更新与排障

- **停止**：在仓库根目录，用启动时同一个终端和环境执行 `& $projectPython scripts/manage.py stop`（Windows）或 `"$PYTHON_BIN" scripts/manage.py stop`（Linux/macOS）。更新前先确认无活动任务并停止本安装；拉取新代码后重新安装依赖、构建前端并启动。
- **端口或数据位置**：默认端口为 `8877`，数据目录为仓库内的 `data/`。端口被占用或需要隔离不同安装时，启动前设置 `MAS_PORT`、`MAS_DATA_DIR`，停止时保持同一组值，浏览器地址也改为对应端口。不要停止其他安装。凭据在 Windows 使用 DPAPI，在 Linux/macOS 使用数据目录下的本地 Fernet 密钥；不要提交凭据或密钥。
- **启动失败**：先检查 `frontend/dist/index.html` 是否生成，再查看数据目录下的 `api.log`；确认安装依赖与启动用的是同一 Python。若浏览器能打开但模型连接失败，应检查供应商地址、模型 ID 和 Key，而不是重新部署平台。

[GitHub Actions 配置](.github/workflows/checks.yml)覆盖 Windows、Ubuntu、macOS 的后端测试、前端构建与单测；它不是每种机器上从零部署或第三方服务联调的验收。

---

## 从哪里开始

- **修复源码并交付成果**：按[操作示例](docs/workflow.md)建立项目，配置实际入口和必交产物。
- **配置正式运行与校验**：参考[交付验收配置](docs/platform-validation.md)，分别核对回归、实跑和领域结果。
- **编写并审阅文档**：查看[文档产物审阅](docs/artifact-review.md)，不需要强制套用代码测试流程。
- **项目版本与模型预算**：分别参考[领航与运行上限](docs/controller.md)和[模型设置](docs/model-settings.md)。

## 交付边界

节点完成、代码测试通过、正式入口运行及领域复核是不同层次的证据。对要求实跑的任务，必须按配置真实运行并校验成果；文件存在或格式正确不证明内容真实、数值正确或结论可靠。当前实现状态见[当前状态](docs/current-status.md)，完整验收口径见[可靠性说明](docs/reliability-status.md)。

## 真实交付案例

仓库记录了外部 GPT 协助调控与平台修复过程中完成的 100 维最优化实验（3,000 组、30,000,000 次求值、13 项成果）及其独立复核。它不是平台自主端到端验收，也不证明任意任务可靠。完整成果、图表、方法与边界见[真实实验案例](docs/optimization-case-study.md)；其他真实任务的成功与失败记录见[全新任务验收](docs/fresh-task-acceptance.md)。

## 文档入口

- [文档导航](docs/index.md)：按用户任务、开发维护、设计和历史证据分类的完整目录。
- [当前状态](docs/current-status.md)：唯一的当前能力、未完成项、停止决定与验证口径。
- [系统概览](docs/system-overview.md)：当前实现、运行链路、数据位置和执行边界。
- [可靠性说明](docs/reliability-status.md)：测试、实跑、领域复核等证据各自能说明什么。

---

## 开发与自测

在仓库根目录运行质量保障检查。开发阶段优先运行与改动相关的测试；全量检查按[项目约定](AGENTS.md)和当前工作安排执行：

```powershell
$projectPython = "E:/pipInstallingCollection/conda-env-environment/ml_learning/python.exe"

# 安装开发依赖
& $projectPython -m pip install -r backend/requirements-dev.txt

# 后端测试
Push-Location backend
& $projectPython -m pytest tests -q
Pop-Location

# 前端单测与构建
Push-Location frontend
npm test
npm run build
Pop-Location
```

后端测试会输出 `[progress]` 百分比、完成数、耗时和当前用例；超过 60 秒的单测会打印心跳。项目最近验证与未完成项见[当前状态](docs/current-status.md)；不同层次的验收证据见[可靠性说明](docs/reliability-status.md)。

---

## 许可协议

MAS Studio 原创源码与技术文档采用 [PolyForm Noncommercial 1.0.0](LICENSE) 许可发布。非商业用途可自由使用、研究与改进；超出许可范围的商用须另行取得著作权人授权。
