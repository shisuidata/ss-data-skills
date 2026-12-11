# table-design-advisor 示例

## 适用场景

需要把临时分析逻辑沉淀成一张可长期维护的数据表。

## 示例输入

```text
请用 table-design-advisor 设计一张表：

场景：渠道投放看板需要每天看新用户注册、首购、7 日转化。
查询维度：日期、渠道、设备。
更新频率：T+1。
执行引擎：Hive/Spark。
```

## 预期输出

```markdown
## 表设计建议

### 表定位

| 项目 | 建议 |
| --- | --- |
| 数仓层级 | ADS |
| 表类型 | 日粒度汇总表 |
| 表粒度 | dt + channel_id + device_type |
| 分区字段 | dt |
| 更新策略 | T+1 覆盖分区 |

### 字段设计

| 字段名 | 类型建议 | 含义 |
| --- | --- | --- |
| dt | string | 统计日期 |
| channel_id | string | 渠道 ID |
| device_type | string | 设备类型 |
| register_user_cnt | bigint | 注册用户数 |
| first_purchase_user_cnt_7d | bigint | 注册后 7 日内首购用户数 |
| first_purchase_rate_7d | decimal | 7 日首购转化率 |

### 风险点

- 7 日转化需要延迟回看，不能只在注册次日一次性固化。
- 渠道归因口径需要先确认首触、末触还是注册来源。
```

## 示例二：用上游数据核算

### 示例输入

```text
请用 table-design-advisor 设计渠道新用户首购汇总表，粒度按 dt、channel_id、device_type、campaign_id。
上游样本：dwd_user_register_d.csv（注册表）、dwd_order_detail_d.csv（订单表，有 etl_time 入仓时间）。
7 日首购，T+1，Hive/Spark。
```

### 预期输出（节选）

先运行（示例数据在 `skills/table-design-advisor/assets/`）：

```bash
python3 scripts/table_check.py grain --csv assets/example_register.csv \
  --dim dt=register_time:day --dim channel_id --dim device_type --dim campaign_id --retention-days 730
python3 scripts/table_check.py lookback --entities assets/example_register.csv --entity-key user_id --entity-time register_time \
  --events assets/example_orders.csv --event-key user_id --event-time pay_time --event-filter pay_status=paid \
  --load-time etl_time --window-days 7
```

```markdown
### 5. 关键口径与设计假设（数据核算）

- 粒度：3,000 个注册用户汇总后 1,729 行，每个 dt 分区 53～62 行，保留两年约 4.2 万行。单分区只有十几 KB，按天分区便于回刷，但写入时要控制每个分区的文件数。
- campaign_id 基本决定 channel_id，只有 spring_sale 同时挂在 ch_feed（38 人）和 ch_kol（37 人）下。按渠道汇总时这个活动会被拆开，归属规则要先定（待确认）。
- device_type 有 60 个用户为空（2%），加工时写成“未知”，字段注释里说明。
- 回刷：T+1 产出时最新分区只有最终 7 日首购的 40%，D+6 才到 96%。订单最晚迟到 4 天入仓，所以每天覆盖重写最近 12 个分区（7 + 4 + 1）。另加 is_mature 字段，看板默认只看已满 7 天的分区。
- 窗口写法：滚动 168 小时 900 人，D0～D6 自然日 864 人，D0～D7 自然日 940 人，最多差 76 人，要和指标定义对齐（待确认）。
- 5 个用户的支付时间早于注册时间，先查时区或注册时间取数，不计入转化。
```

## 使用说明

表设计最重要的是粒度。这个 Skill 会优先逼你说清楚“一行代表什么”。
- 业务规则确定后给出可执行的建表 DDL，未确认的字段在注释里标记。
