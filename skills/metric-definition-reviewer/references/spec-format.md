# 口径定义格式

`metric_diff.py reconcile` 读一份 JSON，里面写两套或多套口径。示例见 `assets/example_spec.json`。

```json
{
  "metric": "5 月 GMV",
  "unit": "元",
  "definitions": {
    "运营看板": {
      "value": {"agg": "sum", "column": "order_amount"},
      "time": {"column": "create_time", "start": "2026-05-01", "end": "2026-05-31", "tz": "+08:00"},
      "filters": [{"name": "支付成功", "column": "pay_status", "op": "in", "value": ["paid"]}]
    },
    "财务报表": {
      "value": {"agg": "sum", "column": "pay_amount"},
      "time": {"column": "pay_time", "start": "2026-05-01", "end": "2026-05-31", "tz": "+08:00"},
      "filters": [
        {"name": "支付成功", "column": "pay_status", "op": "in", "value": ["paid"]},
        {"name": "排除全额退款", "column": "refund_status", "op": "not_in", "value": ["full"]},
        {"name": "排除测试账号", "column": "is_test", "op": "eq", "value": 0}
      ],
      "dedup": {"keys": ["order_id"], "order_by": "updated_at", "keep": "last"}
    }
  }
}
```

## 顶层

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `metric` | 否 | 指标名，用在报告标题 |
| `unit` | 否 | 单位，例如“元”“单” |
| `definitions` | 是 | 口径名到口径定义的映射。第一个是基准口径，也可以用 `--base` 指定 |

## 一套口径

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `value` | 二选一 | 非比率指标的聚合方式 |
| `numerator` + `denominator` | 二选一 | 比率指标的分子和分母，各自是一个聚合方式，可以带自己的 `filters` |
| `filters` | 否 | 过滤规则数组，对整套口径生效（比率指标同时作用于分子和分母） |
| `time` | 否 | 时间窗口 |
| `dedup` | 否 | 去重规则 |

同一份 JSON 里的口径要么都是比率，要么都不是。

比率指标的写法。`filters` 同时作用于分子和分母，分子、分母各自的条件写在自己的 `filters` 里：

```json
{
  "time": {"column": "order_time", "start": "2026-05-01", "end": "2026-05-31", "tz": "+08:00"},
  "filters": [{"name": "排除内部渠道", "column": "channel", "op": "ne", "value": "内部"}],
  "numerator": {"agg": "count_distinct", "column": "user_id",
                "filters": [{"name": "支付成功", "column": "status", "op": "in", "value": ["paid"]}]},
  "denominator": {"agg": "count_distinct", "column": "user_id"}
}
```

SQL 里 `count(DISTINCT CASE WHEN status = 'paid' THEN user_id END)` 这种写法，对应分子的 `filters`；`WHERE` 里的条件对应顶层 `filters`。

### 聚合方式

| `agg` | 说明 |
| --- | --- |
| `count` | 行数，不需要 `column` |
| `count_distinct` | `column` 去重计数，空值不计 |
| `sum` | `column` 求和，空值按 0，非数字跳过并提示 |

### 过滤规则

```json
{"name": "排除全额退款", "column": "refund_status", "op": "not_in", "value": ["full"]}
```

- `op`：`eq`、`ne`、`in`、`not_in`、`gt`、`gte`、`lt`、`lte`、`null`、`not_null`。
- `name` 是对账时的规则名。**两套口径里同名的规则会被当成同一条规则的两个版本**，只在一边出现的规则，另一边按“不限制”处理。所以要对比的规则请起相同的名字，不相关的规则不要重名。
- 判断按 SQL 语义：空值和任何值比较都不成立，`ne` 和 `not_in` 也会把空值行排除。只有空字符串、`NULL`、`\N`、`NaN` 算空值，`none`、`n/a` 这类当成普通取值。
- 文本按原样比较，不忽略大小写。数字比较（`gt` 等）把取值转成数字，转不了的行不通过。

### 时间窗口

```json
{"column": "pay_time", "start": "2026-05-01", "end": "2026-05-31", "tz": "+08:00"}
```

- `start` 含当天。`end` 只写日期时含整天，写到时分秒时含这一刻。
- `tz` 是判断窗口用的业务时区，默认 `+08:00`。带时区的时间（`Z`、`+00:00`、Unix 时间戳）先换算到这个时区；不带时区的时间视为已经是这个时区。
- 时间无法解析的行不落在任何窗口里，报告会提示行数。

### 去重

```json
{"keys": ["order_id"], "order_by": "updated_at", "keep": "last"}
```

- 去重在过滤之前做：同一个键只保留一行，再判断这一行是否满足口径。这和 SQL 里先 `row_number()` 取一条再过滤一致。
- `order_by` 优先按时间比较，解析不了时按文本比较。不写 `order_by` 时按文件里的先后顺序。
- `keep`：`last`（默认）保留最新或最后一条，`first` 保留最早或第一条。
- 也可以只写键：`"dedup": ["order_id"]`。

## 差异怎么拆

两套口径之间每一条不同的规则是一个差异来源：同名过滤规则、时间窗口、去重、聚合方式（比率指标分别看分子和分母）。规则完全相同的部分先统一应用，不参与拆分。

- **单独切换**：只把这一条规则从基准口径换成目标口径，结果变化多少。
- **分摊贡献**：Shapley 值，即这条规则在所有切换顺序下的平均边际影响。各条相加正好等于总差异。
- 两者不一致，说明有的行同时被几条规则影响（例如测试账号的订单也退款了），这时以分摊贡献为准。

不同的规则最多 10 条。超过时先合并同类规则，或者分几轮对账。

## 数据要求

- 一行一条记录的明细，UTF-8 或 GBK。比率指标的分子分母要在同一张表里，跨表的先在仓库里 join 成宽表。
- 脚本把明细读进内存，百万行以内直接跑。更大的先按天分区抽一天对账，或者在仓库里按规则组合预聚合。
