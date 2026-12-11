# 核算输入格式

`postmortem.py` 有两个子命令：`impact` 对比修复前后两版数据，`timeline` 算时长和暴露窗口。输入都是 CSV 或 TSV，编码（UTF-8、GBK）和分隔符自动识别。

## impact：修复前后两版数据

两份导出，粒度和列一致：

- 修复前：事故期间看板或报表上的数（错误版本）。看板通常有导出或快照；没有的话，用修复前的 SQL 在同一份数据上重跑一遍。
- 修复后：用修复后的 SQL 重算的结果，日期范围要比报告的影响范围前后各多取几天，才能看出影响是不是只在报告的那几天。

```csv
dt,channel,category,gmv,orders
2026-05-20,ch_a,服饰,215400.50,1180
```

`--key` 写粒度列（可重复），`--metric` 写指标列（可重复，第一个是主指标）。报告里有估计的偏差和范围时，用 `--claimed -0.18` 和 `--reported-scope dt=2026-05-20` 传进去，脚本会在报告范围内对比，并指出范围外是否也有差异。

输出里的 `diff` 是修复前减修复后，`rel` 是相对修复后的比例，`rel_before` 是相对修复前的比例，负数表示少算。报告里的“少算 X%”可能用了任意一个基数，也可能对比的是另一个系统，核对时两个都看。

给了 `--reported-scope` 时，`reported_scope.dimensions` 是报告范围内按其余维度的拆分。多天数据里差额的集中度会被没受影响的日期稀释，验证根因时看范围内的拆分。

## timeline：时间线

一行一个事件：

```csv
time,event,kind
2026-05-19 22:00,订单系统上线 partial_refund 状态,occur
2026-05-21 06:30,05-20 分区产出，看板刷新,publish
2026-05-21 10:20,运营反馈看板 GMV 与订单后台不一致,detect
```

| `kind` | 含义 | 认得的写法 |
| --- | --- | --- |
| `occur` | 问题被引入（上游变更、代码发布） | occur、start、发生、引入、变更、发布 |
| `publish` | 错误数据产出、对用户可见 | publish、produce、产出、上线、可见 |
| `detect` | 被发现 | detect、alert、report、发现、告警、反馈 |
| `locate` | 定位到原因 | locate、diagnose、root_cause、定位 |
| `fix` | 修复、补数、回滚 | fix、mitigate、backfill、修复、补数、回滚 |
| `recover` | 确认恢复 | recover、resolve、verify、恢复、确认恢复 |
| `notify` | 通知业务方 | notify、announce、通知、同步、公告 |

其他写法和空值都算 `other`，只出现在时间线里，不参与计算。时间为空的事件会列为“没有时间”。

### 时长怎么算

| 时长 | 起点 | 终点 |
| --- | --- | --- |
| 发现时长 | 最早的 occur，没有时取最早的 publish | 最早的 detect |
| 最近一次错误产出到发现 | detect 之前最晚的 publish | 最早的 detect |
| 定位时长 | detect | 最早的 locate |
| 修复时长 | locate，没有时取 detect | 最晚的 fix |
| 恢复时长 | detect | 最早的 recover |
| 错误数据暴露时长 | 最早的 publish，没有时取 occur | 最早的 recover |
| 发现到通知 | detect | 最早的 notify |

起点或终点缺失时写“待确认”。publish 一般从调度日志里查错误分区的产出时间；occur 从上游变更记录里查。

按天产出的数据，两种发现时长都要写：从 occur 算说明问题潜伏了多久，从最近一次产出算说明监控快不快。

## 看到错误数据的人

`--access-log` 传受影响看板的访问日志，格式和 `dashboard-reviewer` 的访问日志一样（`event_time`、`user_id`、`event`、`module`，角色列用 `--role-col` 指定）。脚本列出暴露窗口内打开或导出过的人，导出过的排在前面。

每个时长都带 `from_event`、`from_time`、`to_event`、`to_time`，写复盘时照抄起止事件，不要自己推断它属于哪个分区。

暴露窗口默认从最早的 publish（没有时取 occur）到最早的 recover。窗口内有多次 publish 时，`exposure.segments` 按每次产出切段，列出每段谁打开、谁导出，每段看到的是不同版本的数据，偏差用 `impact` 的按日期差额对应。

这些情况要手动指定窗口：

- 修复只覆盖了部分受影响分区（`impact` 发现的受影响日期比补数范围多）：没补的分区还在暴露，`--exposure-to` 写到补完的时间或现在，并在复盘里写明暴露还没结束。
- 多个看板、只有部分时段受影响：用 `--exposure-from`、`--exposure-to` 指定。

访问日志只能说明谁看过，不能说明谁用错数做了决策。名单是“受影响的决策”的排查起点，要逐个确认。
