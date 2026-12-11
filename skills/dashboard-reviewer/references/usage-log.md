# 访问日志格式

`dashboard_kit.py usage` 读一份 CSV 或 TSV，一行一个事件。编码（UTF-8、GBK）和分隔符自动识别。

| 列 | 默认列名 | 必填 | 说明 |
| --- | --- | --- | --- |
| 事件时间 | `event_time` | 是 | `YYYY-MM-DD HH:MM:SS`、ISO 8601 带时区、Unix 时间戳都可以。带时区的会换算到 `--tz`（默认 `+08:00`） |
| 用户 | `user_id` | 是 | 账号、工号或脱敏 ID，同一人要始终用同一个值 |
| 事件类型 | `event` | 否 | 打开、筛选、下钻、导出，写法见下表。没有这一列时全部按打开处理 |
| 模块 | `module` | 否 | 事件发生在哪个图表或卡片上，名字要和看板描述里 `modules[].name` 一致，才能找出没人用的模块 |
| 明细 | `detail` | 否 | 筛选事件写筛选字段，下钻事件写下钻到的维度。筛选字段要和看板描述的 `filters` 一致 |
| 角色 | 用 `--role-col` 指定 | 否 | 部门、岗位或角色。指定后会按角色看谁不再来、谁在导出 |

列名不同时用 `--time-col`、`--user-col`、`--event-col`、`--module-col`、`--detail-col` 指定。

## 事件类型的写法

| 归为 | 认得的写法（不区分大小写） |
| --- | --- |
| 打开 | view、open、visit、pageview、page_view、打开、查看、访问、浏览，以及空值 |
| 筛选 | filter、筛选、过滤 |
| 下钻 | drill、drilldown、drill_down、下钻、钻取 |
| 导出 | export、download、导出、下载 |

其他写法（比如点赞、分享、订阅）归为 `other`，计入会话，但不计入筛选、下钻和导出。

## 会话和时间窗

- 同一用户两次事件相隔超过 `--session-gap` 分钟（默认 30）算新会话。“刷新前打开”“会话里有导出”都按会话算。
- 周按周一开始。最后一周只覆盖到周四或更早时不算完整周，不参与前后对比。
- 前后对比取最早和最近各 N 周，N = 完整周数的一半，最多 4 周。日志不足两周时结论不可靠。
- 刷新时间默认从看板描述的 `refresh` 字段里读第一个 `HH:MM`，比如 `T+1，每天 09:00 更新` 读出 09:00，`每天 9 点`、`8点半` 也认得；读不到或不对时用 `--refresh 09:00` 指定。

## 输出里容易混的字段

| 字段 | 单位 |
| --- | --- |
| `trend.early_users`、`trend.late_users` | 最早、最近 N 周的平均周活跃人数 |
| `users_detail.early_window_users`、`retained_from_early` | 最早 N 周来过的去重人数，以及其中最近 N 周还来的人数 |
| `roles[].users`、`early_users`、`late_users` | 该角色的去重人数（全部、最早 N 周、最近 N 周） |
| `roles[].sessions`、`early_sessions`、`late_sessions` | 该角色的会话数 |
| `exports.sessions`、`by_module`、`by_role` | 都是会话数，一个会话从同一模块导出多次只算一次 |
| `filters`、`drills` | 事件次数 |
| `always_logged_modules` | 出现在 95% 以上会话里的模块，通常是页面打开时自动记录的 |

## 埋点口径

模块事件有两种记法：页面加载时把可见模块都记一次（曝光），或者用户点开、悬停、展开时才记（点击）。脚本分不出来，解读前要问清：

- 某个模块出现在几乎每个会话里，多半是曝光记录或页面打开本身，它的使用率不说明用户真的在看。
- 首屏以下的模块如果只在滚动到可见时才记曝光，0 次可能说明没人往下翻，而不是模块本身没用。
- 日志里完全没有模块、筛选或下钻事件时，脚本不会把它们列为没人用，而是提示“日志里没有……事件”。这时相关结论写“日志未记录”。

## 从哪里拿日志

- 自建 BI 或数据门户：埋点表、Nginx 访问日志按看板 URL 过滤。
- 商业 BI 一般有审计日志或使用统计，能导出到“谁、什么时候、看了哪个报表”。模块级和导出事件要看产品是否记录，没有的话只分析打开。
- 只有打开记录时脚本照常运行，但模块、筛选和导出相关的结论都会缺失，报告里要写明。

## 示例

`assets/example_access_log.csv` 是电商经营日看板 12 周的模拟日志，配合 `assets/example_spec.json` 使用：

```bash
python3 scripts/dashboard_kit.py usage --log assets/example_access_log.csv --spec assets/example_spec.json --role-col role --html usage.html
```

Windows 上把 `python3` 换成 `python` 或 `py -3`。
