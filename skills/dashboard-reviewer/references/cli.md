# 命令行参数

这份文档由脚本的参数定义生成，修改参数后请重新生成，不要手改。所有脚本都把结果以 JSON 打印到标准输出。只依赖 Python 3.9+ 标准库，Windows 上把 `python3` 换成 `python` 或 `py -3`。

## `dashboard_kit.py review`

结构审查并生成改版原型

| 参数 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `--spec` | 是 | — | 看板描述 JSON，见 references/spec-format.md |
| `--html` | 否 | — | 输出改版原型 HTML |
| `--json` | 否 | — | 同时把 JSON 写入文件 |

## `dashboard_kit.py usage`

分析访问日志：活跃趋势、刷新前访问、模块与筛选使用、导出

| 参数 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `--log` | 是 | — | 访问日志 CSV，一行一个事件，格式见 references/usage-log.md |
| `--spec` | 否 | — | 看板描述 JSON，用来找出没人用的模块和筛选项，并读取刷新时间 |
| `--time-col` | 否 | event_time | 事件时间列，默认 event_time |
| `--user-col` | 否 | user_id | 用户列，默认 user_id |
| `--event-col` | 否 | event | 事件类型列，默认 event；没有这一列时全部按打开处理 |
| `--module-col` | 否 | module | 模块列，默认 module |
| `--detail-col` | 否 | detail | 筛选字段或下钻维度列，默认 detail |
| `--role-col` | 否 | — | 用户角色或部门列 |
| `--refresh` | 否 | — | 每日刷新时间，例如 09:00；默认从 spec 的 refresh 里读 |
| `--session-gap` | 否 | 30 | 同一用户两次事件相隔多少分钟算新会话，默认 30 |
| `--tz` | 否 | +08:00 | 业务时区，带时区的时间会换算到这里，默认 +08:00 |
| `--html` | 否 | — | 输出 HTML 报告路径 |
| `--json` | 否 | — | 同时把 JSON 写入文件 |
