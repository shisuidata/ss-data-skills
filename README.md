# 拾穗数据技能库

一套面向数据从业者的工作技能库。

我们把数据分析、数据开发、数据治理、BI、数据产品和日常汇报中高频、可复用的工作动作，整理成清晰的技能说明、上下文模板和示例。

这个项目由 **拾穗数据工作室** 发起，优先服务拾穗数据会员的学习、工作和项目实践；同时免费开源，供更多数据从业者使用、修改和共建。

- 拾穗数据主站：[ss-data.cc](https://ss-data.cc)
- 数据从业者全栈知识库：[pro.ss-data.cc](https://pro.ss-data.cc)

![拾穗数据主站](assets/screenshots/ss-data-home.png)

## 为什么需要它

数据工作里有很多动作，看起来不起眼，却决定了结果是否可靠：

- 接到一句模糊需求，怎么澄清成可执行任务
- 定义一个指标，怎么避免口径打架
- 设计一张表，怎么守住粒度、分区和更新策略
- 审查一段 SQL，怎么发现漏算、重复计算和性能风险
- 一个经营看板，怎么判断它能不能支持业务决策
- 一个业务指标异常，怎么拆成可验证的归因路径
- 一张表或一个任务，怎么写成别人能接手的数据文档
- 一次数据事故，怎么复盘到机制改进，而不是停在“这次修了”

这些不是“提示词技巧”，而是数据从业者每天都要面对的基本功。

技能库希望做的事情很简单：把这些高频动作沉淀成清晰、可复制、可落地的工作方法。

## 快速开始

第一次使用建议从 [快速开始](QUICK_START.md) 进入。

如果你还不了解 Skill 是什么、为什么不是普通提示词，可以先看 [Skill 入门教程](docs/skill-tutorial.md)。

如果你已经知道自己要做什么，可以直接看 [技能索引](SKILL_INDEX.md)。

如果你要把技能用到真实工作里，建议同时使用 [上下文使用指南](CONTEXT_GUIDE.md) 和 [上下文模板](context/README.md)。

想看具体输入输出，可以从 [示例索引](examples/README.md) 开始。

## 技能目录

### 数据开发与治理

| 技能 | 适用场景 |
| --- | --- |
| [数据需求澄清](skills/data-requirement-clarifier/SKILL.md) | 把模糊的数据需求整理成可开发、可分析、可验收的任务，有样本时先核对数据能不能撑起需求 |
| [指标口径审查](skills/metric-definition-reviewer/SKILL.md) | 审查指标定义、分子分母、时间窗口和边界条件；两套口径对不上时，用明细算出差在哪几条规则 |
| [数仓表设计建议](skills/table-design-advisor/SKILL.md) | 设计或审查数仓表结构、分层、粒度、分区和更新策略；有上游样本时核算粒度行数和每天要回刷的分区数 |
| [SQL 审查](skills/sql-reviewer/SKILL.md) | 用静态检查发现典型错误，再审查逻辑、性能和口径一致性 |
| [数据质量规则生成](skills/data-quality-rule-generator/SKILL.md) | 从表结构或体检结果生成质量规则，输出 SQL、dbt 和 Great Expectations |
| [血缘影响分析](skills/data-lineage-impact-analyzer/SKILL.md) | 从边表、dbt manifest 或 SQL 计算下游影响，分级并给出通知清单 |
| [数据工具集成规划](skills/data-tool-integration-planner/SKILL.md) | 规划数据库、API、BI、调度、消息等工具接入方案 |
| [实时管道设计](skills/stream-pipeline-designer/SKILL.md) | 设计或审查 Flink、Spark Streaming、Kafka、CDC 管道，估算 State、分区和 Checkpoint |

### 数据分析与业务判断

| 技能 | 适用场景 |
| --- | --- |
| [探索性数据分析](skills/exploratory-data-analysis/SKILL.md) | 一键体检 CSV 和 xlsx：编码、伪缺失、文本型数字、Excel 科学计数法、主键重复、晚到数据、关联孤儿，问题分级给出处理建议 |
| [业务归因分析](skills/business-root-cause-analysis/SKILL.md) | 判断异常是否真实，计算因子和维度贡献，建立可验证的归因路径 |
| [漏斗分析](skills/funnel-analysis/SKILL.md) | 重建有序漏斗，拆出变化来自哪一步、是渠道结构还是转化本身 |
| [留存 Cohort 分析](skills/retention-cohort-analysis/SKILL.md) | 计算留存矩阵和曲线，判断批次变差是用户构成还是产品留存的问题 |
| [A/B 实验分析](skills/ab-test-analysis/SKILL.md) | 计算显著性、SRM、功效和样本量，支持比率指标，判断实验是否可信，生成实验报告 |
| [看板审查](skills/dashboard-reviewer/SKILL.md) | 给看板打分、列问题，生成改版 HTML 原型，用访问日志看谁还在用 |
| [行业市场调研](skills/market-research-analyst/SKILL.md) | 为行业、竞品、产品机会和用户需求建立调研框架 |

### 数据科学与模型

| 技能 | 适用场景 |
| --- | --- |
| [特征工程建议](skills/feature-engineering-advisor/SKILL.md) | 设计、审查和筛选特征，筛查数据泄漏 |
| [模型评估审查](skills/model-evaluation-reviewer/SKILL.md) | 计算 AUC、校准、基线差异和漂移，审查测试集、指标和上线风险 |

### 表达、协作与复盘

| 技能 | 适用场景 |
| --- | --- |
| [日报写作](skills/daily-report-writer/SKILL.md) | 把当天零散工作整理成清楚、可同步的日报 |
| [周报月报写作](skills/weekly-monthly-report-writer/SKILL.md) | 写周报、月报、项目进展和向上同步材料 |
| [数据分析报告写作](skills/data-analysis-report-writer/SKILL.md) | 把分析脚本的结果拼成报告，每个数字可溯源，并检查证据、因果措辞和空洞建议 |
| [数据汇报 PPT 架构](skills/data-presentation-architect/SKILL.md) | 把报告、项目进展或技术内容整理成 PPT 叙事大纲 |
| [拾穗图表规范](skills/data-viz-kit/SKILL.md) | 按中文业务习惯选图、配色、格式化数字，生成自包含 HTML 数据报告 |
| [数据文档写作](skills/data-doc-writer/SKILL.md) | 从 DDL、SQL 和体检结果生成文档草稿，输出 Markdown、YAML 和 dbt |
| [数据事故复盘](skills/data-incident-postmortem-writer/SKILL.md) | 写数据事故复盘，沉淀影响、时间线、根因和预防措施；有数据时核算精确影响和看到错误数据的人 |

## 常见工作流

```text
需求澄清 -> 指标口径 -> 表设计 -> SQL 审查 -> 质量规则 -> 数据文档
```

```text
数据探索 -> 漏斗 / 留存 / 实验分析 -> 分析报告 -> PPT 汇报
```

```text
业务异常 -> 归因分析 -> 看板审查 -> 日报 / 周报 / 管理层汇报
```

```text
字段或口径变更 -> 血缘影响分析 -> 通知协作 -> 上线验证 -> 事故复盘
```

```text
数据探索 -> 特征工程 -> 模型评估 -> A/B 实验验证 -> 效果报告
```

```text
实时需求 -> 实时管道设计 -> SQL 审查 -> 质量规则 -> 数据文档
```

## 如何使用

每个技能都包含：

- 适用场景
- 不适用场景
- 输入信息
- 上下文建议
- 工作流程
- 输出格式
- 质量标准
- 完成后的下一步
- 示例 Prompt

带计算的技能还附带只依赖 Python 标准库的脚本，数字由脚本算，模型负责判断。

最简单的方式：

1. 打开你需要的技能文档。
2. 复制其中的说明和示例。
3. 填入你的业务背景、数据材料和输出要求。
4. 交给你正在使用的工具执行。

推荐同时准备上下文。上下文模板见 [context/README.md](context/README.md)。

如果你是第一次接触 Skill，建议先读 [Skill 入门教程](docs/skill-tutorial.md)，再回到这里选择具体技能。

## 质量说明

这个项目不是提示词合集。每个正式收录的技能都要回答三个问题：

- 什么时候使用
- 需要提供什么材料
- 应该产出什么结果

我们会持续补充示例、上下文模板和真实场景说明，让这些技能尽量贴近日常工作，而不是停留在泛泛建议。

## 拾穗数据在做什么

拾穗数据是面向 AI 时代数据从业者的学习与实践社区。

我们关心的问题很简单：

> 当 SQL、报表和部分开发动作被 AI 快速压缩，数据人还应该靠什么继续变值钱？

我们的答案不是追热点，而是回到三个问题：

1. 数据基本功是否扎实
2. 是否能把技术动作和业务问题连起来
3. 是否能在 AI 时代重构自己的工作流

![拾穗数据知识库](assets/screenshots/pro-ss-data-home.png)

[数据从业者全栈知识库](https://pro.ss-data.cc) 是拾穗数据的核心会员产品，覆盖数据工程、数据开发与架构、数据分析与运营、数据治理、技术工具、行业业务、求职就业以及 AI 与大数据等方向。

如果你希望系统学习数据领域，或者想跟着拾穗数据一起升级自己的数据工作流，可以从这里开始：

[加入拾穗数据会员](https://pro.ss-data.cc)

## 共建方式

欢迎提交 Issue 或 Pull Request。

适合提交的内容包括：

- 新的技能场景
- 现有技能的输出改进
- 脱敏后的真实工作案例
- 更好的示例输入和示例输出
- 针对某个工具、行业或平台的补充说明

提交前请阅读 [贡献指南](CONTRIBUTING.md)。

## 维护者

本仓库归属 [`shisuidata`](https://github.com/shisuidata) 组织，由 [`rockythink`](https://github.com/rockythink) 负责主要维护和 GitHub 日常操作。

## License

本仓库采用 MIT License 开源。你可以免费使用、复制、修改和分发这些技能。
