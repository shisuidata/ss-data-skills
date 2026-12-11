# metric-definition-reviewer 示例

## 适用场景

团队要定义或修改指标，需要提前检查口径漏洞和边界条件。

## 示例输入

```text
请用 metric-definition-reviewer 审查这个指标：

指标：新用户 7 日首购转化率
当前口径：注册后 7 天内完成支付的新用户数 / 新注册用户数
使用场景：渠道投放看板
疑问：退款订单要不要算转化？
```

## 预期输出

```markdown
## 指标口径审查

### 审查结论

当前口径方向可用，但退款、时间窗口和去重规则未定义，直接用于渠道投放看板会带来口径争议。

### 推荐定义

| 项目 | 内容 |
| --- | --- |
| 统计对象 | 新注册用户 |
| 时间口径 | 注册成功时间起 7 个自然日内 |
| 分子 | 7 日内至少一次支付成功的新用户数 |
| 分母 | 统计周期内新注册用户数 |
| 去重规则 | 按 user_id 去重 |
| 退款处理 | 建议分主口径和净转化口径分别展示 |

### 待确认问题

- 注册后 7 天是滚动 168 小时还是 7 个自然日？
- 支付成功后全额退款是否要从主指标中剔除？
- 测试账号、内部账号是否排除？
```

## 示例二：口径对账

### 示例输入

```text
请用 metric-definition-reviewer 帮我对账：

运营看板和财务报表的 5 月 GMV 对不上。
运营看板：按下单时间统计，sum(order_amount)，只要求 pay_status = 'paid'
财务报表：按支付时间统计，sum(pay_amount)，排除全额退款和测试账号，按 order_id 取最新一条
明细在 orders.csv
```

### 预期输出

先把两套口径写成 `spec.json`（就是 `skills/metric-definition-reviewer/assets/example_spec.json`），再运行：

```bash
python3 scripts/metric_diff.py reconcile --spec assets/example_spec.json --csv assets/example_orders.csv --html reconcile.html
```

```markdown
## 指标口径对账

### 1. 结论

财务报表 51,610 元，比运营看板 60,960 元低 9,350 元（−15.3%）。最大来源是“排除全额退款”，占 47%。

### 2. 数据检查

- 财务口径的 `refund_status NOT IN ('full')` 会把 3 行 refund_status 为空的订单一起排除。这 3 单没有退款，大概率不该排除，需要确认。
- 明细里有 8 行 order_id 重复（同一订单被重复上报），运营看板没有去重。

### 3. 差异拆解

| 规则 | 运营看板 | 财务报表 | 分摊贡献 | 占比 |
| --- | --- | --- | --- | --- |
| 排除全额退款 | 不限制 | refund_status 不属于 [full] | −4,430 | 47% |
| 去重 | 不去重 | 按 order_id 去重，保留 updated_at 最新一条 | −2,025 | 22% |
| 排除测试账号 | 不限制 | is_test 等于 0 | −2,010 | 21% |
| 聚合方式 | sum(order_amount) | sum(pay_amount) | −940 | 10% |
| 时间口径 | 按 create_time | 按 pay_time | +55 | −1% |

各条相加等于 −9,350。单独切换各条规则的影响相加是 −9,430，差的 80 来自同时满足几条规则的订单（例如测试账号用了优惠券）。

### 4. 核对样本

- 排除全额退款：移出 15 单，其中 12 单 refund_status = full，3 单为空（如 o00205）
- 时间口径：4/30 深夜下单、5/1 支付的 5 单移入；5/31 深夜下单、6/1 支付的 4 单移出

### 5. 建议与待确认问题

- 空 refund_status 的 3 单：财务口径改成 `(refund_status IS NULL OR refund_status <> 'full')` 后，这 3 单的实付 1,230 元会算回来，需要财务确认
- 重复上报的 8 行是数据问题，两边都应该去重，建议转 `data-quality-rule-generator` 加唯一性校验
- 下单金额和实付金额是两个不同的指标，看板上应写清楚，不建议强行统一

报告文件：reconcile.html
```

## 使用说明

指标口径一旦进入看板，后续修改成本很高。这个 Skill 应该尽量在开发前使用。
- 口径要被 SQL、质量规则或文档复用时，按 `skills/metric-definition-reviewer/assets/metric_template.yaml` 输出机器可读定义。
