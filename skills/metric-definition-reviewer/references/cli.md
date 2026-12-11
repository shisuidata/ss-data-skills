# 命令行参数

这份文档由脚本的参数定义生成，修改参数后请重新生成，不要手改。所有脚本都把结果以 JSON 打印到标准输出。只依赖 Python 3.9+ 标准库，Windows 上把 `python3` 换成 `python` 或 `py -3`。

## `metric_diff.py reconcile`

在同一份明细上按多套口径计算，把差异拆到每条规则

| 参数 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `--spec` | 是 | — | 口径定义 JSON（见 references/spec-format.md） |
| `--csv` | 是 | — | 明细 CSV，每行一条记录，UTF-8 或 GBK |
| `--base` | 否 | — | 基准口径名称，默认取 definitions 里的第一个 |
| `--name` | 否 | — | 报告标题里的指标名，默认取 spec 的 metric |
| `--html` | 否 | — | 输出 HTML 报告路径 |
| `--json` | 否 | — | 同时把 JSON 写入文件 |
