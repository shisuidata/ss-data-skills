#!/usr/bin/env python3
"""表设计的数据核算：候选粒度的行数和维度关系、窗口指标与迟到数据需要的回刷分区数（仅依赖 Python 标准库）。

  python3 table_check.py grain --csv dwd_user_register_d.csv --dim dt=register_time:day \\
      --dim channel_id --dim device_type --dim campaign_id --retention-days 730
  python3 table_check.py lookback --entities dwd_user_register_d.csv --entity-key user_id --entity-time register_time \\
      --events dwd_order_detail_d.csv --event-key user_id --event-time pay_time --load-time etl_time --window-days 7

脚本回答“这个粒度在数据上有多少行、维度之间什么关系、每天要回刷几个分区”，
表放哪一层、叫什么、字段怎么设计，仍按 SKILL.md 的设计框架判断。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sskit_viz as viz  # noqa: E402
import sskit_io as sio  # noqa: E402

TIME = sio.TimeParser()
UNITS = ("day", "hour", "week", "month")
NULL = "∅"
FD_TOLERANCE = 0.05  # 违反比例不超过 5% 时，当成“几乎决定”，把违反的值列出来
EXAMPLES = 5


def _emit(result: dict, args: argparse.Namespace, html: str | None) -> int:
    if html and args.html:
        viz.save(args.html, html)
        result["html_report"] = os.path.abspath(args.html)
    text = json.dumps(_round(result), ensure_ascii=False, indent=2)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            handle.write(text)
    print(text)
    return 0


def _round(obj):
    if isinstance(obj, float):
        return round(obj, 6)
    if isinstance(obj, dict):
        return {k: _round(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round(v) for v in obj]
    return obj


def _blank(value: str | None) -> bool:
    return value is None or value.strip().lower() in ("", "null", "\\n", "nan")


def _share(part: float, whole: float) -> float | None:
    return part / whole if whole else None


# ---------------------------------------------------------------------------
# grain：候选粒度
# ---------------------------------------------------------------------------

def parse_dim(text: str) -> dict:
    """col、col:day、name=col:day 三种写法。带时间单位的维度会把时间截断到该单位。"""
    name, _, rest = text.partition("=") if "=" in text else (None, "", text)
    column, _, unit = rest.partition(":")
    column = column.strip()
    if not column:
        raise SystemExit(f"--dim 写法不对：{text}，应为 列名、列名:day 或 名称=列名:day")
    if unit and unit not in UNITS:
        raise SystemExit(f"--dim {text} 的时间单位只能是 {'、'.join(UNITS)}")
    return {"name": (name or column).strip(), "column": column, "unit": unit or None}


def truncate(moment: datetime, unit: str) -> str:
    if unit == "day":
        return moment.strftime("%Y-%m-%d")
    if unit == "hour":
        return moment.strftime("%Y-%m-%d %H:00")
    if unit == "week":
        return (moment - timedelta(days=moment.weekday())).strftime("%Y-%m-%d")
    return moment.strftime("%Y-%m")


def functional_dependencies(dims: list[dict], combos: Counter) -> list[dict]:
    """A 的每个取值是否只对应一个 B。按行数加权统计违反的值，时间维度不参与。"""
    found = []
    candidates = [i for i, d in enumerate(dims) if not d["unit"]]
    reported_pairs = set()
    for i in candidates:
        for j in candidates:
            if i == j:
                continue
            mapping: dict = defaultdict(Counter)
            for combo, count in combos.items():
                if combo[i] == NULL:
                    continue
                mapping[combo[i]][combo[j]] += count
            if len(mapping) < 3:
                continue
            violators = {a: bs for a, bs in mapping.items() if len(bs) > 1}
            rate = len(violators) / len(mapping)
            if rate > FD_TOLERANCE:
                continue
            a, b = dims[i]["name"], dims[j]["name"]
            reverse_exact = (j, i) in reported_pairs
            if not violators and reverse_exact:
                for item in found:
                    if item["from"] == b and item["to"] == a and item["kind"] == "exact":
                        item["kind"] = "one_to_one"
                continue
            if not violators:
                reported_pairs.add((i, j))
            found.append({
                "from": a, "to": b, "kind": "exact" if not violators else "near",
                "from_values": len(mapping), "violating_values": len(violators),
                "examples": [{"value": value, "maps_to": dict(bs.most_common(4))}
                             for value, bs in sorted(violators.items(), key=lambda kv: -sum(kv[1].values()))[:EXAMPLES]],
            })
    return found


def cmd_grain(args: argparse.Namespace) -> int:
    dims = [parse_dim(text) for text in args.dim]
    names = [d["name"] for d in dims]
    if len(set(names)) != len(names):
        raise SystemExit("--dim 名称重复")
    TIME.configure(args.tz)
    combos: Counter = Counter()
    nulls = Counter()
    unparsed = Counter()
    rows = 0
    with sio.open_csv(args.csv) as reader:
        header = reader.fieldnames or []
        missing = [d["column"] for d in dims if d["column"] not in header]
        if missing:
            raise SystemExit(f"CSV 缺少列：{'、'.join(missing)}。现有列：{'、'.join(header)}")
        for row in reader:
            rows += 1
            values = []
            for d in dims:
                raw = row.get(d["column"])
                if _blank(raw):
                    nulls[d["name"]] += 1
                    values.append(NULL)
                    continue
                if d["unit"]:
                    moment = TIME.try_parse(raw)
                    if moment is None:
                        unparsed[d["name"]] += 1
                        values.append(NULL)
                        continue
                    values.append(truncate(moment, d["unit"]))
                else:
                    values.append(raw.strip())
            combos[tuple(values)] += 1
    if not rows:
        raise SystemExit("CSV 没有数据行")

    total = len(combos)
    partition = args.partition or next((d["name"] for d in dims if d["unit"]), None)
    if partition and partition not in names:
        raise SystemExit(f"--partition 必须是某个 --dim 的名称：{partition}")

    dim_stats = []
    for i, d in enumerate(dims):
        counts = Counter()
        for combo, count in combos.items():
            counts[combo[i]] += count
        distinct = len([v for v in counts if v != NULL])
        top_value, top_count = max(((v, c) for v, c in counts.items() if v != NULL), key=lambda kv: kv[1], default=(None, 0))
        without = len({combo[:i] + combo[i + 1:] for combo in combos})
        dim_stats.append({
            "name": d["name"], "column": d["column"], "unit": d["unit"], "distinct": distinct,
            "null_rows": nulls[d["name"]], "unparsed_rows": unparsed[d["name"]],
            "top_value": top_value, "top_share": _share(top_count, rows),
            "rows_without": without, "expansion": _share(total, without),
        })

    per_partition = None
    if partition:
        p = names.index(partition)
        sizes = Counter(combo[p] for combo in combos if combo[p] != NULL)
        values = sorted(sizes.values())
        if values:
            median = values[len(values) // 2] if len(values) % 2 else (values[len(values) // 2 - 1] + values[len(values) // 2]) / 2
            per_partition = {"dim": partition, "partitions": len(values), "min": values[0], "median": median, "max": values[-1],
                             "smallest": min(sizes, key=sizes.get), "largest": max(sizes, key=sizes.get)}
            others = [s["distinct"] + (1 if s["null_rows"] else 0) for s in dim_stats if s["name"] != partition]
            space = math.prod(others) if others else 1
            per_partition["fill_rate"] = _share(median, space)
            row_bytes = args.row_bytes
            per_partition["est_partition_mb"] = median * row_bytes / 1024 ** 2
            if args.retention_days:
                per_partition["est_total_rows"] = median * args.retention_days
                per_partition["est_total_gb"] = median * args.retention_days * row_bytes / 1024 ** 3

    fds = functional_dependencies(dims, combos)
    duplicates = sum(1 for c in combos.values() if c > 1)
    result = {
        "rows": rows, "grain": names, "grain_rows": total, "compression": _share(rows, total),
        "duplicated_grain_values": duplicates, "dims": dim_stats, "partition": per_partition,
        "dependencies": fds, "scale": args.scale,
    }
    result["checks"] = grain_checks(result, args)
    return _emit(result, args, grain_html(result) if args.html else None)


def grain_checks(r: dict, args: argparse.Namespace) -> list[dict]:
    checks = []
    if args.expect_unique:
        if r["duplicated_grain_values"]:
            checks.append({"status": "fail", "title": f"按 {' + '.join(r['grain'])} 不唯一：{viz.fmt_num(r['duplicated_grain_values'])} 个组合出现多行",
                           "detail": "如果这是目标表自己的数据，粒度不成立：要么漏了一个维度，要么上游有重复，先查清再建表。"})
        else:
            checks.append({"status": "pass", "title": f"按 {' + '.join(r['grain'])} 唯一，可以作为主键", "detail": ""})
    elif r["compression"] is not None and r["compression"] < 1.05:
        checks.append({"status": "warn", "title": "这组维度在明细上几乎已经唯一，汇总后行数基本不减少",
                       "detail": f"明细 {viz.fmt_num(r['rows'])} 行，汇总后 {viz.fmt_num(r['grain_rows'])} 行。这其实接近明细粒度，做汇总表的收益很小。"})
    for d in r["dims"]:
        if d["null_rows"]:
            checks.append({"status": "warn", "title": f"{d['name']} 有 {viz.fmt_num(d['null_rows'])} 行为空（{viz.fmt_pct(d['null_rows'] / r['rows'], 1)}），汇总后会形成空值组",
                           "detail": "看板上会显示成空白或 NULL，按维度过滤时容易被漏掉。建议在加工时写成“未知”之类的明确取值，并在字段注释里说明。"})
        if d["unparsed_rows"]:
            checks.append({"status": "warn", "title": f"{d['name']} 有 {viz.fmt_num(d['unparsed_rows'])} 行时间无法解析，被当成空值",
                           "detail": "先统一时间格式，否则这些行会落不到任何分区。"})
        if d["expansion"] and d["expansion"] >= 3 and len(r["dims"]) > 1 and not d["unit"]:
            checks.append({"status": "info", "title": f"加上 {d['name']} 后行数膨胀到 {d['expansion']:.1f} 倍",
                           "detail": f"不含 {d['name']} 时 {viz.fmt_num(d['rows_without'])} 行，含它时 {viz.fmt_num(r['grain_rows'])} 行。确认下游真的按它查询，否则放到更细的表里。"})
    for fd in r["dependencies"]:
        if fd["kind"] == "near":
            sample = "；".join(f"{e['value']} → " + "、".join(f"{k}（{v} 行）" for k, v in e["maps_to"].items()) for e in fd["examples"][:3])
            checks.append({"status": "warn", "title": f"{fd['from']} 几乎决定 {fd['to']}，但有 {fd['violating_values']} 个 {fd['from']} 对应多个 {fd['to']}",
                           "detail": f"{sample}。按 {fd['to']} 汇总时这些 {fd['from']} 会被拆到几个 {fd['to']} 下，归属规则（取首次、取最新、按配置表）要先定。"})
        elif fd["kind"] == "exact":
            checks.append({"status": "info", "title": f"{fd['from']} 决定 {fd['to']}：{fd['to']} 不增加粒度",
                           "detail": f"每个 {fd['from']} 只对应一个 {fd['to']}。{fd['to']} 可以作为属性列放进表里方便过滤，但主键不需要它；这个关系要靠维表或质量规则守住。"})
    p = r["partition"]
    if p:
        if p["est_partition_mb"] < 1:
            checks.append({"status": "info", "title": f"单分区约 {viz.fmt_num(p['median'])} 行、{p['est_partition_mb']:.2f} MB，远小于一个 HDFS 块",
                           "detail": "按天分区方便回刷，可以保留，但写入时要控制每个分区只产出少量文件（例如 coalesce 或 distribute by），否则会积累小文件。"})
        if p["max"] > 3 * max(p["median"], 1):
            checks.append({"status": "warn", "title": f"分区大小不均：最大的 {p['largest']} 有 {viz.fmt_num(p['max'])} 行，中位数 {viz.fmt_num(p['median'])} 行",
                           "detail": "大促或异常日会拖慢这个分区的任务，确认是真实业务波动还是数据问题。"})
    if r["scale"] and r["scale"] > 1:
        checks.append({"status": "info", "title": "输入是抽样数据：组合数按样本计算，全量数据通常更多",
                       "detail": "长尾组合在样本里出现不全，估算的行数和存储是下限。"})
    return checks


def grain_html(r: dict) -> str:
    blocks = []
    tiles = [{"label": "明细行数", "value": viz.fmt_num(r["rows"])},
             {"label": "按候选粒度的行数", "value": viz.fmt_num(r["grain_rows"]),
              "note": f"压缩 {r['compression']:.1f} 倍" if r["compression"] else ""}]
    p = r["partition"]
    if p:
        tiles.append({"label": f"每个 {p['dim']} 分区", "value": viz.fmt_num(p["median"]) + " 行",
                      "note": f"最少 {viz.fmt_num(p['min'])}，最多 {viz.fmt_num(p['max'])}"})
        if p.get("est_total_gb") is not None:
            tiles.append({"label": "保留期内总量（估算）", "value": f"{p['est_total_gb']:.2f} GB", "note": f"{viz.fmt_num(p['est_total_rows'])} 行"})
    blocks.append(viz.section("候选粒度：" + " × ".join(r["grain"]), viz.stat_tiles(tiles)))
    dims = r["dims"]
    business = [d for d in dims if not d["unit"]] or dims
    blocks.append(viz.section(
        "各维度",
        viz.bar_chart([d["name"] for d in business], [d["expansion"] or 1 for d in business],
                      title="去掉这个维度，行数会少多少倍", caption="1 表示这个维度不增加行数；时间维度只列在下表",
                      fmt=lambda v: f"{v:.1f} 倍"),
        viz.table(["维度", "取值数", "空值行", "最大取值占比", "不含它时行数"],
                  [[d["name"], viz.fmt_num(d["distinct"]), viz.fmt_num(d["null_rows"]),
                    viz.fmt_pct(d["top_share"], 1) if d["top_share"] is not None else "—", viz.fmt_num(d["rows_without"])] for d in dims],
                  numeric=(1, 2, 3, 4))))
    if r["dependencies"]:
        label = {"exact": "完全决定", "near": "几乎决定", "one_to_one": "一一对应"}
        blocks.append(viz.section("维度之间的关系", viz.table(
            ["维度", "关系", "维度", "违反的取值"],
            [[fd["from"], label[fd["kind"]], fd["to"], f"{fd['violating_values']} / {fd['from_values']}"] for fd in r["dependencies"]],
            numeric=(3,))))
    items = [{"status": c["status"], "title": c["title"], "detail": c["detail"]} for c in r["checks"]] or \
        [{"status": "pass", "title": "没有发现空维度、归属冲突或明显的膨胀", "detail": ""}]
    blocks.append(viz.section("检查", viz.checklist(items)))
    return viz.html_report("表粒度核算", blocks, subtitle=f"明细 {viz.fmt_num(r['rows'])} 行")


# ---------------------------------------------------------------------------
# lookback：回刷窗口
# ---------------------------------------------------------------------------

def _parse_filters(specs: list[str]) -> list[tuple[str, set]]:
    out = []
    for spec in specs:
        column, sep, values = spec.partition("=")
        if not sep or not column or not values:
            raise SystemExit(f"--event-filter 写法应为 列=值1,值2：{spec}")
        out.append((column.strip(), {v.strip() for v in values.split(",")}))
    return out


def _cumulative(counter: Counter, upto: int) -> list[float]:
    total = sum(counter.values())
    running, out = 0, []
    for k in range(upto + 1):
        running += counter.get(k, 0)
        out.append(running / total if total else 0.0)
    return out


def _cover(counter: Counter, coverage: float) -> int:
    total = sum(counter.values())
    running = 0
    for k in sorted(counter):
        running += counter[k]
        if total and running / total >= coverage - 1e-12:
            return k
    return max(counter) if counter else 0


def cmd_lookback(args: argparse.Namespace) -> int:
    TIME.configure(args.tz)
    if args.window_days < 1:
        raise SystemExit("--window-days 必须大于 0")
    if not 0 < args.coverage <= 1:
        raise SystemExit("--coverage 应在 0 到 1 之间，例如 0.99")

    entities: dict[str, datetime] = {}
    duplicate_entities = bad_entity_time = 0
    with sio.open_csv(args.entities) as reader:
        header = reader.fieldnames or []
        for col in (args.entity_key, args.entity_time):
            if col not in header:
                raise SystemExit(f"{args.entities} 缺少列：{col}。现有列：{'、'.join(header)}")
        for row in reader:
            key, moment = (row.get(args.entity_key) or "").strip(), TIME.try_parse(row.get(args.entity_time))
            if not key or moment is None:
                bad_entity_time += 1
                continue
            if key in entities:
                duplicate_entities += 1
                if moment < entities[key]:
                    entities[key] = moment
            else:
                entities[key] = moment
    if not entities:
        raise SystemExit("主体表没有可用的行（主键或时间为空）")

    filters = _parse_filters(args.event_filter)
    events: dict[str, list[datetime]] = defaultdict(list)
    late = Counter()
    excluded: Counter = Counter()
    excluded_keys: set[str] = set()
    bad_event_time = events_total = orphan_events = 0
    with sio.open_csv(args.events) as reader:
        header = reader.fieldnames or []
        needed = [args.event_key, args.event_time] + ([args.load_time] if args.load_time else []) + [c for c, _ in filters]
        missing = [c for c in needed if c not in header]
        if missing:
            raise SystemExit(f"{args.events} 缺少列：{'、'.join(missing)}。现有列：{'、'.join(header)}")
        for row in reader:
            dropped = [(col, (row.get(col) or "").strip()) for col, values in filters if (row.get(col) or "").strip() not in values]
            if dropped:
                for col, value in dropped:
                    excluded[f"{col}={value or '（空）'}"] += 1
                key = (row.get(args.event_key) or "").strip()
                if key:
                    excluded_keys.add(key)
                continue
            events_total += 1
            moment = TIME.try_parse(row.get(args.event_time))
            key = (row.get(args.event_key) or "").strip()
            if moment is None or not key:
                bad_event_time += 1
                continue
            if args.load_time:
                loaded = TIME.try_parse(row.get(args.load_time))
                if loaded is not None:
                    late[max(0, (loaded.date() - moment.date()).days)] += 1
            if key not in entities:
                orphan_events += 1
                continue
            events[key].append(moment)

    window = timedelta(days=args.window_days)
    lag = Counter()           # 转化事件距主体日期的自然日数（滚动窗口口径）
    before_entity = 0
    conv = {"rolling": 0, "natural_incl": 0, "natural_excl": 0}
    for key, start in entities.items():
        times = sorted(t for t in events.get(key, []))
        if not times:
            continue
        if times[0] < start:
            before_entity += 1
        after = [t for t in times if t >= start]
        if not after:
            continue
        first = after[0]
        days = (first.date() - start.date()).days
        if first < start + window:
            conv["rolling"] += 1
            lag[days] += 1
        if days <= args.window_days - 1:
            conv["natural_incl"] += 1
        if days <= args.window_days:
            conv["natural_excl"] += 1

    filtered = None
    if filters:
        kept_keys = set(events)
        filtered = {"excluded_rows": sum(excluded.values()), "by_value": dict(excluded.most_common()),
                    "entities_only_excluded": len((excluded_keys - kept_keys) & set(entities)),
                    "entities_with_both": len(excluded_keys & kept_keys)}
    max_lag = max(lag) if lag else 0
    curve = _cumulative(lag, args.window_days)
    late_k = _cover(late, args.coverage) if late else 0
    late_max = max(late) if late else 0
    cohort_days = sorted({d.date() for d in entities.values()})
    result = {
        "entities": len(entities), "duplicate_entities": duplicate_entities, "bad_entity_rows": bad_entity_time,
        "events": events_total, "bad_event_rows": bad_event_time, "orphan_events": orphan_events,
        "window_days": args.window_days, "coverage": args.coverage,
        "conversions": {
            "rolling": conv["rolling"], "natural_incl": conv["natural_incl"], "natural_excl": conv["natural_excl"],
            "rate_rolling": _share(conv["rolling"], len(entities)),
        },
        "converted_before_entity": before_entity,
        "lag": {
            "distribution": {str(k): lag.get(k, 0) for k in range(args.window_days + 1)},
            "known_share_by_day": curve,
            "known_at_t_plus_1": curve[0] if curve else None,
            "max_lag_days": max_lag,
        },
        "late_arrival": {
            "distribution": {str(k): v for k, v in sorted(late.items())},
            "days_for_coverage": late_k, "max_days": late_max,
            "share_on_time": _share(late.get(0, 0), sum(late.values())),
        } if args.load_time else None,
        "cohort_range": [cohort_days[0].isoformat(), cohort_days[-1].isoformat()],
        "filtered_out": filtered,
    }
    exact = max_lag + late_max + 1
    covered = max_lag + late_k + 1
    result["recommendation"] = {
        "overwrite_partitions_exact": exact,
        "overwrite_partitions_coverage": covered,
        "immature_partitions": args.window_days,
        "final_after_partitions": exact,
        "formula": "窗口内最大滞后天数 + 迟到天数 + 1（T+1 当天的分区）",
        "maturity_note": f"窗口走完（最近 {args.window_days} 个分区之外）不等于数字不再变：迟到数据会让最近 {exact} 个分区继续被回刷。"
                         f"成熟标记按 {exact} 个分区定义，或在质量规则里允许这段时间内的变化。"
                         f"稳定性检查放在刚滑出回刷范围的那个分区上（最后一次重写前后比对），不要对回刷范围内的分区告警",
    }
    result["checks"] = lookback_checks(result, args)
    return _emit(result, args, lookback_html(result) if args.html else None)


def lookback_checks(r: dict, args: argparse.Namespace) -> list[dict]:
    checks = []
    lag, rec = r["lag"], r["recommendation"]
    if lag["known_at_t_plus_1"] is not None and lag["known_at_t_plus_1"] < 0.95:
        checks.append({"status": "warn", "title": f"T+1 产出时，最新分区只有最终 {r['window_days']} 日转化的 {viz.fmt_pct(lag['known_at_t_plus_1'], 0)}",
                       "detail": f"只追加不回刷的话，最近 {r['window_days']} 个分区的转化率会被系统性低估。每天至少覆盖重写最近 {rec['overwrite_partitions_exact']} 个分区，"
                                 f"并在表里加“窗口是否已满”的标记（例如 is_mature），看板默认只展示已满的分区。"})
    c = r["conversions"]
    if c["rolling"] != c["natural_incl"] or c["rolling"] != c["natural_excl"]:
        checks.append({"status": "info", "title": f"“{r['window_days']} 日”的写法会影响结果：滚动 {r['window_days'] * 24} 小时 {viz.fmt_num(c['rolling'])} 人，"
                                                  f"D0～D{r['window_days'] - 1} 自然日 {viz.fmt_num(c['natural_incl'])} 人，D0～D{r['window_days']} 自然日 {viz.fmt_num(c['natural_excl'])} 人",
                       "detail": "表里用哪种窗口要和指标定义一致，并写进字段注释；口径不清楚时转 metric-definition-reviewer。"})
    if r["converted_before_entity"]:
        checks.append({"status": "warn", "title": f"{viz.fmt_num(r['converted_before_entity'])} 个主体在主体时间之前就有事件",
                       "detail": "例如注册前就有支付。可能是时区不一致、主体时间取错（应取首次注册），或者账号合并。这些事件没有计入转化。"})
    if r["duplicate_entities"]:
        checks.append({"status": "warn", "title": f"主体表有 {viz.fmt_num(r['duplicate_entities'])} 行主键重复，按最早时间计算",
                       "detail": "主体表粒度应是一行一个主体，重复说明上游有重复注册或重复上报。"})
    if r["orphan_events"]:
        checks.append({"status": "info", "title": f"{viz.fmt_num(r['orphan_events'])} 条事件的主键不在主体表里",
                       "detail": "可能是主体表只截取了一段时间，或者事件表包含老用户。"})
    late = r["late_arrival"]
    if late and late["max_days"] > 0:
        checks.append({"status": "warn" if late["days_for_coverage"] > 0 else "info",
                       "title": f"{viz.fmt_pct(1 - (late['share_on_time'] or 0), 1)} 的事件晚于发生当天入仓，最晚 {late['max_days']} 天",
                       "detail": f"覆盖 {viz.fmt_pct(r['coverage'], 0)} 的事件需要多等 {late['days_for_coverage']} 天，完全覆盖需要 {late['max_days']} 天。"
                                 f"事件表本身按事件时间分区时，也要回刷最近 {late['max_days'] + 1} 个分区。"})
    f = r.get("filtered_out")
    if f and f["excluded_rows"]:
        parts = "、".join(f"{k} {viz.fmt_num(v)} 条" for k, v in f["by_value"].items())
        checks.append({"status": "info", "title": f"--event-filter 排除了 {viz.fmt_num(f['excluded_rows'])} 条事件：{parts}",
                       "detail": f"{viz.fmt_num(f['entities_only_excluded'])} 个主体只有被排除的事件，{viz.fmt_num(f['entities_with_both'])} 个主体两种都有"
                                 "（例如先取消后又支付）。这些事件是否计入、按哪一笔算首单，要写进口径并和业务确认。"})
    if late and late["max_days"] > 0 and r["recommendation"]["final_after_partitions"] > r["window_days"]:
        checks.append({"status": "info", "title": f"窗口走完后，最近 {r['recommendation']['final_after_partitions']} 个分区仍会因迟到数据变化",
                       "detail": r["recommendation"]["maturity_note"]})
    for key, label in (("bad_entity_rows", "主体表"), ("bad_event_rows", "事件表")):
        if r[key]:
            checks.append({"status": "warn", "title": f"{label}有 {viz.fmt_num(r[key])} 行主键或时间为空、无法解析，已跳过", "detail": ""})
    return checks


def lookback_html(r: dict) -> str:
    rec, lag = r["recommendation"], r["lag"]
    blocks = [viz.callout(
        "warning" if (lag["known_at_t_plus_1"] or 1) < 0.95 else "info",
        f"每天覆盖重写最近 {rec['overwrite_partitions_exact']} 个分区",
        f"计算方式：{rec['formula']}。只要求覆盖 {viz.fmt_pct(r['coverage'], 0)} 的迟到数据时是 {rec['overwrite_partitions_coverage']} 个。")]
    tiles = [{"label": "主体数", "value": viz.fmt_num(r["entities"]), "note": f"{r['cohort_range'][0]} ~ {r['cohort_range'][1]}"},
             {"label": f"{r['window_days']} 日内转化（滚动）", "value": viz.fmt_num(r["conversions"]["rolling"]),
              "note": viz.fmt_pct(r["conversions"]["rate_rolling"], 1) if r["conversions"]["rate_rolling"] is not None else ""},
             {"label": "T+1 时已知的转化", "value": viz.fmt_pct(lag["known_at_t_plus_1"], 0) if lag["known_at_t_plus_1"] is not None else "—"}]
    blocks.append(viz.section("概览", viz.stat_tiles(tiles)))
    days = [f"D+{k}" for k in range(len(lag["known_share_by_day"]))]
    blocks.append(viz.section(
        "分区多久才算完整",
        viz.bar_chart(days, lag["known_share_by_day"], title="产出后第 k 天，分区里已有的转化占最终值的比例",
                      caption="D+0 是 T+1 首次产出的那天", fmt=lambda v: viz.fmt_pct(v, 0)),
        viz.table(["转化发生在主体之后第几天", "转化数"], [[k, viz.fmt_num(v)] for k, v in lag["distribution"].items()], numeric=(1,))))
    late = r["late_arrival"]
    if late:
        blocks.append(viz.section("迟到数据", viz.table(
            ["入仓比发生晚几天", "事件数"], [[k, viz.fmt_num(v)] for k, v in late["distribution"].items()], numeric=(1,))))
    items = [{"status": c["status"], "title": c["title"], "detail": c["detail"]} for c in r["checks"]] or \
        [{"status": "pass", "title": "没有发现需要回刷的滞后或迟到数据", "detail": ""}]
    blocks.append(viz.section("检查", viz.checklist(items)))
    return viz.html_report("回刷窗口核算", blocks, subtitle=f"{r['window_days']} 日窗口 · {viz.fmt_num(r['entities'])} 个主体")


def main() -> int:
    parser = argparse.ArgumentParser(description="表设计的数据核算（拾穗数据技能库）")
    sub = parser.add_subparsers(dest="command", required=True)

    g = sub.add_parser("grain", help="在上游明细上核算候选粒度：行数、膨胀、维度关系、分区大小")
    g.add_argument("--csv", required=True, help="上游明细 CSV（UTF-8 或 GBK），或目标表的样本")
    g.add_argument("--dim", action="append", default=[], required=True, help="粒度维度，可重复。写法：列名、列名:day、名称=列名:day（单位 day/hour/week/month）")
    g.add_argument("--partition", help="分区维度的名称，默认取第一个带时间单位的维度")
    g.add_argument("--expect-unique", action="store_true", help="输入是目标表自己的数据，检查这组维度是否唯一")
    g.add_argument("--row-bytes", type=float, default=200, help="目标表每行大约多少字节，用于估算存储，默认 200")
    g.add_argument("--retention-days", type=int, help="保留天数，用于估算总量")
    g.add_argument("--scale", type=float, default=1, help="输入是抽样时填全量与样本的倍数，只用于提示")
    g.add_argument("--tz", default="+08:00", help="业务时区，带时区的时间会换算到这里，默认 +08:00")
    g.add_argument("--html", help="输出 HTML 报告路径")
    g.add_argument("--json", help="同时把 JSON 写入文件")
    g.set_defaults(func=cmd_grain)

    lb = sub.add_parser("lookback", help="窗口指标和迟到数据需要每天回刷多少个分区")
    lb.add_argument("--entities", required=True, help="主体表 CSV，例如注册表，一行一个主体")
    lb.add_argument("--entity-key", required=True, help="主体主键，例如 user_id")
    lb.add_argument("--entity-time", required=True, help="主体时间，例如 register_time，决定落在哪个分区")
    lb.add_argument("--events", required=True, help="事件表 CSV，例如订单表")
    lb.add_argument("--event-key", required=True, help="事件表里关联主体的列")
    lb.add_argument("--event-time", required=True, help="事件发生时间，例如 pay_time")
    lb.add_argument("--event-filter", action="append", default=[], help="只看满足条件的事件：列=值1,值2，可重复")
    lb.add_argument("--load-time", help="事件入仓时间列，用于统计迟到数据")
    lb.add_argument("--window-days", type=int, default=7, help="转化窗口天数，默认 7")
    lb.add_argument("--coverage", type=float, default=0.99, help="迟到数据要覆盖的比例，默认 0.99")
    lb.add_argument("--tz", default="+08:00", help="业务时区，带时区的时间会换算到这里，默认 +08:00")
    lb.add_argument("--html", help="输出 HTML 报告路径")
    lb.add_argument("--json", help="同时把 JSON 写入文件")
    lb.set_defaults(func=cmd_lookback)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(sio.run_cli(main))
