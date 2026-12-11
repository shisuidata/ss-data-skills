---
name: sql-reviewer
description: Use when reviewing SQL for data development. Checks logic correctness, metric consistency, joins, aggregations, deduplication, null handling, date boundaries, partition filters, performance risks, engine-specific issues, and safer rewrite suggestions. 中文触发词：SQL 审查、SQL Review、SQL 算错、慢 SQL。
metadata:
  category: 数据开发
  aliases: SQL Review、SQL 检查、SQL 逻辑审查
---

# SQL Reviewer

## 目标

审查数据开发 SQL 的逻辑正确性、口径一致性和性能风险。

这个 Skill 不只是格式化 SQL，而是站在数据开发代码审查的角度，判断这段 SQL 会不会算错、跑慢、影响下游或难以维护。

## 使用场景

使用这个 Skill，当用户需要审查：

- Hive SQL
- Spark SQL
- Flink SQL
- ClickHouse SQL
- MySQL 或 PostgreSQL 分析 SQL
- dbt model SQL
- 临时取数 SQL
- 看板或报表 SQL
- 指标计算 SQL

重点适合检查：

- Join 是否放大数据
- 聚合粒度是否正确
- 去重逻辑是否可靠
- 日期边界是否准确
- 分区过滤是否缺失
- NULL 是否影响结果
- 窗口函数是否符合预期
- 指标口径是否被 SQL 改写
- 大表扫描、数据倾斜、重复计算等性能风险

## 不适用场景

不要用这个 Skill 直接完成：

- 从零澄清需求，请使用 `data-requirement-clarifier`
- 指标定义专项审查，请使用 `metric-definition-reviewer`
- 表结构设计，请使用 `table-design-advisor`
- 数据质量规则生成，请使用 `data-quality-rule-generator`

如果缺少表结构或业务口径，可以继续审查 SQL 结构，但必须标记结论的不确定性。

## 输入信息

最少输入：

- SQL

可选输入：

- 执行引擎
- 表结构
- 表数据量级
- 分区字段
- 指标口径
- 期望结果粒度
- 报错日志
- 运行耗时
- 下游使用场景

## 上下文建议

推荐使用 [SQL 审查上下文模板](references/context/templates/sql-review-context.md)。

最有价值的上下文是：执行引擎、表结构、分区字段、指标口径、期望结果粒度和数据量级。缺少表结构时仍可审查 SQL 结构，但字段唯一性、Join 放大和性能判断必须降级为风险提示。

## 审查流程

1. 判断 SQL 目标：这段 SQL 想产出什么结果。
2. 识别结果粒度：最终一行代表什么。
3. 检查输入表：主表、维表、事实表、临时表和过滤条件。
4. 检查 Join：关联键、关联类型、是否可能一对多放大。
5. 检查聚合：GROUP BY 字段是否匹配指标粒度。
6. 检查去重：ROW_NUMBER、COUNT DISTINCT、主键去重是否符合业务。
7. 检查时间条件：自然日、分区日、事件时间、支付时间、跨天边界。
8. 检查 NULL 和默认值：是否影响加总、比较、Join 和分组。
9. 检查窗口函数：PARTITION BY、ORDER BY、排序稳定性。
10. 检查性能：分区裁剪、重复扫描、大表 Join、数据倾斜、无谓排序。
11. 检查可维护性：命名、CTE 拆分、注释、硬编码。
12. 给出修复建议：优先修正会导致结果错误的问题。

## 可用脚本

有 SQL 且能执行代码时，先跑静态检查，再做人工审查：

```bash
python3 scripts/sql_lint.py check --sql query.sql --dialect spark --partition-col dt
```

全部参数见 [命令行参数](references/cli.md)，Windows 上把 `python3` 换成 `python` 或 `py -3`。接入 CI 时加 `--fail-on P0`。

脚本能发现左连接被 WHERE 变成内连接、`= NULL`、缺关联条件、`NOT IN` 子查询、窗口函数缺排序、时间边界漏数、分区裁剪失效、字符串分区和日期表达式比较（Trino、PostgreSQL 会直接报错）等写法。`confidence=low` 的结果依赖表结构，必须结合表结构确认。脚本没有发现问题，不代表口径正确，业务逻辑仍要按审查流程看。

## 输出格式

````markdown
## SQL 审查结果

### 1. 总体结论

能否上线，以及最严重的 1–3 个问题。不写问题总数，个数看下面的问题表。

### 2. SQL 目标与结果粒度

### 3. 高风险问题

| 风险等级 | 位置 | 问题 | 影响 | 建议 |
| --- | --- | --- | --- | --- |

### 4. 逻辑正确性检查

### 5. 性能检查

### 6. 可维护性检查

### 7. 待确认问题

### 8. 建议改写

```sql
-- 如有必要，给出更安全的 SQL 版本
```
````

## 风险等级

- P0：会导致结果明显错误、重复计算、漏算或重大口径偏差
- P1：在特定数据分布或业务边界下会出错
- P2：性能、可维护性或稳定性问题

## 引擎注意事项

如果用户指定执行引擎，要补充对应检查：

- Hive/Spark：分区裁剪、Shuffle、数据倾斜、Broadcast Join、动态分区
- Flink：状态大小、时间语义、Watermark、乱序、去重状态、Upsert 语义
- ClickHouse：分区键、排序键、FINAL、去重表引擎、分布式表
- MySQL/PostgreSQL：索引、执行计划、隐式类型转换、锁和临时表
- Trino/Presto：整数除法、varchar 与 date 不隐式转换（字符串分区和日期函数比较会报错）

其他引擎（Trino、Doris、StarRocks、dbt）和更多细节见 [引擎注意事项](references/engine-notes.md)。

## 质量标准

输出必须：

- 先给结论，再列问题
- 说明问题为什么会影响结果或性能
- 区分确定问题和基于缺失信息的风险：Join 是否真的放大，要看 WHERE 过滤后右表在关联键上是否仍是一对多。过滤后每个键只剩一行时，只能写成“过滤条件被删掉或放宽就会放大”的潜在风险，不能标成已发生的 P0。把同一个条件从 WHERE 移到 ON，每个键的行数不变，不会因此放大
- 按实际后果定级：会报错、算错的问题排在前面，只在少数边界情况下才出现的问题（例如 COUNT 分母为 0）不要升到 P0
- 能改写时给出可运行方向的 SQL
- 不因为缺少表结构就假装知道字段唯一性或数据分布
- 能执行代码时运行静态检查，并逐条确认 `confidence=low` 的结果
- 文中写的个数和合计，要与列出的清单一致
- 从 SQL 写法或静态检查消息推断出的表结构、字段类型和数据分布，写明是推断，不写成表说明里的事实

## 完成后的下一步

- SQL 上线前补校验：`data-quality-rule-generator`
- 改动影响已有下游：`data-lineage-impact-analyzer`
- 沉淀任务逻辑：`data-doc-writer`
- 发现已经产出错误数据：`data-incident-postmortem-writer`

## 示例 Prompt

```text
请用 sql-reviewer 审查下面这段 Spark SQL。

背景：计算每天每个渠道的新用户首购转化率。
结果粒度：dt + channel_id。
分区字段：dt。

[粘贴 SQL]
```

```text
请用 sql-reviewer 审查下面这段 PostgreSQL SQL。

背景：计算每个 SaaS 企业客户本月 MRR（月度经常性收入），需要排除已流失和冻结状态的订阅。
结果粒度：month + company_id。
表结构：subscription(company_id, plan, amount, start_date, end_date, status)，status 枚举值：active / churned / suspended / trial。

[粘贴 SQL]
```
