---
name: metric-definition-reviewer
description: Use when reviewing or defining a business metric, KPI, or analytics indicator, or when two dashboards or reports disagree on the same metric. Checks business intent, population, event definition, time window, grain, filters, edge cases, status lifecycle, consistency, and questions that must be confirmed. Given detail data, a bundled script computes each definition and attributes the gap to individual rules with sample rows. 中文触发词：指标口径、口径审查、指标定义、分子分母、口径对账、数据对不上。
metadata:
  category: 数据开发
  aliases: 指标审查、口径审查、指标定义检查、口径对账
---

# Metric Definition Reviewer

## 目标

审查一个指标口径是否清晰、稳定、可计算、可解释。

这个 Skill 关注指标本身，不负责完整建模，也不负责直接写生产 SQL。它要帮助用户发现口径漏洞、边界条件、业务歧义和跨团队对齐风险。

有明细数据时，用脚本把几套口径在同一份数据上各算一遍，把差异拆到每一条规则上，并给出进出结果的样本行。数字由脚本算，哪套口径对由业务决定。

## 使用场景

使用这个 Skill，当用户需要：

- 定义一个新指标
- 审查已有指标口径
- 对齐业务方和数据团队对同一指标的理解
- 检查看板指标是否容易误导
- 分析 GMV、DAU、留存、转化率、复购率、活跃率、履约率等指标
- 在口径变更前明确新旧口径差异（下游影响范围请转 `data-lineage-impact-analyzer`）
- 两个看板或报表的同一指标对不上，要查清差在哪几条规则、各差多少
- 口径变更前，用明细算出新旧口径的差距和受影响的记录

典型输入：

```text
帮我审查一下“7 日留存率”的口径。
```

```text
GMV 现在按支付成功订单金额统计，退款是否扣减还没定。
```

```text
运营看板 5 月 GMV 是 60,960，财务报表是 51,610，差在哪？明细和两边的口径我都有。
```

## 不适用场景

不要用这个 Skill 直接完成：

- 模糊需求澄清，请使用 `data-requirement-clarifier`
- 表结构设计，请使用 `table-design-advisor`
- SQL 审查，请使用 `sql-reviewer`
- 数据质量规则生成，请使用 `data-quality-rule-generator`
- 评估口径变更对下游的影响，请使用 `data-lineage-impact-analyzer`

如果用户只提供了一个指标名，必须先列出待确认问题，不能直接给出确定口径。

## 输入信息

最少输入：

- 指标名称
- 当前口径或业务描述

可选输入：

- 业务目标
- 使用场景
- 统计对象
- 事件定义
- 时间窗口
- 统计粒度
- 过滤条件
- 订单、用户、商品、组织等状态流转规则
- 现有 SQL 或看板截图描述
- 口径对账时：一行一条记录的明细 CSV，以及每套口径的时间字段和窗口、过滤条件、去重规则、聚合方式

## 上下文建议

推荐使用 [指标口径上下文模板](references/context/templates/metric-context.md)。

最有价值的上下文是：业务含义、统计对象、时间窗口、分子分母、过滤条件、去重规则和边界处理。缺少业务规则时，只能给出推荐口径和待确认问题，不能把行业常见口径当成事实。

## 审查框架

逐项检查：

1. 业务意图：这个指标被用来判断什么。
2. 统计对象：统计用户、订单、商品、设备、门店还是组织。
3. 事件定义：什么行为算发生，什么状态算有效。
4. 时间窗口：自然日、滚动窗口、T+1、支付时间、创建时间还是完成时间。
5. 统计粒度：日、周、月、用户、订单、渠道、组织等。
6. 分子分母：比率类指标必须明确分子、分母和样本范围。
7. 过滤条件：测试数据、内部账号、取消、退款、失败、异常状态是否排除。
8. 去重规则：按用户、订单、事件、设备还是业务主键去重。
9. 边界条件：跨天、跨月、退款、补单、延迟到账、状态回滚、重复上报。
10. 可解释性：业务方看到数值后是否能理解它代表什么。
11. 一致性：是否与已有指标、上游系统或财务口径冲突。

常见指标的提问清单见 [常见指标陷阱](references/metric-pitfalls.md)。里面是提问角度，不是标准答案。

## 口径对账

两套口径算出的数对不上，或者要量化口径变更的影响，且有明细数据时：

1. **把口径写成 JSON**：每套口径写聚合方式、时间窗口、过滤规则和去重规则，格式见 [口径定义格式](references/spec-format.md)。用户给的是 SQL 时，从 SQL 里逐条翻译，翻译不确定的写进待确认问题。要对比的规则起相同的 `name`。
2. **运行脚本**（能执行代码时必须运行）：

   ```bash
   python3 scripts/metric_diff.py reconcile --spec spec.json --csv orders.csv --html reconcile.html
   ```

   示例数据见 `assets/example_spec.json` 和 `assets/example_orders.csv`，全部参数见 [命令行参数](references/cli.md)，Windows 上把 `python3` 换成 `python` 或 `py -3`。
