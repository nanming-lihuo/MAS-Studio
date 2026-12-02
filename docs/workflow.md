# 跟着做一次：修 Bug 并交付 CSV

[返回 README](../README.md) · [验收配置参考](platform-validation.md) · [模型和预算](model-settings.md)

本例修复一个 Python 词数统计器：遇到换行和制表符也应正确计算词数。最终交付物是脚本实际生成的 `results/word-count.csv`。用这个例子可以区分三件事：改动前后跑了哪些测试、平台什么时候运行交付脚本、到哪里下载 CSV。

## 1. 准备源码并创建项目

在一个新目录放下面三个文件。若你已有项目，可以直接导入自己的源码和回归测试。

<details>
<summary>展开示例源码（3 个文件）</summary>

`counter.py`。初始版本只按空格分词，留给小修复流程处理。

```python
def count_words(text):
    return len([word for word in text.split(" ") if word])
```

`tests/test_counter.py`。这条已有回归应在修改前后都通过。

```python
import unittest

from counter import count_words


class CounterTest(unittest.TestCase):
    def test_spaces(self):
        self.assertEqual(count_words("alpha  beta"), 2)
```

`report.py`。正式运行统计两个样本，短测只统计算法容易出错的第二个样本。

```python
import argparse
import csv
from pathlib import Path

from counter import count_words


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()

    samples = [("spaces", "alpha  beta"), ("mixed", "alpha\nbeta\tgamma")]
    if args.smoke:
        samples = samples[1:]
    output = Path("results/word-count.csv")
    output.parent.mkdir(exist_ok=True)
    with output.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["sample", "word_count"])
        writer.writerows((name, count_words(text)) for name, text in samples)


if __name__ == "__main__":
    main()
```

</details>

在「新建项目」选 Python 和「小修复」，填入源码目录。在「需求与资料」保存以下任务：

> 修复 `count_words`，空格、换行和制表符都应当分隔单词。新增一条回归，验证三个混合空白分隔的单词会得到 3。保留已有测试。验收后运行 `report.py`，交付 `results/word-count.csv`，两条样本的词数分别为 2 和 3。

示例代码只需要 Python 标准库。运行自己信任的源码时，可在项目的「代码执行方式」选「可信本地执行」。默认「隔离执行」使用 Docker。

## 2. 填成果配置，确认再运行

在「需求与资料」将「交付验收方式」设为「必须实跑并校验成果」，展开「交付实跑与必交产物」填以下内容。

| 界面字段 | 示例值 |
| --- | --- |
| 运行入口 | `report.py` |
| 必交产物 | `results/word-count.csv` |
| 工作目录 | 留空，使用项目根目录 |
| 正式运行参数 | 留空 |
| 短测参数 | 单独一行 `--smoke` |

可以用「让领航生成交付方案」拟定这些字段。确认配置卡后，当前表单会显示已保存的值。入口须为实际支持所填参数的脚本，必交文件逐个列出。[批次与校验的配置示例](platform-validation.md#批次与校验示例)

接着打开「协作拓扑」，点击「领航设计拓扑」。小修复的初始方案如图。如果想微调职责或验收要求，可在方案内留言。检查完选择「应用到当前开发版本」，再点击「确认拓扑」和「开始运行」。

![文本统计器小修复，定位并修复完成后分出独立评审和回归验证](assets/patch-workflow.png)

*截图使用独立数据目录中的文本统计器示例。*

## 3. 分清草稿检查、独立验收和正式运行

```mermaid
flowchart TD
    Fix[定位问题并修改代码] --> Check[草稿自检与提交前检查]
    Check -->|失败且可继续| Fix
    Check -->|通过| Freeze[冻结待验收的代码版本]
    Freeze --> Review[独立评审]
    Freeze --> Test[运行回归测试]
    Review --> Result{评审与测试通过}
    Test --> Result
    Result -->|失败且还有轮次| FixNext[下一轮修复或复审]
    FixNext --> Freeze
    Result -->|通过| Run[运行 report.py 生成正式 CSV]
    Run --> Files[校验文件并归档到本次运行]
```

| 看到什么记录 | 这一步在做什么 |
| --- | --- |
| 草稿自检／提交前检查 | 实现或返工节点可对临时副本试跑。提交前会执行已有回归和已配置的短测。两项均未配置时，按语言检查语法或构建。失败日志会回到当前节点。 |
| 独立评审／回归验证 | 用同一份冻结的代码审查改动并实际执行测试。示例应新增混合空白的用例，同时保留原有测试。 |
| 运行成果验收 | 评审与回归通过后，才按正式参数运行 `report.py`。本次临时目录生成的 CSV 进入交付归档。 |

画布上的三个节点表示**一轮**的分工。当前运行的「最大开发轮次」包含首轮，设为 3 就是首轮加最多两轮自动返工；实际执行读取运行预算。修复前自检、同节点提交重试和下一轮返工各有自己的限制。

新项目默认采用「按任务规划」。资料报告可以只安排资料或报告节点，简单程序可以合并实现与自检，实验项目可以按交付需求拆分短测、评审和正式实跑。需要自动返工时，检查领航提出的反馈来源、实现目标和轮次上限，再确认拓扑。正式实验可以配置单独的运行入口与产物清单。

## 4. 验证 CSV，并找到日志

运行状态到「验收通过 · 已交付」后，在「文档与代码」的报告中心打开交付总览，从成果链接查看 CSV。预期内容是：

```csv
sample,word_count
spaces,2
mixed,3
```

在「查看运行总报告」看整次运行，在节点详情看自检和测试日志。设置必交文件能检查文件确实生成，文件里的词数是否符合需求仍应有测试或复核。

## 遇到中断，从哪一步继续

先确认所选运行和冻结候选，再按下表定位入口；不要为了补跑而无条件重新创建项目。

| 你看到的情况 | 处理入口 |
| --- | --- |
| 正式启动提示缺交付入口或必交文件 | 回「需求与资料」补配置，或明确选择「先开发并验收代码」。 |
| 「代码验收通过 · 实跑成果待交付」 | 点「补跑交付成果」，核对入口、参数和文件后确认。平台使用已经验收的冻结版本，结果归档到原运行。 |
| 实跑退出异常或缺产物 | 打开「查看运行诊断」，核对命令、原始日志和实际产物。配置有误时，可以修正配置并补跑同一冻结候选。入口或代码有缺陷时，选「继续修复交付」，确认本轮修复要求，再验收新的候选。 |
| 草稿自检失败 | 查看实现节点的检查日志。可恢复时继续该节点，用原草稿修复。 |
| 本轮新增测试写错接口 | 符合条件时，恢复面板有「退回测试节点纠正」，沿用冻结产品代码与原有回归。 |
| 等待确认、模型或预算 | 选中原运行，按提示答复、切换后续使用的模型或追加预算，再继续原运行。 |
