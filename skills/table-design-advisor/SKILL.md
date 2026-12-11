---
name: table-design-advisor
description: Use when designing or reviewing a data warehouse table schema. Advises on warehouse layer, table grain, fact or dimension modeling, fields, primary key, partitioning, update strategy, lifecycle, naming, downstream usage, and data quality checks. Given upstream sample data, a bundled script sizes the candidate grain, finds dimension conflicts, and computes how many recent partitions must be overwritten for window metrics and late data. 中文触发词：表设计、数仓建模、表结构审查、表粒度、分区设计、回刷窗口。
metadata:
  category: 数据开发
  aliases: 表设计、数仓建模建议、表结构审查
---

# Table Design Advisor

## 目标

设计或审查一张数据表，使它的业务粒度、字段结构、更新策略和下游使用方式清晰可靠。

这个 Skill 适用于数仓建模和数据开发中的表设计。它不强制某一种公司规范，但会显式说明设计假设。

有上游数据样本时，用脚本核算两件只能靠数据回答的事：候选粒度在数据上有多少行、维度之间是什么关系；窗口指标和迟到数据要求每天回刷多少个分区。数字由脚本算，设计由模型判断。

## 使用场景

使用这个 Skill，当用户需要：

- 新建 ODS、DWD、DWS、ADS 表
- 设计事实表、维表、明细表、汇总表或宽表
- 审查已有表结构是否合理
- 判断表粒度、主键、分区、更新方式
- 为看板、指标、推荐、风控、运营分析等场景设计数据集
- 将临时 SQL 产出沉淀成可维护的数据表
- 有上游明细样本，想在建表前知道候选粒度的行数、维度冲突和空值
- 表里有 7 日转化、30 日留存这类窗口指标，或者上游有迟到数据，要定回刷几个分区

典型输入：

```text
我要做一张用户首购转化明细表，给渠道看板使用。
```

```text
帮我审查这张订单宽表设计是否合理。
```

## 不适用场景

不要用这个 Skill 直接完成：

- 模糊需求澄清，请使用 `data-requirement-clarifier`
- 指标口径审查，请使用 `metric-definition-reviewer`
- SQL 审查，请使用 `sql-reviewer`
- 数据质量规则生成，请使用 `data-quality-rule-generator`

如果业务口径尚未明确，先输出设计假设和待确认问题，不要直接生成确定方案。

## 输入信息

最少输入：

- 业务场景
- 表的预期用途

可选输入：

- 指标口径
- 查询场景
- 上游表
- 下游看板或任务
- 数据量级
- 更新频率
- 数据延迟要求
- 保留周期
- 执行引擎
- 公司命名规范
- 上游明细样本 CSV（注册表、订单表等），用于数据核算

## 上下文建议

推荐使用 [表设计上下文模板](references/context/templates/table-context.md)。

最有价值的上下文是：表服务的业务场景、数据粒度、上游数据、下游查询、更新频率、数据量级和保留周期。表粒度不清楚时，必须先澄清“一行代表什么”。

## 设计框架

逐项设计：

1. 表定位：ODS、DWD、DWS、ADS 或应用层数据集。
2. 表类型：事实表、维表、明细表、汇总表、宽表、快照表、拉链表。
3. 业务粒度：一行代表什么，这是表设计的核心。
4. 主键或唯一键：如何唯一识别一行。
5. 时间字段：业务发生时间、状态更新时间、入仓时间、分区时间。
6. 分区策略：按日期、小时、组织、区域或其他字段分区。
7. 更新策略：增量、全量、快照、拉链、覆盖、追加。
8. 字段设计：维度字段、指标字段、状态字段、审计字段。
9. 命名建议：表名、字段名、注释要表达业务含义。
10. 下游使用：查询路径、常见过滤条件、聚合维度。
11. 数据质量：非空、唯一、枚举、波动、关联完整性等。
12. 生命周期：保留周期、归档策略、重刷成本。

快照、拉链、宽表等模式的取舍，以及 DWS 和 ADS 怎么分，见 [建模模式](references/modeling-patterns.md)。

## 用数据核算

用户给了上游数据样本时（能执行代码时必须运行）：

1. **核算候选粒度**：把“一行代表什么”写成维度列表，在上游明细上试算。

   ```bash
   python3 scripts/table_check.py grain --csv dwd_user_register_d.csv \
     --dim dt=register_time:day --dim channel_id --dim device_type --dim campaign_id --retention-days 730
   ```

   - `grain_rows`、`partition`：目标表每个分区多少行、保留期内多大，决定分区方式和小文件处理
   - `dims[].expansion`：加上这个维度后行数膨胀几倍。膨胀大又没有下游按它查询的维度，不放进主键
   - `dependencies`：`exact` 表示一个维度由另一个决定，作为属性列即可，不进主键；`near` 表示有少量冲突（例如同一活动挂在两个渠道下），归属规则必须列进待确认问题
   - `checks` 里的空值组：在加工时写成明确取值，并写进字段注释
   - 输入是目标表自己的样本时加 `--expect-unique`，检查主键是否成立

