# 交付验收配置

[用文本统计器走一遍流程](workflow.md) · [查看运行与文件位置](architecture.md#文件和备份)

本页给出正式脚本、短测和文件校验的具体配置。项目是否算交付完成，取决于「交付验收方式」及本次实际执行结果。

## 怎样设置一次实跑

在「需求与资料 → 交付实跑与必交产物」填写以下字段：

| 字段 | 怎么填 |
| --- | --- |
| 运行入口 | Python 的 `.py`，或 Node.js 的 `.js`、`.mjs`、`.cjs`。填写相对于工作区根目录的文件路径。 |
| 工作目录 | 脚本启动时所在的目录。留空使用工作区根目录。入口与依赖文件的填写仍以工作区根目录为基准。 |
| 正式运行参数 | 脚本支持的参数，每行一个。比如 `--mode` 和 `formal` 分两行。 |
| 短测参数 | 小范围试跑所需参数，例如 `--smoke`。提交前会执行已配置的短测，项目有回归时也会执行回归。 |
| 依赖文件 | 入口需要读取的项目内文件，例如 `experiments/config.json`。Python 包或 Node.js 依赖由执行环境提供。 |
| 必交产物 | 把具体文件逐一列出，例如 `results/metrics.csv`。使用工作区相对路径，目录和通配符需展开为文件。 |

要求实跑的项目如果缺少入口或必交文件，正式启动会拦住。可以明确选择「先开发并验收代码」，随后用「补跑交付成果」从已经验收的同一份代码继续。

## 批次与校验示例

### 单次脚本生成一个 CSV

对[文本统计器示例](workflow.md)，填写入口 `report.py`、必交文件 `results/word-count.csv`，工作目录和正式参数留空。在「高级 JSON」增加短测参数和文件校验：

```json
{
  "short_args": ["--smoke"],
  "batch_timeout": 60,
  "output_checks": {
    "results/word-count.csv": {
      "columns": ["sample", "word_count"],
      "min_rows": 2,
      "finite": ["word_count"]
    }
  }
}
```

平台会检查正式 CSV 至少两行数据、包含指定列且词数为有限数字。示例中的回归测试另行验证混合空白的词数。短测 `--smoke` 故意只生成一行，适用于草稿检查，正式脚本才须满足上面的两行要求。

### 先算数据，再生成图

此例假设 `experiments/run.py` 已支持 `--data` 和 `--plot`，且两个阶段分别写入工作区根目录下的 `results/data.csv` 和 `results/curve.png`。把这两个文件都登记为必交产物，再填写：

```json
{
  "cwd": "experiments",
  "dependencies": ["experiments/config.json"],
  "batch_timeout": 180,
  "max_seconds": 600,
  "max_evaluations": 1000,
  "batches": [
    {"id": "data", "args": ["--data"], "outputs": ["results/data.csv"], "evaluations": 1000},
    {"id": "plot", "args": ["--plot"], "outputs": ["results/curve.png"], "evaluations": 0}
  ],
  "output_checks": {
    "results/data.csv": {
      "min_rows": 1000,
      "group_by": ["algorithm"],
      "groups": 2,
      "finite": ["loss"]
    },
    "results/curve.png": {"source_files": ["results/data.csv"]}
  }
}
```

批次依次执行，输出路径各自独占。例中绘图读取第一个批次生成的 CSV。`source_files` 记录已声明的同次运行数据及其哈希；图是否正确反映这些数据由项目测试或人工复核。平台按配置声明预留求值预算；脚本内部每次目标函数调用的实际计数需要项目自己记录。

## 失败和补跑看什么

- **进程退出码为零，但缺成果。** 检查运行诊断中的实际命令、日志和缺失路径。对于能唯一匹配的未声明文件，诊断会列出要求的路径与实际写出的路径。核对路径后可修正配置再补跑，或选择「继续修复交付」修入口或导出逻辑。只有校验通过的成果才会进入交付归档。
- **文件同名冲突。** 平台要求成果来自本次运行。若指定路径已经被候选源码或工作目录里的文件占用，会提示冲突。返工可以在受控范围内清理候选内的同名成果；工作目录中的用户文件由用户处理。
- **退出、超时或中断。** 查看「查看运行诊断 → 实验任务日志」。原始输出按日志上限保留，截断会标明。单个文件上限 32 MB，单个批次的总成果上限 96 MB。
- **恢复批次。** 平台核对候选、配置和已完成文件的哈希，只恢复已提交且可核验的成果。进程是否退出无法确认时，任务会等待核对。若只用完了实验预算，可以追加上限再继续同一次运行。
- **看最终文件。** 从报告中心打开交付总览。产物链接指向本次运行的归档文件，包含文件大小、SHA-256 和配置要求的校验结果。

## 验证范围

- **Python 与 Node.js。** 自动回归覆盖真实进程、生成文件校验、超时、取消、批次恢复以及 Worker 异常退出。真实模型曾完成小规模 Python 实验，另行复算过 2 组、64 次求值的 CSV，并逐点核对 SVG。
- **Java。** 用临时 Maven/JUnit 项目验证了真实测试执行及旧报告过滤。正式成果脚本当前支持 Python 和 Node.js。
- **MySQL。** 在独立 MySQL 8.0 实例验证过草稿账号与正式库的权限隔离。含迁移和初始化的数据库项目仍需整体验收。
- **Docker 和大型应用。** 已有隔离执行适配，目标环境中的镜像、依赖、进程与资源限制仍需实际验证。可信本地模式执行前后会检查工作区文件，文件执行中短暂改写后恢复的风险需要由真正的只读隔离防止。

## 运行平台自己的测试

从仓库根目录执行：

```powershell
Push-Location backend
python -m pytest tests -q
Pop-Location

Push-Location frontend
npm test
npm run build
python -m pip install playwright
$env:MAS_TEST_PYTHON = (Get-Command python).Source
npm run test:browser
Pop-Location
```

浏览器使用已安装的 Microsoft Edge 和隔离的测试数据目录。可以设置 `MAS_TEST_BROWSER` 选用其他已安装的 Playwright Chromium 通道。测试页面的确认、配置同步、运行切换、恢复与预算追加都在该独立目录验证。
