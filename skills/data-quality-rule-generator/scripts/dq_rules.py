#!/usr/bin/env python3
"""数据质量规则生成器：从表结构 JSON、eda.py 体检结果或样本 CSV 生成规则，输出 SQL、dbt、Great Expectations（仅依赖 Python 标准库）。

  python3 dq_rules.py generate --schema table.json --sql rules.sql --dbt schema.yml --ge suite.json
  python3 dq_rules.py generate --eda eda.json --table orders --partition dt --sql rules.sql
  python3 dq_rules.py generate --csv orders.csv --table dwd_order_detail_d --partition dt --key order_id --sql rules.sql

所有 SQL 都返回 invalid_count，0 表示通过。阈值如果不是用户给的，会标 assumption=true，上线前必须确认。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sskit_io as sio  # noqa: E402

BLOCK, ALERT, OBSERVE = "阻断", "告警", "观察"
ACTIONS = {BLOCK: "任务失败或禁止发布", ALERT: "通知负责人处理", OBSERVE: "记录趋势，暂不拦截"}
MONEY_RE = re.compile(r"amount|price|gmv|fee|cost|金额|价格", re.I)
RATE_RE = re.compile(r"rate|ratio|pct|percent|率|占比", re.I)


def quote(value) -> str:
    return "'" + str(value).replace("'", "''") + "'"


class Builder:
    def __init__(self, schema: dict, biz_date: str) -> None:
        self.schema = schema
        self.table = schema["table"]
        self.partition = schema.get("partition")
        self.biz_date = biz_date
        self.rules: list[dict] = []

    def where(self, extra: str = "") -> str:
        parts = ([f"{self.partition} = {self.biz_date}"] if self.partition else []) + ([extra] if extra else [])
        return "\nwhere " + "\n  and ".join(parts) if parts else ""

    def add(self, kind: str, target: str, description: str, severity: str, sql: str, assumption: bool | str = False, spec: dict | None = None) -> None:
        number = len(self.rules) + 1
        self.rules.append({"id": f"dq_{number:03d}_{kind}", "type": kind, "object": target, "description": description, "severity": severity,
                           "action": ACTIONS[severity], "assumption": assumption, "sql": sql, "spec": spec or {}})

    def build(self) -> list[dict]:
        schema, table = self.schema, self.table
        if self.partition:
            freshness = schema.get("freshness") or {}
            deadline = freshness.get("deadline")
            self.add("freshness", self.partition, f"{self.partition} 当天分区按时产出" + (f"（{deadline} 前）" if deadline else ""), BLOCK,
                     f"select case when count(*) = 0 then 1 else 0 end as invalid_count\nfrom {table}{self.where()}",
                     False if deadline else "产出时限未提供，调度时间需要确认")
        floor = (schema.get("row_count") or {}).get("min", 1)
        self.add("row_count", table, f"分区行数不少于 {floor}", BLOCK,
                 f"select case when count(*) < {floor} then 1 else 0 end as invalid_count\nfrom {table}{self.where()}",
                 False if schema.get("row_count") else "最小行数按 1 处理")
        grain = schema.get("grain") or []
        if grain:
            cols = ", ".join(grain)
            self.add("unique", cols, f"表粒度 {cols} 唯一", BLOCK,
                     f"select count(*) as invalid_count\nfrom (\n  select {cols}\n  from {table}{self.where()}\n  group by {cols}\n  having count(*) > 1\n) t",
                     schema.get("grain_assumption", False), {"columns": grain})
            across = schema.get("unique_across")
            if across and self.partition:
                days, p = across.get("days", 7), self.partition
                on = " and ".join(f"t.{c} = h.{c}" for c in grain)
                self.add("unique_across", cols, f"{cols} 不和近 {days} 天的其他分区重复", ALERT,
                         f"select count(*) as invalid_count\nfrom (\n  select distinct {cols}\n  from {table}{self.where().replace(chr(10), chr(10) + '  ')}\n) t\n"
                         f"join (\n  select distinct {cols}\n  from {table}\n  where {p} >= date_sub({self.biz_date}, {days}) and {p} < {self.biz_date}\n) h\n  on {on}",
                         across.get("assumption", "假设一条记录只落在一个分区；补数或改分区字段会产生跨分区重复"),
                         {"columns": grain, "days": days})
        for col in schema.get("columns") or []:
            self._column(col)
        for logic in schema.get("logic") or []:
            self.add("logic", logic["name"], logic["name"], logic.get("severity", ALERT),
                     f"select count(*) as invalid_count\nfrom {table}{self.where('not (' + logic['expr'] + ')')}",
                     logic.get("assumption", False), logic.get("spec"))
        if schema.get("volume") and self.partition:
            self._volume(schema["volume"])
        for metric in schema.get("metrics") or []:
            self._fluctuation(metric)
        for rec in schema.get("reconcile") or []:
            self._reconcile(rec)
        return self.rules

    def _column(self, col: dict) -> None:
        name, table = col["name"], self.table
        assumption = col.get("assumption", False)
        if col.get("nullable") is False:
            severity = BLOCK if name in (self.schema.get("grain") or []) else ALERT
            self.add("not_null", name, f"{name} 不为空", severity, f"select count(*) as invalid_count\nfrom {table}{self.where(f'{name} is null')}", assumption)
        if col.get("enum"):
            values = ", ".join(quote(v) for v in col["enum"])
            self.add("enum", name, f"{name} 在合法取值内", ALERT, f"select count(*) as invalid_count\nfrom {table}{self.where(f'{name} not in ({values})')}",
                     col.get("enum_assumption", assumption), {"values": col["enum"]})
        if col.get("min") is not None or col.get("max") is not None:
            conds = ([f"{name} < {col['min']}"] if col.get("min") is not None else []) + ([f"{name} > {col['max']}"] if col.get("max") is not None else [])
            joined = " or ".join(conds)
            self.add("range", name, f"{name} 在 [{col.get('min', '-∞')}, {col.get('max', '+∞')}] 内", ALERT,
                     f"select count(*) as invalid_count\nfrom {table}{self.where(f'({joined})')}", col.get("range_assumption", assumption),
                     {"min": col.get("min"), "max": col.get("max")})
        if col.get("numerator") and col.get("denominator"):
            a, b = col["numerator"], col["denominator"]
            self.add("logic", name, f"{a} 不大于 {b}", ALERT, f"select count(*) as invalid_count\nfrom {table}{self.where(f'{a} > {b}')}",
                     f"{b} 为 0 时 {name} 应为空还是 0，需要确认")
        if col.get("ref"):
            parent, _, parent_col = col["ref"].rpartition(".")
            self.add("reference", name, f"{name} 能关联到 {col['ref']}", ALERT,
                     f"select count(*) as invalid_count\nfrom {table} t\nleft join {parent} p\n  on t.{name} = p.{parent_col}\nwhere p.{parent_col} is null\n  and t.{name} is not null"
                     + (f"\n  and t.{self.partition} = {self.biz_date}" if self.partition else ""), assumption, {"ref": col["ref"]})

    def _volume(self, vol: dict) -> None:
        """当天行数和历史同类日期的中位数比：有周规律时只和同星期几比，避免每个周一、周六都误报；用中位数，前一次异常不会拉偏基线。"""
        p, table, low, high = self.partition, self.table, vol["low"], vol["high"]
        weekly = vol["mode"] == "same_weekday"
        days = 28 if weekly else 7
        same = f"\n    and pmod(datediff({p}, {self.biz_date}), 7) = 0" if weekly else ""
        sql = (f"with daily as (\n  select {p}, count(*) as n\n  from {table}\n  where {p} >= date_sub({self.biz_date}, {days}) and {p} <= {self.biz_date}\n  group by {p}\n),\n"
               f"hist as (\n  select percentile(n, 0.5) as n, count(*) as days\n  from daily\n  where {p} < {self.biz_date}{same}\n),\n"
               f"today as (\n  select max(n) as n from daily where {p} = {self.biz_date}\n)\n"
               f"select case when h.n is null or h.days < 2 then 0  -- 历史不足 2 天不判，和样本回放一致\n            when coalesce(t.n, 0) < {low} * h.n or coalesce(t.n, 0) > {high} * h.n then 1 else 0 end as invalid_count\n"
               "from hist h cross join today t")
        base = "近 4 周同星期几" if weekly else "近 7 天"
        self.add("volume", table, f"当天行数是{base}中位数的 {low:g} 到 {high:g} 倍", BLOCK, sql, vol.get("assumption", False),
                 {"mode": vol["mode"], "low": low, "high": high})

    def _fluctuation(self, metric: dict) -> None:
        name, expr = metric["name"], metric["expr"]
        window, threshold = metric.get("window_days", 7), metric.get("threshold_pct")
        assumed = threshold is None
        threshold = 0.3 if assumed else threshold
        table, p = self.table, self.partition or "dt"
        sql = (f"with today as (\n  select {expr} as v from {table} where {p} = {self.biz_date}\n),\n"
               f"history as (\n  select avg(v) as v\n  from (\n    select {p}, {expr} as v\n    from {table}\n"
               f"    where {p} >= date_sub({self.biz_date}, {window}) and {p} < {self.biz_date}\n    group by {p}\n  ) d\n)\n"
               f"select case when h.v is null or h.v = 0 then 0\n            when abs(t.v - h.v) / abs(h.v) > {threshold} then 1 else 0 end as invalid_count\n"
               "from today t cross join history h")
        self.add("fluctuation", name, f"{name} 与近 {window} 天均值偏差不超过 {threshold:.0%}", metric.get("severity", ALERT), sql,
                 "波动阈值未基于历史数据，上线前用历史分布校准" if assumed else False, {"expr": expr, "window_days": window, "threshold_pct": threshold})

    def _reconcile(self, rec: dict) -> None:
        tolerance = rec.get("tolerance_pct", 0.001)
        target = f"select {rec['target_expr']} as v from {self.table}" + (f" where {self.partition} = {self.biz_date}" if self.partition else "")
        source = f"select {rec['source_expr']} as v from {rec['source']}" + (f" where {rec['source_filter']}" if rec.get("source_filter") else "")
        sql = (f"select case when s.v is null or t.v is null then 1\n            when abs(t.v - s.v) > {tolerance} * greatest(abs(s.v), 1) then 1 else 0 end as invalid_count\n"
               f"from ({target}) t\ncross join ({source}) s")
        self.add("reconcile", rec["name"], f"{rec['name']}（容差 {tolerance:.2%}）", rec.get("severity", BLOCK), sql, "容差未提供" if "tolerance_pct" not in rec else False)


def from_eda(eda: dict, table_name: str | None, partition: str | None) -> dict:
    tables = eda.get("tables") or []
    table = next((t for t in tables if t["name"] == table_name), None) if table_name else (tables[0] if len(tables) == 1 else None)
    if table is None:
        raise SystemExit(f"请用 --table 指定表，可选：{[t['name'] for t in tables]}")
    columns, assumed = [], "基于样本体检推断，上线前确认"
    for c in table["columns"]:
        col: dict = {"name": c["name"], "assumption": assumed}
        if c.get("type") == "empty":
            continue
        if c.get("missing_rate") == 0:
            col["nullable"] = False
        if c.get("type") == "category" and 1 < c.get("distinct", 0) <= 20:
            col["enum"] = [v for v, _ in c.get("top_values", [])] if c["distinct"] <= 8 else None
        stats = c.get("stats") or {}
        if c.get("type") in ("integer", "number") and stats:
            if (MONEY_RE.search(c["name"]) or stats.get("min", -1) >= 0) and not c.get("negatives"):
                col["min"] = 0
            if RATE_RE.search(c["name"]) and stats.get("max", 2) <= 1:
                col["max"] = 1
        if len(col) > 2:
            columns.append(col)
    key = table.get("key_check") or {}
    grain = key.get("columns") or (table.get("key_candidates") or [])[:1]
    prefix = table["name"] + "."
    for join in eda.get("joins") or []:
        left, _, right = join["join"].partition("=")
        if left.startswith(prefix):
            name = left[len(prefix):]
            col = next((x for x in columns if x["name"] == name), None)
            if col is None:
                col = {"name": name, "assumption": assumed}
                columns.append(col)
            col["ref"] = right
    return {"table": table["name"], "partition": partition, "grain": grain, "grain_assumption": False if key.get("columns") else "表粒度由体检推断", "columns": columns}


# ---------------------------------------------------------------------------
# --csv：直接读样本推断规则，并在样本上逐个分区回放
# ---------------------------------------------------------------------------

ENUM_MAX = 20


def _num(value: str) -> float | None:
    try:
        return float(re.sub(r"[¥￥$,\s]", "", value))
    except ValueError:
        return None


def _day(text: str):
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    return None


def _values(items) -> str:
    return ", ".join(quote(v) for v in items)


def from_csv(rows: list[dict], table: str, partition: str | None, key: list[str]) -> tuple[dict, list[dict]]:
    """返回 (schema, findings)。规则来自样本，都标为假设；findings 是样本里已经存在的问题。"""
    if not rows:
        raise SystemExit("CSV 为空")
    if partition and partition not in rows[0]:
        raise SystemExit(f"CSV 缺少分区列：{partition}")
    parts = sorted({r[partition] for r in rows}) if partition else ["全部"]
    note = f"由样本推导（{len(rows)} 行、{len(parts)} 个分区），上线前确认"
    columns, logic, findings = [], [], []
    null = {c: [sio.is_null(r[c]) for r in rows] for c in rows[0]}
    low_card = {}
    for c in rows[0]:
        if c == partition:
            continue
        distinct = {r[c].strip() for r, n in zip(rows, null[c]) if not n}
        if 1 < len(distinct) <= ENUM_MAX and not all(_num(v) is not None for v in distinct):
            low_card[c] = sorted(distinct)

    def explain(mask: list[bool], exclude: str) -> tuple[str, list[str]] | None:
        """找一个低基数列 C 和取值集合 S：mask 为真的行都落在 S，且 S 内的行 mask 都为真。"""
        best = None
        for c, values in low_card.items():
            if c == exclude:
                continue
            hit = {r[c].strip() for r, m in zip(rows, mask) if m}
            if not hit or len(hit) == len(values):
                continue
            if all(m for r, m in zip(rows, mask) if r[c].strip() in hit):
                if best is None or len(hit) < len(best[1]):
                    best = (c, sorted(hit))
        return best

    for c in rows[0]:
        if c == partition:
            continue
        col: dict = {"name": c, "assumption": note}
        nulls = sum(null[c])
        if nulls == 0:
            col["nullable"] = False
        elif nulls < len(rows):
            cond = explain(null[c], c)
            if cond:
                cc, vals = cond
                logic.append({"name": f"{cc} 不在 ({', '.join(vals)}) 时 {c} 不为空", "expr": f"{cc} in ({_values(vals)}) or {c} is not null",
                              "severity": ALERT, "assumption": note, "spec": {"kind": "null_only_when", "column": c, "by": cc, "values": vals}})
            elif nulls / len(rows) >= 0.5:
                findings.append({"level": "info", "title": f"{c} 空值 {nulls / len(rows):.1%}，没有找到能解释空值的字段",
                                 "detail": "空值多半是正常业务状态，没有生成非空规则；需要的话按业务口径补条件非空"})
        present = [r[c] for r, n in zip(rows, null[c]) if not n]
        numbers = [_num(v) for v in present]
        if present and all(x is not None for x in numbers):
            negative = [(not n) and (_num(r[c]) or 0) < 0 for r, n in zip(rows, null[c])]
            if any(negative):
                cond = explain(negative, c)
                if cond:
                    cc, vals = cond
                    logic.append({"name": f"{c} 只在 {cc} 为 {'、'.join(vals)} 时为负", "severity": ALERT, "assumption": note,
                                  "expr": f"{c} is null or ({cc} in ({_values(vals)}) and {c} <= 0) or ({cc} not in ({_values(vals)}) and {c} >= 0)",
                                  "spec": {"kind": "sign_by", "column": c, "by": cc, "values": vals}})
                    findings.append({"level": "info", "title": f"{c} 有 {sum(negative)} 行为负，全部是 {cc} = {'、'.join(vals)}",
                                     "detail": "已按类型生成符号规则，不要写成整列 >= 0，否则每天都会误报"})
                else:
                    findings.append({"level": "warn", "title": f"{c} 有 {sum(negative)} 行为负，找不到对应的类型字段",
                                     "detail": "没有生成范围规则，先确认负数是否合法"})
            elif MONEY_RE.search(c) or min(numbers) >= 0:
                col["min"] = 0
        if c in low_card:
            col["enum"] = low_card[c]
            if partition and len(parts) >= 8:
                cutoff = parts[int(len(parts) * 0.75)]
                first = {}
                for r in rows:
                    v = r[c].strip()
                    if v and (v not in first or r[partition] < first[v]):
                        first[v] = r[partition]
                late = sorted(v for v, d in first.items() if d >= cutoff and d != parts[0])
                if late:
                    col["enum_note"] = late
                    findings.append({"level": "warn", "title": f"{c} 的 {'、'.join(late)} 从 {min(first[v] for v in late)} 才开始出现",
                                     "detail": "可能是新上线的取值，也可能是脏数据。枚举规则已经包含它们，确认前不要因为它们阻断任务"})
        if len(col) > 2:
            columns.append(col)

    grain = key or [c for c in rows[0] if c != partition and re.search(r"(^|_)id$", c, re.I)
                    and len({r[c] for r in rows}) >= 0.95 * len(rows)][:1]
    schema = {"table": table, "partition": partition, "grain": grain, "grain_assumption": False if key else note,
              "columns": columns, "logic": logic}
    if partition and grain and partition not in grain:
        where: dict = {}
        for r in rows:
            where.setdefault(tuple(r[c] for c in grain), set()).add(r[partition])
        spread = sum(1 for v in where.values() if len(v) > 1)
        if spread == 0:
            schema["unique_across"] = {"days": 7, "assumption": f"样本里 {'、'.join(grain)} 没有跨分区出现过，按一条记录只落一个分区处理；补数或改分区会触发，上线前确认"}
        else:
            findings.append({"level": "info", "title": f"{len(where)} 个 {'、'.join(grain)} 中有 {spread} 个出现在多个分区",
                             "detail": "像快照表或会跨天更新的表，没有生成跨分区唯一规则；如果应该只出现一次，这就是重复"})
    if partition:
        counts = {d: 0 for d in parts}
        for r in rows:
            counts[r[partition]] += 1
        dates = {d: _day(d) for d in parts}
        weekly = False
        if all(dates.values()) and len(parts) >= 14:
            end = [n for d, n in counts.items() if dates[d].weekday() >= 5]
            mid = [n for d, n in counts.items() if dates[d].weekday() < 5]
            if end and mid:
                ratio = (sum(end) / len(end)) / (sum(mid) / len(mid))
                weekly = ratio > 1.25 or ratio < 0.8
                if weekly:
                    findings.append({"level": "info", "title": f"周末平均行数是工作日的 {ratio:.2f} 倍",
                                     "detail": "行数规则只和同星期几比较；用固定区间或环比昨天，每个周一和周六都会误报"})
        ratios = _volume_ratios(counts, dates, weekly)
        if ratios:
            values = sorted(ratios.values())
            med = values[len(values) // 2]
            normal = [v for v in values if abs(v - med) <= 0.35]
            low = round(max(0.3, min(normal) - 0.15), 2)
            high = round(max(normal) + 0.25, 2)
            base = "同星期几" if weekly else "近 7 天"
            dropped = len(values) - len(normal)
            basis = (f"由样本推导：{len(values)} 个分区有至少 2 天{base}历史，当天行数与历史中位数之比的中位数 {med:.2f}；"
                     + (f"去掉偏离中位数 0.35 以上的 {dropped} 个后，" if dropped else "")
                     + f"其余 {len(normal)} 个在 {min(normal):.2f} 到 {max(normal):.2f} 之间；下限取最低值减 0.15（不低于 0.3），"
                     f"上限取最高值加 0.25；历史不足 2 天的分区不判，上线前确认")
            schema["volume"] = {"mode": "same_weekday" if weekly else "recent", "low": low, "high": high, "assumption": basis}
            odd = {d for d, v in ratios.items() if v < low or v > high}
            for d, v in sorted(ratios.items()):
                if d not in odd:
                    continue
                item = {"level": "warn", "title": f"{d} 行数 {counts[d]}，只有历史同类日期中位数的 {v:.0%}" if v < low
                        else f"{d} 行数 {counts[d]}，是历史同类日期中位数的 {v:.0%}",
                        "detail": "疑似没导完或重复导入，先确认这一天的数据再上线规则"}
                if v < low:
                    shape = _shortfall(rows, partition, d, [p for p in parts if p not in odd], low_card)
                    if shape:
                        item["diagnosis"] = shape
                        item["detail"] = "；".join(shape) + "。先确认这一天的数据再上线规则"
                findings.append(item)
    return schema, findings


TIME_RE = re.compile(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}[ T](\d{1,2}):(\d{2})")


def _shortfall(rows: list[dict], partition: str, day: str, normal: list[str], low_card: dict) -> list[str]:
    """少数据的分区是尾部没导完，还是全天按比例少了；缺的是否集中在某个取值。"""
    out = []
    mine = [r for r in rows if r[partition] == day]
    base = [r for r in rows if r[partition] in set(normal) and r[partition] != day]
    if not mine or not base:
        return out
    filled = {c: [r[c].strip() for r in rows if not sio.is_null(r[c])] for c in rows[0] if c != partition}
    times = [c for c, v in filled.items() if len(v) >= 0.5 * len(rows) and sum(bool(TIME_RE.match(x)) for x in v) >= 0.9 * len(v)]
    time_col = max(times, key=lambda c: len(filled[c]), default=None)
    if time_col:
        def minutes(r):
            m = TIME_RE.match(r[time_col].strip())
            return int(m.group(1)) * 60 + int(m.group(2)) if m else None
        last = {}
        for r in base:
            t = minutes(r)
            if t is not None:
                last[r[partition]] = max(last.get(r[partition], 0), t)
        mine_t = [t for t in map(minutes, mine) if t is not None]
        base_t = [t for t in map(minutes, base) if t is not None]
        if last and mine_t and base_t:
            cut, usual = max(mine_t), min(last.values())
            if cut < usual - 120:
                out.append(f"{time_col} 最晚到 {cut // 60:02d}:{cut % 60:02d}，正常分区最早也到 {usual // 60:02d}:{usual % 60:02d}，像尾部没导完")
            else:
                late_m = sum(t >= 18 * 60 for t in mine_t) / len(mine_t)
                late_b = sum(t >= 18 * 60 for t in base_t) / len(base_t)
                if abs(late_m - late_b) <= 0.08:
                    out.append(f"{time_col} 覆盖全天，18 点后占 {late_m:.0%}（正常 {late_b:.0%}），像全天按比例少了一部分，不像没跑完；"
                               "查分片、上游来源或过滤条件")
    for c, values in low_card.items():
        drops = []
        for v in values:
            share_b = sum(r[c].strip() == v for r in base) / len(base)
            share_m = sum(r[c].strip() == v for r in mine) / len(mine)
            if share_b >= 0.05 and share_m < share_b / 2:
                drops.append(f"{v} 占 {share_m:.0%}（正常 {share_b:.0%}）")
        if drops:
            out.append(f"缺的集中在 {c}：" + "、".join(drops))
    if time_col and len(out) == 1 and "按比例" in out[0]:
        out[0] += "；各低基数字段的占比也和正常日期接近"
    return out


def _volume_ratios(counts: dict, dates: dict, weekly: bool) -> dict:
    out, parts = {}, sorted(counts)
    for i, d in enumerate(parts):
        if weekly:
            hist = [counts[x] for x in parts[:i] if (dates[d] - dates[x]).days % 7 == 0 and (dates[d] - dates[x]).days <= 28]
        else:
            hist = [counts[x] for x in parts[max(0, i - 7):i]]
        if len(hist) >= 2 and sum(hist):
            out[d] = counts[d] / statistics.median(hist)
    return out


def backtest(rules: list[dict], rows: list[dict], schema: dict) -> None:
    """在样本上逐个分区回放规则，写进 rule["backtest"]：哪些分区会触发、违规多少行。"""
    p = schema.get("partition")
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r[p] if p else "全部", []).append(r)
    counts = {d: len(g) for d, g in groups.items()}
    dates = {d: _day(d) for d in groups}
    for rule in rules:
        kind, spec, bad = rule["type"], rule["spec"], {}
        for d, g in groups.items():
            if kind == "unique_across":
                n = 0  # 只有样本里没有跨分区重复时才生成这条规则，回放不会触发
            elif kind == "unique":
                cols = spec["columns"]
                seen: dict = {}
                for r in g:
                    k = tuple(r[c] for c in cols)
                    seen[k] = seen.get(k, 0) + 1
                n = sum(1 for v in seen.values() if v > 1)
            elif kind == "not_null":
                n = sum(1 for r in g if sio.is_null(r[rule["object"]]))
            elif kind == "enum":
                n = sum(1 for r in g if not sio.is_null(r[rule["object"]]) and r[rule["object"]].strip() not in spec["values"])
            elif kind == "range":
                c = rule["object"]
                n = sum(1 for r in g if (x := _num(r[c]) if not sio.is_null(r[c]) else None) is not None
                        and ((spec.get("min") is not None and x < spec["min"]) or (spec.get("max") is not None and x > spec["max"])))
            elif kind == "logic" and spec.get("kind") == "null_only_when":
                n = sum(1 for r in g if sio.is_null(r[spec["column"]]) and r[spec["by"]].strip() not in spec["values"])
            elif kind == "logic" and spec.get("kind") == "sign_by":
                c, by, vals = spec["column"], spec["by"], spec["values"]
                n = sum(1 for r in g if not sio.is_null(r[c]) and ((r[by].strip() in vals and _num(r[c]) > 0) or (r[by].strip() not in vals and _num(r[c]) < 0)))
            elif kind == "row_count":
                n = int(len(g) < (schema.get("row_count") or {}).get("min", 1))
            else:
                n = None
            if n:
                bad[d] = n
        if kind == "volume":
            ratios = _volume_ratios(counts, dates, spec["mode"] == "same_weekday")
            bad = {d: round(v, 2) for d, v in ratios.items() if v < spec["low"] or v > spec["high"]}
        if kind in ("unique", "unique_across", "not_null", "enum", "range", "row_count", "volume") or spec.get("kind"):
            rule["backtest"] = {"partitions": len(groups), "triggered": sorted(bad), "detail": bad}


def to_dbt(schema: dict, rules: list[dict], legacy: bool = False) -> str:
    """默认使用 dbt 1.10.5 起的 arguments 写法（dbt v2 必须如此）；legacy 输出旧版本的平铺写法。"""
    nest = [] if legacy else ["              arguments:"]
    pad = "              " if legacy else "                "
    lines = ["version: 2", "", "models:", f"  - name: {schema['table']}", "    columns:"]
    names = {c["name"]: c for c in schema.get("columns") or []}
    grain = schema.get("grain") or []
    for name in list(dict.fromkeys(list(names) + grain)):
        col = names.get(name, {})
        tests = []
        if col.get("nullable") is False or name in grain:
            tests.append("not_null")
        if len(grain) == 1 and name == grain[0]:
            tests.append("unique")
        if col.get("enum"):
            tests.append({"accepted_values": col["enum"]})
        if col.get("ref"):
            tests.append({"relationships": col["ref"]})
        lines.append(f"      - name: {name}")
        if tests:
            lines.append("        data_tests:")
            for test in tests:
                if test in ("not_null", "unique"):
                    lines.append(f"          - {test}")
                elif "accepted_values" in test:
                    lines.append("          - accepted_values:")
                    lines += nest
                    lines.append(pad + "values: [" + ", ".join(json.dumps(v, ensure_ascii=False) for v in test["accepted_values"]) + "]")
                else:
                    parent, _, field = test["relationships"].rpartition(".")
                    lines.append("          - relationships:")
                    lines += nest
                    lines.append(pad + f"to: ref('{parent}')")
                    lines.append(pad + f"field: {field}")
    if len(grain) > 1:
        lines += ["    data_tests:", "      - dbt_utils.unique_combination_of_columns:"]
        lines += [] if legacy else ["          arguments:"]
        lines.append(("          " if legacy else "            ") + "combination_of_columns: [" + ", ".join(grain) + "]")
    others = [r for r in rules if r["type"] in ("range", "logic", "fluctuation", "reconcile", "freshness")]
    if others:
        lines += ["", "# 下面这些规则没有内置 dbt test，建议写成 singular test，SQL 见 --sql 的输出：", *[f"#   {r['id']}: {r['description']}" for r in others]]
    return "\n".join(lines) + "\n"


def to_ge(schema: dict, rules: list[dict]) -> dict:
    expectations = []
    for r in rules:
        spec = r["spec"]
        kwargs, kind = None, None
        if r["type"] == "not_null":
            kind, kwargs = "expect_column_values_to_not_be_null", {"column": r["object"]}
        elif r["type"] == "unique":
            cols = spec["columns"]
            kind, kwargs = ("expect_column_values_to_be_unique", {"column": cols[0]}) if len(cols) == 1 else ("expect_compound_columns_to_be_unique", {"column_list": cols})
        elif r["type"] == "enum":
            kind, kwargs = "expect_column_values_to_be_in_set", {"column": r["object"], "value_set": spec["values"]}
        elif r["type"] == "range":
            kind, kwargs = "expect_column_values_to_be_between", {"column": r["object"], "min_value": spec.get("min"), "max_value": spec.get("max")}
        if kind:
            expectations.append({"type": kind, "kwargs": kwargs, "meta": {"rule_id": r["id"], "severity": r["severity"]}})
    return {"name": f"{schema['table']}_suite", "expectations": expectations,
            "meta": {"note": "只包含 Great Expectations 有内置表达的规则；波动、对账等规则请使用 SQL 输出"}}


def to_sql(rules: list[dict]) -> str:
    blocks = []
    for r in rules:
        head = f"-- {r['id']} [{r['severity']}] {r['description']}"
        if r["assumption"]:
            head += f"\n-- 待确认：{r['assumption'] if isinstance(r['assumption'], str) else '依据是假设'}"
        if r.get("backtest"):
            hit = r["backtest"]["triggered"]
            head += f"\n-- 样本回放：{len(hit)} / {r['backtest']['partitions']} 个分区触发" + (f"（{'、'.join(hit[:6])}{'等' if len(hit) > 6 else ''}）" if hit else "")
        blocks.append(f"{head}\n{r['sql']};")
    return "\n\n".join(blocks) + "\n"


def cmd_generate(args: argparse.Namespace) -> int:
    if sum(bool(x) for x in (args.schema, args.eda, args.csv)) != 1:
        raise SystemExit("--schema、--eda、--csv 三选一")
    rows, findings = None, []
    if args.csv:
        rows = sio.read_csv(args.csv)
        table = args.table or os.path.splitext(os.path.basename(args.csv))[0]
        schema, findings = from_csv(rows, table, args.partition, [k.strip() for k in args.key.split(",")] if args.key else [])
    elif args.schema:
        with open(args.schema, encoding=sio.detect_encoding(args.schema)) as handle:
            schema = json.load(handle)
        if "table" not in schema:
            raise SystemExit("表结构 JSON 缺少字段：table")
    else:
        with open(args.eda, encoding="utf-8") as handle:
            schema = from_eda(json.load(handle), args.table, args.partition)
    rules = Builder(schema, args.biz_date).build()
    if rows is not None:
        backtest(rules, rows, schema)
        for r in rules:
            hit = (r.get("backtest") or {}).get("triggered")
            if hit and r["type"] == "unique":
                findings.insert(0, {"level": "warn", "title": f"样本里已有重复的 {r['object']}：{sum(r['backtest']['detail'].values())} 组，分布在 {len(hit)} 个分区",
                                    "detail": "唯一性规则上线第一天就会失败。先确认是重试写入还是粒度本来就不唯一，再决定先清理还是先降为告警"})
    outputs = {}
    for path, content in ((args.sql, to_sql(rules)), (args.dbt, to_dbt(schema, rules, args.dbt_legacy) if args.dbt else None),
                          (args.ge, json.dumps(to_ge(schema, rules), ensure_ascii=False, indent=2) + "\n" if args.ge else None)):
        if path:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(content)
            outputs[os.path.basename(path)] = os.path.abspath(path)
    summary = {"table": schema["table"], "rule_count": len(rules), "by_severity": {s: sum(1 for r in rules if r["severity"] == s) for s in (BLOCK, ALERT, OBSERVE)},
               "assumptions": [{"id": r["id"], "note": r["assumption"] if isinstance(r["assumption"], str) else "依据是假设"} for r in rules if r["assumption"]],
               "findings": findings,
               "backtest_triggered": [{"id": r["id"], "description": r["description"], "partitions": r["backtest"]["triggered"]}
                                      for r in rules if (r.get("backtest") or {}).get("triggered")],
               "rules": rules, "outputs": outputs}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="数据质量规则生成器（拾穗数据技能库）")
    sub = parser.add_subparsers(dest="command", required=True)
    g = sub.add_parser("generate", help="生成质量规则")
    g.add_argument("--schema", help="表结构 JSON，见 references/schema-format.md")
    g.add_argument("--eda", help="eda.py 的 JSON 输出，按体检结果推断规则")
    g.add_argument("--csv", help="样本数据 CSV，直接推断规则并在样本上回放")
    g.add_argument("--table", help="表名；--eda 模式下是要处理的表，--csv 模式下默认用文件名")
    g.add_argument("--partition", help="分区字段（--eda、--csv 模式）")
    g.add_argument("--key", help="--csv 模式下的表粒度，逗号分隔；不填时按近乎唯一的 *_id 列推断")
    g.add_argument("--biz-date", default=":biz_date", help="业务日期表达式，如 '${bizdate}'，默认 :biz_date")
    g.add_argument("--sql", help="输出 SQL 校验文件")
    g.add_argument("--dbt", help="输出 dbt schema.yml（dbt 1.10.5 及以上的 arguments 写法）")
    g.add_argument("--dbt-legacy", action="store_true", help="改用 dbt 1.10.5 以前的平铺写法")
    g.add_argument("--ge", help="输出 Great Expectations 1.x 规则集 JSON")
    g.set_defaults(func=cmd_generate)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(sio.run_cli(main))