2. **核算回刷窗口**：表里有窗口指标（N 日转化、N 日留存）或上游有迟到数据时运行。

   ```bash
   python3 scripts/table_check.py lookback --entities dwd_user_register_d.csv --entity-key user_id --entity-time register_time \
     --events dwd_order_detail_d.csv --event-key user_id --event-time pay_time --event-filter pay_status=paid \
     --load-time etl_time --window-days 7
   ```

   - `recommendation.overwrite_partitions_exact`：每天覆盖重写最近多少个分区，写进更新策略
   - `lag.known_at_t_plus_1`：T+1 产出时最新分区有多完整。明显小于 100% 时，表里加窗口是否已满的标记（例如 `is_mature`），看板默认只展示已满的分区
   - `conversions`：滚动 N×24 小时和两种自然日写法的差异，窗口写法要和指标定义一致
   - `converted_before_entity`：主体之前就有事件，多半是时区或主体时间取错
   - `filtered_out`：`--event-filter` 排除了哪些事件（例如取消单），多少主体只有被排除的事件、多少两种都有。它们是否计入、首单按哪一笔算，写进口径和待确认问题
   - `recommendation.final_after_partitions`：迟到数据会让窗口走完的分区继续变化。`is_mature` 按这个分区数定义，或在质量规则里允许这段时间内的变化，避免误报

示例数据见 `assets/`，全部参数见 [命令行参数](references/cli.md)，Windows 上把 `python3` 换成 `python` 或 `py -3`。

不能执行代码时：给出粒度、分区和回刷窗口的推理过程，回刷分区数写成“窗口天数 + 迟到天数 + 1，迟到天数待确认”，不要给出数据层面的结论。

## 输出格式

```markdown
## 表设计建议

### 1. 设计结论

### 2. 表定位

| 项目 | 建议 |
| --- | --- |
| 数仓层级 |  |
| 表类型 |  |
| 表粒度 |  |
| 主键/唯一键 |  |
| 分区字段 |  |
| 更新策略 |  |
| 更新频率 |  |
| 保留周期 |  |

### 3. 表命名建议

### 4. 字段设计

| 字段名 | 类型建议 | 含义 | 是否必填 | 备注 |
| --- | --- | --- | --- | --- |

### 5. 关键口径与设计假设

<做了数据核算时，在这里列出：每个分区的行数、维度关系和冲突、回刷分区数，并说明它们如何影响上面的设计>

### 6. 上下游关系

### 7. 数据质量规则建议

### 8. 风险点

### 9. 待确认问题

### 10. 建表 DDL

<按执行引擎给出，包含字段注释和分区；引擎未知时按 Hive/Spark 写，并注明>
```

## 质量标准

输出必须：

- 优先明确表粒度
- 明确表的服务对象和下游查询场景
- 给出主键、分区和更新策略建议
- 不凭空确认不存在的上游表
- 对不确定的业务规则列为假设或待确认
- 避免过度设计：说明为什么需要这一层、这张宽表，只有一个下游时不提前抽象
- 业务规则确定后给出可执行的 DDL，未确认的字段在注释中标记
- 有数据样本时，行数、维度冲突和回刷分区数来自脚本输出，不凭经验估
- 窗口指标必须说明回刷策略和未满窗口的处理方式
- 文中写的个数和合计，要与列出的清单一致
- 每个数字都要有来源：用户给的、脚本输出的，或写明算法的估算；来源不明的数字不写

## 完成后的下一步

- 表上线前审查生产 SQL：`sql-reviewer`
- 补质量规则：`data-quality-rule-generator`
- 写表文档：`data-doc-writer`
- 改的是已有表：`data-lineage-impact-analyzer` 评估下游

## 示例 Prompt

```text
请用 table-design-advisor 设计一张表：

场景：渠道投放看板要看新用户注册、首购、7 日转化。
粒度：希望能按天、渠道、活动查看。
更新：T+1。
引擎：Hive/Spark。
```

```text
请用 table-design-advisor 设计一张 SaaS 客户健康度快照表：

场景：客户成功团队的续费风险看板，需要综合活跃度、功能使用覆盖率、付款状态和 NPS 判断客户是否有流失风险。
粒度：企业客户 + 月快照。
更新：每月初产出上个月数据。
引擎：PostgreSQL。
下游：CSM 工具 API + 续费预测模型特征。
```
