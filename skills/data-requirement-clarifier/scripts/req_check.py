#!/usr/bin/env python3
"""需求可行性体检：在写 SQL 之前，用上游样本核对这个需求在数据上能不能做（仅依赖 Python 标准库）。

  python3 req_check.py feasibility --spec requirement.json --html feasibility.html

检查五件事：数据时间覆盖分析期和对比期吗、窗口指标的窗口满了吗、期间有没有数据量异常的日子、
要拆的维度在哪张表、空值和取值前后变没变、业务说的筛选值在数据里叫什么、表之间关联覆盖率掉没掉。
结果给出“能不能做”的结论和带数据依据的待确认问题。指标口径和业务判断仍按 SKILL.md 的流程处理。
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sskit_viz as viz  # noqa: E402
import sskit_io as sio  # noqa: E402

NULL = "∅"
LOW, HIGH = 0.5, 2.0          # 日行数低于中位数一半或高于两倍算异常
DRIFT_SHARE = 0.01            # 只在一个时期出现、占比至少 1% 的取值算漂移
NULL_JUMP = 0.05              # 空值率前后相差 5 个百分点以上
COVERAGE_DROP = 0.05          # 关联覆盖率前后相差 5 个百分点以上
TOP_VALUES = 8


def _blank(value: str | None) -> bool:
    return value is None or value.strip().lower() in ("", "null", "\\n", "nan", "none")


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        raise SystemExit(f"日期要写成 YYYY-MM-DD，收到：{text}") from None


def _round(obj):
    if isinstance(obj, float):
        return round(obj, 6)
    if isinstance(obj, dict):
        return {k: _round(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round(v) for v in obj]
    return obj


def _span(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def _md(d: date) -> str:
    return f"{d.month} 月 {d.day} 日"


# ---------------------------------------------------------------------------
# 读入
# ---------------------------------------------------------------------------

def load_spec(path: str) -> dict:
    with open(path, encoding=sio.detect_encoding(path)) as handle:
        spec = json.load(handle)
    base = os.path.dirname(os.path.abspath(path))
    periods = []
    for p in spec.get("periods") or []:
        start, end = _day(p["start"]), _day(p["end"])
        if end < start:
            raise SystemExit(f"时期 {p.get('name')} 的结束日期早于开始日期")
        periods.append({"name": p.get("name") or f"时期 {len(periods) + 1}", "start": start, "end": end})
    if not periods:
        raise SystemExit("spec 至少要有一个时期：periods = [{name, start, end}]")
    tables = []
    for t in spec.get("tables") or []:
        if not t.get("name") or not t.get("path") or not t.get("time"):
            raise SystemExit("tables 里每张表都要有 name、path、time")
        path_ = t["path"] if os.path.isabs(t["path"]) else os.path.join(base, t["path"])
        if not os.path.exists(path_):
            raise SystemExit(f"找不到表 {t['name']} 的样本文件：{t['path']}（相对 spec 所在目录）")
        where = {str(k): [str(v) for v in (vs if isinstance(vs, list) else [vs])] for k, vs in (t.get("where") or {}).items()}
        tables.append({**t, "path": path_, "role": t.get("role") or "", "where": where})
    if not tables:
        raise SystemExit("spec 至少要有一张表：tables = [{name, path, time, key?, role?}]")
    filters = {str(k): [str(v) for v in (vs if isinstance(vs, list) else [vs])] for k, vs in (spec.get("filters") or {}).items()}
    dims = list(dict.fromkeys([str(d) for d in spec.get("dimensions") or []] + list(filters)))
    deadline = _day(spec["deadline"]) if spec.get("deadline") else None
    return {"name": spec.get("name") or "数据需求", "periods": periods, "window_days": spec.get("window_days"), "deadline": deadline,
            "tables": tables, "dimensions": dims, "filters": filters}


def read_table(table: dict, tparse: sio.TimeParser) -> dict:
    rows, days, skipped = [], [], 0
    with sio.open_csv(table["path"]) as reader:
        header = reader.fieldnames or []
        for col in [table["time"]] + ([table["key"]] if table.get("key") else []) + list(table["where"]):
            if col not in header:
                raise SystemExit(f"表 {table['name']} 没有列 {col}。现有列：{'、'.join(header)}")
        filtered = 0
        for row in reader:
            if any((row.get(col) or "").strip() not in values for col, values in table["where"].items()):
                filtered += 1
                continue
            moment = tparse.try_parse(row.get(table["time"]))
            if moment is None:
                skipped += 1
                continue
            rows.append(row)
            days.append(moment.date())
    if not rows:
        raise SystemExit(f"表 {table['name']} 没有可用的行（时间列 {table['time']} 全部为空或无法解析，或 where 条件过滤掉了全部行）")
    return {**table, "header": header, "rows": rows, "days": days, "skipped": skipped, "filtered": filtered,
            "start": min(days), "end": max(days)}


def _period_of(day: date, periods: list[dict]) -> str | None:
    for p in periods:
        if p["start"] <= day <= p["end"]:
            return p["name"]
    return None


# ---------------------------------------------------------------------------
# 检查
# ---------------------------------------------------------------------------

def check_coverage(tables: list[dict], periods: list[dict]) -> list[dict]:
    out = []
    for t in tables:
        for p in periods:
            if t["start"] <= p["start"] and t["end"] >= p["end"]:
                status = "full"
            elif t["end"] < p["start"] or t["start"] > p["end"]:
                status = "none"
            else:
                status = "partial"
            out.append({"table": t["name"], "period": p["name"], "status": status,
                        "data_start": t["start"].isoformat(), "data_end": t["end"].isoformat()})
    return out


def check_maturity(tables: list[dict], periods: list[dict], window: int | None, deadline: date | None = None) -> dict | None:
    """样本日 D 的窗口覆盖 D～D+window 这些自然日，结果表要有到 D+window 的数据。
    ready_on 是按 T+1 产出时全部满窗的那一天：最后一个样本日 + window + 1。"""
    if not window:
        return None
    outcomes = [t for t in tables if t["role"] == "outcome"] or tables
    data_end = min(t["end"] for t in outcomes)
    last_mature = data_end - timedelta(days=window)
    per = []
    by_deadline = deadline - timedelta(days=window + 1) if deadline else None
    for p in periods:
        immature = [d for d in _span(p["start"], p["end"]) if d > last_mature]
        late = [d for d in _span(p["start"], p["end"]) if by_deadline and d > by_deadline]
        per.append({"period": p["name"], "immature_days": len(immature), "days": (p["end"] - p["start"]).days + 1,
                    "first_immature": immature[0].isoformat() if immature else None,
                    "immature_at_deadline": len(late) if deadline else None})
    return {"window_days": window, "outcome_tables": [t["name"] for t in outcomes], "data_end": data_end.isoformat(),
            "last_mature_day": last_mature.isoformat(), "ready_on": (max(p["end"] for p in periods) + timedelta(days=window + 1)).isoformat(),
            "deadline": deadline.isoformat() if deadline else None,
            "last_mature_by_deadline": by_deadline.isoformat() if by_deadline else None, "periods": per}


def check_volume(tables: list[dict], periods: list[dict]) -> list[dict]:
    lo, hi = min(p["start"] for p in periods), max(p["end"] for p in periods)
    out = []
    for t in tables:
        counts = Counter(t["days"])
        days = [d for d in _span(max(lo, t["start"]), min(hi, t["end"]))]
        if not days:
            out.append({"table": t["name"], "daily": [], "median": None, "anomalies": []})
            continue
        series = [counts.get(d, 0) for d in days]
        median = statistics.median(series)
        anomalies = [{"day": d.isoformat(), "rows": c, "ratio": c / median if median else None,
                      "period": _period_of(d, periods), "kind": "low" if c < LOW * median else "high"}
                     for d, c in zip(days, series) if median and (c < LOW * median or c > HIGH * median)]
        out.append({"table": t["name"], "daily": [{"day": d.isoformat(), "rows": c} for d, c in zip(days, series)],
                    "median": median, "anomalies": anomalies})
    return out


def check_dimensions(tables: list[dict], periods: list[dict], dims: list[str]) -> list[dict]:
    out = []
    for dim in dims:
        hosts = [t for t in tables if dim in t["header"]]
        if not hosts:
            similar = sorted({c for t in tables for c in t["header"] if dim.lower() in c.lower() or c.lower() in dim.lower()})
            out.append({"dimension": dim, "found": False, "similar_columns": similar, "tables": []})
            continue
        found = []
        for t in hosts:
            by_period: dict = defaultdict(Counter)
            for row, day in zip(t["rows"], t["days"]):
                name = _period_of(day, periods)
                if name:
                    raw = row.get(dim)
                    by_period[name][NULL if _blank(raw) else raw.strip()] += 1
            stats = []
            for p in periods:
                c = by_period[p["name"]]
                total = sum(c.values())
                stats.append({"period": p["name"], "rows": total, "null_share": c[NULL] / total if total else None,
                              "distinct": len([v for v in c if v != NULL]),
                              "top": [{"value": v, "share": n / total} for v, n in c.most_common(TOP_VALUES) if v != NULL]})
            drift = []
            for p in periods:
                c, total = by_period[p["name"]], sum(by_period[p["name"]].values())
                others = set().union(*[set(by_period[q["name"]]) for q in periods if q["name"] != p["name"]]) if len(periods) > 1 else set()
                for v, n in c.items():
                    if v != NULL and len(periods) > 1 and v not in others and total and n / total >= DRIFT_SHARE:
                        first = min(d for row, d in zip(t["rows"], t["days"]) if (row.get(dim) or "").strip() == v)
                        drift.append({"value": v, "period": p["name"], "share": n / total, "first_seen": first.isoformat()})
            variants: dict = defaultdict(set)
            for c in by_period.values():
                for v in c:
                    if v != NULL:
                        variants[v.lower().replace(" ", "")].add(v)
            collisions = [sorted(vs) for vs in variants.values() if len(vs) > 1]
            nulls = [s["null_share"] for s in stats if s["null_share"] is not None]
            null_first = None
            if nulls and max(nulls) - min(nulls) >= NULL_JUMP:
                null_first = _null_shift_day(t, dim)
            found.append({"table": t["name"], "periods": stats, "drift": drift, "case_variants": collisions,
                          "null_jump": max(nulls) - min(nulls) if len(nulls) > 1 else 0, "null_shift_from": null_first})
        out.append({"dimension": dim, "found": True, "tables": found})
    return out


def _null_shift_day(t: dict, dim: str) -> str | None:
    """找空值率变化的起点：前后两段空值率差最大的那一天。"""
    daily = defaultdict(lambda: [0, 0])
    for row, day in zip(t["rows"], t["days"]):
        daily[day][0] += 1
        daily[day][1] += _blank(row.get(dim))
    days = sorted(daily)
    if len(days) < 4:
        return None
    best, best_gap = None, 0.0
    total_n = sum(daily[d][0] for d in days)
    total_null = sum(daily[d][1] for d in days)
    n = nulls = 0
    for i, d in enumerate(days[:-1]):
        n += daily[d][0]
        nulls += daily[d][1]
        gap = abs((total_null - nulls) / (total_n - n) - nulls / n)
        if gap > best_gap:
            best, best_gap = days[i + 1], gap
    return best.isoformat() if best else None


def check_filters(tables: list[dict], filters: dict) -> list[dict]:
    out = []
    for col, values in filters.items():
        hosts = [t for t in tables if col in t["header"]]
        seen = Counter()
        for t in hosts:
            seen.update((row.get(col) or "").strip() for row in t["rows"] if not _blank(row.get(col)))
        lowered: dict = {}
        for v, _ in seen.most_common():  # 大小写不同的多种写法里取最常见的
            lowered.setdefault(v.lower(), v)
        for value in values:
            exact = value in seen
            match = value if exact else lowered.get(value.lower())
            out.append({"column": col, "value": value, "found": bool(match), "matched": match, "exact": exact,
                        "column_found": bool(hosts), "candidates": [v for v, _ in seen.most_common(TOP_VALUES)]})
    return out


def check_keys(tables: list[dict], periods: list[dict]) -> list[dict]:
    cohorts = [t for t in tables if t["role"] == "cohort" and t.get("key")]
    out = []
    for c in cohorts:
        for t in tables:
            if t is c or not t.get("key") or t["role"] == "outcome":
                continue
            keys = {(row.get(t["key"]) or "").strip() for row in t["rows"]}
            stats = []
            for p in periods:
                members = {(row.get(c["key"]) or "").strip() for row, d in zip(c["rows"], c["days"]) if p["start"] <= d <= p["end"]}
                members.discard("")
                hit = len(members & keys)
                stats.append({"period": p["name"], "entities": len(members), "matched": hit,
                              "share": hit / len(members) if members else None})
            shares = [s["share"] for s in stats if s["share"] is not None]
            out.append({"from": c["name"], "to": t["name"], "key": f"{c['key']} → {t['key']}", "periods": stats,
                        "drop": max(shares) - min(shares) if len(shares) > 1 else 0})
    return out


# ---------------------------------------------------------------------------
# 结论和待确认问题
# ---------------------------------------------------------------------------

def findings(r: dict) -> tuple[list[dict], list[dict]]:
    checks, questions = [], []

    def add(status, title, detail="", question=None, why=None):
        checks.append({"status": status, "title": title, "detail": detail})
        if question:
            questions.append({"blocking": status == "fail", "question": question, "evidence": why or title})

    for c in r["coverage"]:
        if c["status"] != "full":
            word = "完全没有" if c["status"] == "none" else "只覆盖了一部分"
            add("fail", f"{c['table']} 的样本{word}{c['period']}（数据在 {c['data_start']} ~ {c['data_end']}）",
                "样本是否只是抽了一段？全量数据的保留周期是多少？",
                f"{c['table']} 能不能提供完整的{c['period']}数据？如果全量数据保留不到这么久，时期要改。")
    m = r["maturity"]
    if m:
        for p in m["periods"]:
            if p["immature_days"]:
                add("warn", f"{p['period']}有 {p['immature_days']} 天的 {m['window_days']} 日窗口还没满（{p['first_immature']} 起）",
                    f"结果表数据截至 {m['data_end']}，{m['last_mature_day']} 之后的样本还没走完 {m['window_days']} 天，直接算会把转化算低。"
                    f"全部满窗要到 {m['ready_on']}。",
                    f"{p['period']}最后 {p['immature_days']} 天窗口没满：是等到 {m['ready_on']} 再出结论，还是只用满窗的日子、或者先按未满窗口给初步结论并注明？")
    if m and m["deadline"] and m["ready_on"] > m["deadline"]:
        late = [p for p in m["periods"] if p["immature_at_deadline"]]
        detail = "；".join(f"{p['period']}有 {p['immature_at_deadline']} 天到时仍未满窗" for p in late)
        add("warn", f"截止日 {m['deadline']} 前窗口满不了：全部满窗要到 {m['ready_on']}",
            f"截止日当天能用的满窗样本到 {m['last_mature_by_deadline']} 为止。{detail}。",
            f"截止日 {m['deadline']} 只能用到 {m['last_mature_by_deadline']} 之前的满窗样本：是按这个范围先给初步结论、{m['ready_on']} 后复核，还是推迟交付？")
    for v in r["volume"]:
        lows = [a for a in v["anomalies"] if a["kind"] == "low"]
        highs = [a for a in v["anomalies"] if a["kind"] == "high"]
        if lows:
            days = "、".join(f"{a['day'][5:]}（{viz.fmt_pct(a['ratio'], 0)}）" for a in lows[:5])
            add("warn", f"{v['table']} 有 {len(lows)} 天行数不到平时的一半：{days}",
                f"按天的中位数是 {viz.fmt_num(v['median'], 0)} 行。数据缺失会直接表现成指标下降，先排除再分析原因。",
                f"{v['table']} 在 {lows[0]['day']} 等日期行数明显偏少，是埋点或同步故障吗？分析时剔除这些天还是补数？")
        if highs:
            days = "、".join(f"{a['day'][5:]}（{viz.fmt_num(a['ratio'], 1)} 倍）" for a in highs[:5])
            add("info", f"{v['table']} 有 {len(highs)} 天行数超过平时两倍：{days}", "可能是大促、重复写入或补数，确认后再决定是否单独处理。")
    for d in r["dimensions"]:
        if not d["found"]:
            hint = f"名字相近的列：{'、'.join(d['similar_columns'])}" if d["similar_columns"] else "样本里没有相近的列"
            add("fail", f"维度 {d['dimension']} 在所有表里都找不到", hint,
                f"“{d['dimension']}”在数据里对应哪个字段、在哪张表？{hint}。")
            continue
        for t in d["tables"]:
            renamed = {v for group in t["case_variants"] for v in group}
            for group in t["case_variants"]:
                late = [x for x in t["drift"] if x["value"] in group]
                if late:
                    x = late[0]
                    old_names = " / ".join(v for v in group if v != x["value"])
                    add("warn", f"{t['table']}.{d['dimension']} 的写法变了：{old_names} → {x['value']}（{x['first_seen']} 起，占{x['period']} {viz.fmt_pct(x['share'], 1)}）",
                        "大小写或空格不同的写法会被拆成两组，按维度对比前后时要先统一写法。可以直接按同一类处理，不必问业务方。")
                else:
                    add("warn", f"{t['table']}.{d['dimension']} 有大小写或空格不同的同一取值：{' / '.join(group)}",
                        "不统一写法就会被拆成两组。")
            for drift in t["drift"]:
                if drift["value"] in renamed:
                    continue
                add("warn", f"{t['table']}.{d['dimension']} 的取值“{drift['value']}”只出现在{drift['period']}（占 {viz.fmt_pct(drift['share'], 1)}，{drift['first_seen']} 起）",
                    "取值写法或枚举变了，按这个维度拆的时候前后对不上。",
                    f"{d['dimension']} 从 {drift['first_seen']} 起出现“{drift['value']}”，是新增的类别，还是原有类别改了写法？")
            if t["null_jump"] >= NULL_JUMP:
                rates = "，".join(f"{s['period']} {viz.fmt_pct(s['null_share'], 1)}" for s in t["periods"] if s["null_share"] is not None)
                since = f"，大约从 {t['null_shift_from']} 开始" if t["null_shift_from"] else ""
                add("warn", f"{t['table']}.{d['dimension']} 的空值率前后变了：{rates}{since}",
                    "空值变多的那部分会从各个分组里消失，看起来像各组都在下降。",
                    f"{d['dimension']} 空值率{since[1:] if since else ''}上升，是上报或归因出了问题吗？空值是单独成组还是剔除？")
    for f in r["filters"]:
        if not f["column_found"]:
            continue
        if not f["found"]:
            add("fail", f"筛选值“{f['value']}”在 {f['column']} 里不存在",
                f"现有取值：{'、'.join(f['candidates'])}",
                f"业务说的“{f['value']}”对应 {f['column']} 的哪些取值？现有：{'、'.join(f['candidates'])}。")
        elif not f["exact"]:
            add("info", f"筛选值“{f['value']}”在 {f['column']} 里写作“{f['matched']}”", "写 SQL 时用数据里的写法。")
    for k in r["keys"]:
        if k["drop"] >= COVERAGE_DROP:
            rates = "，".join(f"{s['period']} {viz.fmt_pct(s['share'], 1)}" for s in k["periods"] if s["share"] is not None)
            add("warn", f"{k['from']} 的主体在 {k['to']} 里能找到的比例变了：{rates}",
                "关联不上的主体会被当成没有行为，看起来像转化下降。",
                f"{k['to']} 关联覆盖率下降，是数据缺失还是行为真的变少了？")
    order = {"fail": 0, "warn": 1, "info": 2}
    checks.sort(key=lambda c: order.get(c["status"], 3))
    questions.sort(key=lambda q: not q["blocking"])
    return checks, questions


def feasibility(spec: dict, tz: str) -> dict:
    tparse = sio.TimeParser(tz)
    tables = [read_table(t, tparse) for t in spec["tables"]]
    periods = spec["periods"]
    r = {
        "name": spec["name"],
        "periods": [{"name": p["name"], "start": p["start"].isoformat(), "end": p["end"].isoformat()} for p in periods],
        "tables": [{"name": t["name"], "rows": len(t["rows"]), "skipped_rows": t["skipped"], "where": t["where"], "filtered_rows": t["filtered"], "start": t["start"].isoformat(),
                    "end": t["end"].isoformat(), "role": t["role"], "columns": t["header"]} for t in tables],
        "coverage": check_coverage(tables, periods),
        "maturity": check_maturity(tables, periods, spec["window_days"], spec["deadline"]),
        "volume": check_volume(tables, periods),
        "dimensions": check_dimensions(tables, periods, spec["dimensions"]),
        "filters": check_filters(tables, spec["filters"]),
        "keys": check_keys(tables, periods),
        "time_parsing": tparse.summary(),
    }
    checks, questions = findings(r)
    time_check = tparse.check()
    if time_check:
        checks.append({"status": time_check["status"], "title": time_check["title"], "detail": time_check["detail"]})
    fails, warns = sum(c["status"] == "fail" for c in checks), sum(c["status"] == "warn" for c in checks)
    if fails:
        verdict = {"code": "blocked", "label": "现在做不了", "summary": f"{fails} 个阻塞问题要先确认，答案不同、任务就不同"}
    elif warns:
        verdict = {"code": "caveats", "label": "能做，但有前提", "summary": f"{warns} 个数据问题会影响结论，先处理或在结论里注明"}
    else:
        verdict = {"code": "ready", "label": "数据上可以做", "summary": "时间、维度、筛选值和关联都核对过，可以进入开发"}
    r.update({"verdict": verdict, "checks": checks, "questions": questions})
    return r


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

def render(r: dict) -> str:
    level = {"blocked": "bad", "caveats": "warning", "ready": "good"}[r["verdict"]["code"]]
    blocks = [viz.callout(level, r["verdict"]["label"], r["verdict"]["summary"])]
    m = r["maturity"]
    tiles = [
        {"label": "表", "value": str(len(r["tables"])), "note": "、".join(t["name"] for t in r["tables"])},
        {"label": "时期", "value": str(len(r["periods"])), "note": "；".join(f"{p['name']} {p['start'][5:]} ~ {p['end'][5:]}" for p in r["periods"])},
        {"label": "阻塞问题", "value": str(sum(q["blocking"] for q in r["questions"])), "tone": "bad" if r["verdict"]["code"] == "blocked" else "neutral"},
    ]
    if m:
        tiles.append({"label": f"{m['window_days']} 日窗口全部满", "value": m["ready_on"][5:], "note": f"结果数据截至 {m['data_end']}"})
    blocks.append(viz.section(r["name"], viz.stat_tiles(tiles)))
    if r["questions"]:
        items = [{"status": "fail" if q["blocking"] else "warn", "title": q["question"], "detail": f"依据：{q['evidence']}"} for q in r["questions"]]
        blocks.append(viz.section("先问业务方", viz.checklist(items),
                                  lead="阻塞问题的答案不同，任务就不同；其余问题可以先按假设推进，但结论里要注明。"))
    blocks.append(viz.section("全部检查", viz.checklist(r["checks"] or [{"status": "pass", "title": "没有发现问题"}])))
    summary = []
    for v in r["volume"]:
        if not v["daily"]:
            continue
        counts = [d["rows"] for d in v["daily"]]
        summary.append([v["table"], viz.fmt_num(v["median"], 0), viz.fmt_num(min(counts), 0), viz.fmt_num(max(counts), 0), str(len(v["anomalies"]))])
        if v["anomalies"]:
            labels = [d["day"][5:] for d in v["daily"]]
            odd = "、".join(a["day"][5:] for a in v["anomalies"])
            blocks.append(viz.section(f"{v['table']} 每天行数", viz.line_chart(
                labels, [{"name": "行数", "values": counts}], caption=f"中位数 {viz.fmt_num(v['median'], 0)} 行/天；偏离较大的日子：{odd}",
                fmt=lambda x: viz.fmt_num(x, 0))))
    if summary:
        blocks.append(viz.section("每天行数汇总", viz.table(["表", "中位数", "最少", "最多", "异常天数"], summary, numeric=(1, 2, 3, 4)),
                                  lead=f"统计范围是所有时期覆盖的日子；低于中位数 {LOW:g} 倍或高于 {HIGH:g} 倍算异常。"))
    rows = []
    for d in r["dimensions"]:
        if not d["found"]:
            rows.append([d["dimension"], "找不到", "—", "—"])
            continue
        for t in d["tables"]:
            nulls = " / ".join(viz.fmt_pct(s["null_share"], 1) if s["null_share"] is not None else "—" for s in t["periods"])
            notes = [f"“{x['value']}”只在{x['period']}" for x in t["drift"]] + [" / ".join(g) for g in t["case_variants"]]
            rows.append([d["dimension"], t["table"], nulls, "；".join(notes) or "—"])
    if rows:
        blocks.append(viz.section("维度", viz.table(["维度", "所在表", f"空值率（{' / '.join(p['name'] for p in r['periods'])}）", "取值变化"], rows)))
    if r["keys"]:
        krows = [[f"{k['from']} → {k['to']}", *[viz.fmt_pct(s["share"], 1) if s["share"] is not None else "—" for s in k["periods"]]] for k in r["keys"]]
        blocks.append(viz.section("关联覆盖率", viz.table(["关联", *[p["name"] for p in r["periods"]]], krows, numeric=tuple(range(1, len(r["periods"]) + 1)))))
    return viz.html_report(f"{r['name']} · 可行性体检", blocks, subtitle="写 SQL 之前，先确认数据撑得起这个需求", brand="拾穗数据 · 需求澄清")


def cmd_feasibility(args: argparse.Namespace) -> int:
    result = feasibility(load_spec(args.spec), args.tz)
    if args.html:
        viz.save(args.html, render(result))
        result["html_report"] = os.path.abspath(args.html)
    text = json.dumps(_round(result), ensure_ascii=False, indent=2)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            handle.write(text)
    print(text)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="需求可行性体检（拾穗数据技能库）")
    sub = parser.add_subparsers(dest="command", required=True)
    f = sub.add_parser("feasibility", help="核对时间覆盖、窗口成熟度、数据量异常、维度和筛选值、关联覆盖率")
    f.add_argument("--spec", required=True, help="需求描述 JSON，格式见 references/spec-format.md")
    f.add_argument("--tz", default="+08:00", help="业务时区，带时区的时间会换算到这里，默认 +08:00")
    f.add_argument("--html", help="输出 HTML 报告路径")
    f.add_argument("--json", help="同时把 JSON 写入文件")
    f.set_defaults(func=cmd_feasibility)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(sio.run_cli(main))
