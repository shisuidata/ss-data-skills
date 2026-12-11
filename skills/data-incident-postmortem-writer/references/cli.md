# 命令行参数

这份文档由脚本的参数定义生成，修改参数后请重新生成，不要手改。所有脚本都把结果以 JSON 打印到标准输出。只依赖 Python 3.9+ 标准库，Windows 上把 `python3` 换成 `python` 或 `py -3`。

## `postmortem.py impact`

对比修复前后两版数据：精确差额、按维度分布、实际受影响的分区

| 参数 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `--before` | 是 | — | 修复前（错误）版本的导出 CSV |
| `--after` | 是 | — | 修复后版本的导出 CSV，粒度和列与修复前一致 |
| `--key`（可重复） | 是 | — | 粒度列，可重复，例如 --key dt --key channel |
| `--metric`（可重复） | 是 | — | 指标列，可重复；第一个是主指标 |
| `--claimed` | 否 | — | 报告里说的偏差（相对修复后），例如少算 18% 写 -0.18 |
| `--reported-scope` | 否 | — | 报告里说的影响范围，写成 列名=值1,值2，例如 dt=2026-05-20 |
| `--tolerance` | 否 | 0.005 | 差额绝对值小于它当成没变，默认 0.005 |
| `--html` | 否 | — | 输出 HTML 报告路径 |
| `--json` | 否 | — | 同时把 JSON 写入文件 |

## `postmortem.py timeline`

计算发现、定位、修复、恢复时长和暴露窗口，有访问日志时列出看到错误数据的人

| 参数 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `--timeline` | 是 | — | 时间线 CSV，一行一个事件，格式见 references/timeline-format.md |
| `--time-col` | 否 | time | 时间列，默认 time |
| `--event-col` | 否 | event | 事件描述列，默认 event |
| `--kind-col` | 否 | kind | 事件类型列，默认 kind |
| `--access-log` | 否 | — | 受影响看板的访问日志 CSV，格式同 dashboard-reviewer 的访问日志 |
| `--log-time-col` | 否 | event_time | 访问日志的时间列，默认 event_time |
| `--log-user-col` | 否 | user_id | 访问日志的用户列，默认 user_id |
| `--log-event-col` | 否 | event | 访问日志的事件类型列，默认 event |
| `--log-module-col` | 否 | module | 访问日志的模块列，默认 module |
| `--role-col` | 否 | — | 访问日志里的角色列 |
| `--exposure-from` | 否 | — | 暴露窗口开始时间，默认取时间线里最早的 publish，没有时取 occur |
| `--exposure-to` | 否 | — | 暴露窗口结束时间，默认取时间线里最早的 recover |
| `--tz` | 否 | +08:00 | 业务时区，带时区的时间会换算到这里，默认 +08:00 |
| `--html` | 否 | — | 输出 HTML 报告路径 |
| `--json` | 否 | — | 同时把 JSON 写入文件 |