3. **先看 `checks`**：`fail` 和 `warn` 是只有拿数据跑一遍才看得出的问题，先报告，再解读差异：
   - 过滤值在数据里不存在：拼写错了或枚举值变了，规则没起作用
   - `!=` / `NOT IN` 把空值行一起排除了：SQL 里常见的漏算
   - 数据里有重复主键，但某套口径没去重
   - 比率指标的分子不是分母的子集
4. **读差异拆解**：`comparisons[].components` 按贡献排序。
   - `shapley`：分摊贡献，各条相加等于总差异 `diff`
   - `solo`：只切换这一条规则的影响。和 `shapley` 差得多时，说明有的行同时被几条规则影响，以 `shapley` 为准
   - `samples`：只切换这一条规则时移出、移入的样本行，让用户拿去核对
5. **给结论**：说清差异由哪几条规则造成、各占多少，哪套口径适合哪个场景由业务决定。需要统一口径时，回到上面的审查框架给推荐定义。

不能执行代码时：只能列出两套口径的规则差异和可能的影响方向，不给差异金额，并写明“未经数据计算”。

## 输出格式

```markdown
## 指标口径审查

### 1. 审查结论

### 2. 推荐定义

| 项目 | 内容 |
| --- | --- |
| 指标名称 |  |
| 业务含义 |  |
| 统计对象 |  |
| 统计粒度 |  |
| 时间口径 |  |
| 分子 |  |
| 分母 |  |
| 过滤条件 |  |
| 去重规则 |  |
| 更新频率 |  |

### 3. 主要风险

| 风险等级 | 问题 | 影响 | 建议 |
| --- | --- | --- | --- |

### 4. 边界条件

### 5. 待确认问题

### 6. 可选 SQL 伪逻辑

### 7. 机器可读定义

<按 assets/metric_template.yaml 输出，未确认的项写“待确认”>
```

口径要被 SQL 审查、质量规则或数据文档复用时，输出第 7 节。

口径对账时，输出：

```markdown
## 指标口径对账

### 1. 结论
<「A」比「B」高 / 低多少，最大来源是哪条规则，占多少>

### 2. 数据检查
<checks 里的 fail / warn，没有就写“未发现”>

### 3. 差异拆解

| 规则 | A 口径 | B 口径 | 分摊贡献 | 占比 |
| --- | --- | --- | --- | --- |

### 4. 核对样本
<每条主要规则列 2～3 行样本，说明为什么进出>

### 5. 建议与待确认问题
<各口径适用场景、是否统一、需要业务确认的规则>

报告文件：<HTML 路径>
```

## 风险等级

- P0：会导致指标方向错误或重大业务误判
- P1：会导致不同团队口径不一致
- P2：会影响解释性、稳定性或长期维护

## 质量标准

输出必须：

- 明确指出口径是否可用
- 给出推荐定义
- 暴露分子、分母、时间窗口、过滤条件和去重规则
- 标记不能确定的业务规则
- 避免把常见行业口径当成用户公司的确定事实
- 机器可读定义里没有确认的项写“待确认”，不要补全
- 对账的数字全部来自脚本输出，各条贡献相加等于总差异
- 对账先报告数据检查里的问题，不只给差异拆解
- 不替业务判断哪套口径是对的，只说明差异来源和适用场景
- 引用数字时写明口径：哪个时期、合并还是分期、样本还是全量；口径不同的数字不放进同一张表比较，合计数不写成每期数
- 文中写的个数和合计，要与列出的清单一致

## 完成后的下一步

- 口径确定后建表：`table-design-advisor`
- 检查 SQL 是否实现了这个口径：`sql-reviewer`
- 把口径落成校验：`data-quality-rule-generator`
- 修改已有口径：`data-lineage-impact-analyzer` 评估下游
- 沉淀定义：`data-doc-writer`
- 把对账结果写成给业务方的说明：`data-analysis-report-writer`（直接引用 `reconcile` 的 JSON）

## 示例 Prompt

```text
请用 metric-definition-reviewer 审查这个指标：

指标：新用户首购转化率
当前口径：注册后 7 天内完成支付的新用户数 / 新注册用户数
使用场景：渠道投放效果看板
疑问：退款订单要不要算转化？
```

```text
请用 metric-definition-reviewer 帮我对账：

运营看板和财务报表的 5 月 GMV 对不上。
运营看板：按下单时间统计，sum(order_amount)，只要求 pay_status = 'paid'
财务报表：按支付时间统计，sum(pay_amount)，排除全额退款和测试账号，按 order_id 取最新一条
明细在 orders.csv
```

```text
请用 metric-definition-reviewer 审查这个指标：

指标：NRR（净收入留存率）
当前口径：本期 MRR / 上期同批客户 MRR，包含扩展收入和降级损失，排除新签合同
使用场景：投资人月报和季度经营分析
疑问：客户升级套餐的扩展收入算不算 NRR？订阅部分取消但仍有剩余席位时如何处理？
```
