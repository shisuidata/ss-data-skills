#!/usr/bin/env python3
"""事故复盘的数据核算：修复前后差多少、错在哪里，错误数据暴露了多久、谁看到了（仅依赖 Python 标准库）。

  python3 postmortem.py impact --before wrong.csv --after fixed.csv --key dt --key channel --key category \\
      --metric gmv --metric orders --claimed -0.18
  python3 postmortem.py timeline --timeline timeline.csv --access-log access_log.csv --role-col role

impact 对比修复前后两版数据，给出精确差额、按维度的分布和实际受影响的分区；
timeline 计算发现、定位、修复、恢复时长和错误数据的暴露窗口，有访问日志时列出窗口内打开和导出过的人。
根因、责任和预防措施仍按 SKILL.md 的写作流程判断。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sskit_viz as viz  # noqa: E402
import sskit_io as sio  # noqa: E402

EPS = 1e-9
TOP = 8


def _round(obj):
    if isinstance(obj, float):
        return round(obj, 6)
    if isinstance(obj, dict):
        return {k: _round(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round(v) for v in obj]
    return obj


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


def _exact(value: float) -> str:
    """复盘里的金额和数量写精确值，不缩写成“万”。"""
    return f"{value:,.0f}" if abs(value - round(value)) < 0.005 else f"{value:,.2f}"


def _signed_exact(value: float) -> str:
    return ("+" if value > 0 else "−" if value < 0 else "") + _exact(abs(value))


def _is_date(text: str) -> bool:
    try:
        datetime.strptime(text[:10], "%Y-%m-%d")
        return len(text) in (8, 10) or text[10:11] in (" ", "T")
    except ValueError:
        try:
            datetime.strptime(text, "%Y%m%d")
            return True
        except ValueError:
            return False


def _rel(diff: float, base: float) -> float | None:
    return diff / base if abs(base) > EPS else None


# ---------------------------------------------------------------------------
# impact：修复前后对比
# ---------------------------------------------------------------------------

def _load_version(path: str, keys: list[str], metrics: list[str], label: str) -> dict:
    data: dict = {}
    dup = 0
    with sio.open_csv(path) as reader:
        header = reader.fieldnames or []
        missing = [c for c in keys + metrics if c not in header]
        if missing:
            raise SystemExit(f"{label}版本缺少列：{'、'.join(missing)}。现有列：{'、'.join(header)}")
        for row in reader:
            key = tuple((row.get(k) or "").strip() for k in keys)
            values = [sio.parse_number(row.get(m), m) or 0.0 for m in metrics]
            if key in data:
                dup += 1
                data[key] = [a + b for a, b in zip(data[key], values)]
            else:
                data[key] = values
    return {"rows": data, "duplicates": dup}


def _metric_row(m: str, before: float, after: float) -> dict:
    diff = before - after
    return {"metric": m, "before": before, "after": after, "diff": diff, "rel": _rel(diff, after), "rel_before": _rel(diff, before)}


def breakdown(keys: list[str], metrics: list[str], subset: list[tuple], b: dict, a: dict, tolerance: float, skip: str | None = None) -> list[dict]:
    """按每个维度汇总差额：哪些取值受影响、差额集中在哪。"""
    zero = [0.0] * len(metrics)
    total_diff = abs(sum(b.get(k, zero)[0] - a.get(k, zero)[0] for k in subset))
    dims = []
    for j, k in enumerate(keys):
        if k == skip:
            continue
        groups: dict = defaultdict(lambda: [[0.0] * len(metrics), [0.0] * len(metrics)])
        for key in subset:
            g = groups[key[j]]
            for i in range(len(metrics)):
                g[0][i] += b.get(key, zero)[i]
                g[1][i] += a.get(key, zero)[i]
        values = [{"value": value, "metrics": [_metric_row(m, gb[i], ga[i]) for i, m in enumerate(metrics)]}
                  for value, (gb, ga) in groups.items()]
        values.sort(key=lambda v: -abs(v["metrics"][0]["diff"]))
        affected = [v for v in values if abs(v["metrics"][0]["diff"]) > tolerance]
        if all(_is_date(v["value"]) for v in values):
            values.sort(key=lambda v: v["value"])  # 日期维度按时间排，看得出从哪天开始
        top_share = abs(affected[0]["metrics"][0]["diff"]) / total_diff if affected and total_diff > EPS else None
        dims.append({"dimension": k, "values": values, "affected_values": [v["value"] for v in affected],
                     "unaffected_values": [v["value"] for v in values if v not in affected],
                     "top_value": affected[0]["value"] if affected else None, "top_share": top_share})
    return dims


def impact(args: argparse.Namespace) -> dict:
    keys, metrics = args.key, args.metric
    before = _load_version(args.before, keys, metrics, "修复前")
    after = _load_version(args.after, keys, metrics, "修复后")
    b, a = before["rows"], after["rows"]
    all_keys = sorted(set(b) | set(a))
    zero = [0.0] * len(metrics)
    changed = [k for k in all_keys if any(abs(x - y) > args.tolerance for x, y in zip(b.get(k, zero), a.get(k, zero)))]
    totals = []
    for i, m in enumerate(metrics):
        tb, ta = sum(v[i] for v in b.values()), sum(v[i] for v in a.values())
        totals.append(_metric_row(m, tb, ta))
    dims = breakdown(keys, metrics, all_keys, b, a, args.tolerance)
    result = {
        "keys": keys, "metrics": metrics,
        "rows": {"before": len(b), "after": len(a), "changed": len(changed),
                 "only_before": len(set(b) - set(a)), "only_after": len(set(a) - set(b)),
                 "duplicates_before": before["duplicates"], "duplicates_after": after["duplicates"]},
        "totals": totals, "dimensions": dims,
        "changed_samples": [{"key": dict(zip(keys, k)), "before": b.get(k), "after": a.get(k)} for k in changed[:TOP]],
    }
    if args.reported_scope:
        col, values = args.reported_scope
        if col not in keys:
            raise SystemExit(f"--reported-scope 的列 {col} 不在 --key 里")
        j = keys.index(col)
        inside = [k for k in all_keys if k[j] in values]
        sb = [sum(b.get(k, zero)[i] for k in inside) for i in range(len(metrics))]
        sa = [sum(a.get(k, zero)[i] for k in inside) for i in range(len(metrics))]
        result["reported_scope"] = {"column": col, "values": values, "totals": [_metric_row(m, sb[i], sa[i]) for i, m in enumerate(metrics)],
                                    "dimensions": breakdown(keys, metrics, inside, b, a, args.tolerance, skip=col)}
    if args.claimed is not None:
        base = result["reported_scope"]["totals"][0] if args.reported_scope else totals[0]
        actual = base["rel"]
        result["claimed"] = {"metric": metrics[0], "claimed_rel": args.claimed, "actual_rel": actual, "actual_rel_vs_before": base["rel_before"],
                             "scope": f"{args.reported_scope[0]}={','.join(args.reported_scope[1])}" if args.reported_scope else "全部",
                             "gap_pp": (actual - args.claimed) if actual is not None else None}
    result["checks"] = impact_checks(result, args)
    return result


def impact_checks(r: dict, args: argparse.Namespace) -> list[dict]:
    checks = []
    t = r["totals"][0]
    direction = "少算" if t["diff"] < 0 else "多算"
    checks.append({"status": "warn" if abs(t["diff"]) > args.tolerance else "pass",
                   "title": f"修复前 {t['metric']} 合计{direction} {_exact(abs(t['diff']))}（修复后口径的 {viz.fmt_pct(abs(t['rel']), 2) if t['rel'] is not None else '—'}）",
                   "detail": f"修复前 {_exact(t['before'])}，修复后 {_exact(t['after'])}。复盘和同步口径里用这个数，不用估算值。"})
    sc = r.get("reported_scope")
    if sc:
        st = sc["totals"][0]
        checks.append({"status": "info", "title": f"报告范围（{sc['column']} = {'、'.join(sc['values'])}）内 {st['metric']} 差 {_signed_exact(st['diff'])}（{viz.fmt_signed_pct(st['rel'], 2) if st['rel'] is not None else '—'}）",
                       "detail": f"修复前 {_exact(st['before'])}，修复后 {_exact(st['after'])}。"})
    c = r.get("claimed")
    if c and c["actual_rel"] is not None and abs(c["gap_pp"]) >= 0.005:
        where = f"{c['scope']} 范围内" if c["scope"] != "全部" else "合计"
        checks.append({"status": "warn", "title": f"{where}实际偏差 {viz.fmt_signed_pct(c['actual_rel'], 2)}，和报告的 {viz.fmt_signed_pct(c['claimed_rel'], 2)} 不一致",
                       "detail": f"相对修复前的值是 {viz.fmt_signed_pct(c['actual_rel_vs_before'], 2)}。先查报告的数是怎么算的（基数是修复前还是修复后、对比的是哪个系统、哪个口径、哪个时间点），同步口径以修复前后差额为准。"})
    for d in r["dimensions"]:
        values, affected = d["values"], d["affected_values"]
        if len(values) > 1 and len(affected) < len(values) and affected:
            label = "、".join(str(v) for v in affected[:TOP]) + (" 等" if len(affected) > TOP else "")
            checks.append({"status": "info", "title": f"按 {d['dimension']} 看，{len(affected)} / {len(values)} 个取值受影响：{label}",
                           "detail": f"没受影响的：{'、'.join(str(v) for v in d['unaffected_values'][:TOP])}"})
        if d["top_share"] is not None and d["top_share"] >= 0.5 and len(values) > 2:
            checks.append({"status": "info", "title": f"{d['dimension']} = {d['top_value']} 占了差额的 {viz.fmt_pct(d['top_share'], 0)}",
                           "detail": "差额集中在少数取值时，根因通常和这部分数据的特性有关，可以用来验证根因判断。"})
    if sc:
        for d in sc["dimensions"]:
            if d["top_share"] is not None and d["top_share"] >= 0.5 and len(d["values"]) > 2:
                checks.append({"status": "info", "title": f"报告范围内，{d['dimension']} = {d['top_value']} 占了差额的 {viz.fmt_pct(d['top_share'], 0)}",
                               "detail": f"{d['top_value']} 自身偏差 {viz.fmt_signed_pct(d['values'][[v['value'] for v in d['values']].index(d['top_value'])]['metrics'][0]['rel'], 2)}。"})
    if args.reported_scope:
        scope_dim = next((d for d in r["dimensions"] if d["dimension"] == args.reported_scope[0]), None)
        if scope_dim:
            extra = [v for v in scope_dim["affected_values"] if v not in args.reported_scope[1]]
            if extra:
                checks.append({"status": "warn", "title": f"受影响的 {scope_dim['dimension']} 不止报告的 {'、'.join(args.reported_scope[1])}，还有 {'、'.join(extra)}",
                               "detail": "影响范围要按修复前后的实际差异写，并确认这些分区的下游也已补数。"})
    if r["rows"]["only_before"] or r["rows"]["only_after"]:
        checks.append({"status": "info", "title": f"有 {r['rows']['only_before']} 行只在修复前、{r['rows']['only_after']} 行只在修复后",
                       "detail": "维度取值在修复中出现或消失，通常是新增状态、新类目或补数补出了新组合。"})
    if r["rows"]["duplicates_before"] or r["rows"]["duplicates_after"]:
        checks.append({"status": "info", "title": "同一组键出现了多行，已相加", "detail": "确认 --key 是不是这份导出的完整粒度。"})
    return checks


def impact_html(r: dict) -> str:
    t = r["totals"][0]
    blocks = [viz.callout("warning" if abs(t["diff"]) > EPS else "good",
                          f"修复前 {t['metric']} 合计{'少算' if t['diff'] < 0 else '多算'} {_exact(abs(t['diff']))}",
                          f"相对修复后 {viz.fmt_signed_pct(t['rel'], 2) if t['rel'] is not None else '—'}；{r['rows']['changed']} / {max(r['rows']['before'], r['rows']['after'])} 行有变化")]
    blocks.append(viz.section("总量", viz.table(["指标", "修复前", "修复后", "差额", "相对修复后"],
                                              [[x["metric"], _exact(x["before"]), _exact(x["after"]), _signed_exact(x["diff"]),
                                                viz.fmt_signed_pct(x["rel"], 2) if x["rel"] is not None else "—"] for x in r["totals"]], numeric=(1, 2, 3, 4))))
    blocks.append(viz.section("发现", viz.checklist(r["checks"])))
    for d in r["dimensions"]:
        vals = d["values"][:12]
        blocks.append(viz.section(f"按 {d['dimension']}", viz.diverging_bar_chart(
            [str(v["value"]) for v in vals], [v["metrics"][0]["diff"] for v in vals], title=f"{t['metric']} 差额（修复前 − 修复后）",
            fmt=_signed_exact),
            viz.table([d["dimension"], "修复前", "修复后", "差额", "相对修复后"],
                      [[str(v["value"]), _exact(v["metrics"][0]["before"]), _exact(v["metrics"][0]["after"]), _signed_exact(v["metrics"][0]["diff"]),
                        viz.fmt_signed_pct(v["metrics"][0]["rel"], 2) if v["metrics"][0]["rel"] is not None else "—"] for v in vals], numeric=(1, 2, 3, 4))))
    return viz.html_report("事故影响核算", blocks, subtitle="修复前后两版数据的精确差异", brand="拾穗数据 · 事故复盘")


def cmd_impact(args: argparse.Namespace) -> int:
    if args.reported_scope:
        col, _, values = args.reported_scope.partition("=")
        if not values:
            raise SystemExit("--reported-scope 写成 列名=值1,值2，例如 dt=2026-05-20")
        args.reported_scope = (col.strip(), [v.strip() for v in values.split(",") if v.strip()])
    result = impact(args)
    return _emit(result, args, impact_html(result) if args.html else None)


# ---------------------------------------------------------------------------
# timeline：时长与暴露窗口
# ---------------------------------------------------------------------------

KINDS = {
    "occur": ("occur", "start", "发生", "引入", "变更", "发布"),
    "publish": ("publish", "produce", "产出", "上线", "可见"),
    "detect": ("detect", "alert", "report", "发现", "告警", "反馈"),
    "locate": ("locate", "diagnose", "root_cause", "定位"),
    "fix": ("fix", "mitigate", "backfill", "修复", "补数", "回滚"),
    "recover": ("recover", "resolve", "verify", "恢复", "确认恢复"),
    "notify": ("notify", "announce", "通知", "同步", "公告"),
}
_KIND_LOOKUP = {alias: kind for kind, aliases in KINDS.items() for alias in aliases}
ORDER = ["occur", "publish", "detect", "locate", "fix", "recover"]
KIND_LABEL = {"occur": "发生", "publish": "错误数据产出", "detect": "发现", "locate": "定位", "fix": "修复",
              "recover": "确认恢复", "notify": "通知", "other": "其他"}


def _minutes(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 60


def _fmt_duration(minutes: float | None) -> str:
    if minutes is None:
        return "待确认"
    sign = "−" if minutes < 0 else ""
    m = int(round(abs(minutes)))
    days, rest = divmod(m, 1440)
    hours, mins = divmod(rest, 60)
    parts = ([f"{days}天"] if days else []) + ([f"{hours}小时"] if hours else []) + ([f"{mins}分钟"] if mins or not (days or hours) else [])
    return sign + "".join(parts)


def timeline(args: argparse.Namespace) -> dict:
    tparse = sio.TimeParser(args.tz)
    events = []
    with sio.open_csv(args.timeline) as reader:
        header = reader.fieldnames or []
        for col in (args.time_col, args.event_col):
            if col not in header:
                raise SystemExit(f"时间线缺少列：{col}。现有列：{'、'.join(header)}")
        for n, row in enumerate(reader, start=1):
            raw_kind = (row.get(args.kind_col) or "").strip().lower() if args.kind_col in header else ""
            events.append({"line": n, "time": tparse(row.get(args.time_col)), "event": (row.get(args.event_col) or "").strip(),
                           "kind": _KIND_LOOKUP.get(raw_kind, "other") if raw_kind else "other", "raw_kind": raw_kind})
    dated = [e for e in events if e["time"]]
    first: dict = {}
    last: dict = {}
    for e in sorted(dated, key=lambda e: e["time"]):
        first.setdefault(e["kind"], e)
        last[e["kind"]] = e
    t = lambda kind, which=first: which[kind]["time"] if kind in which else None  # noqa: E731

    def dur(a, b):
        return _minutes(a, b) if a and b else None

    ev = lambda kind, which=first: which.get(kind)  # noqa: E731
    publishes = sorted((e for e in dated if e["kind"] == "publish"), key=lambda e: e["time"])
    last_publish = max((e for e in publishes if t("detect") and e["time"] <= t("detect")), key=lambda e: e["time"], default=None)

    def span(label: str, a: dict | None, b: dict | None) -> dict:
        # 写明起止事件和时间：有多次产出时，“从哪次产出算起”决定了这个时长属于哪个分区
        return {"label": label, "from": a["kind"] if a else None, "to": b["kind"] if b else None,
                "from_event": a["event"] if a else None, "to_event": b["event"] if b else None,
                "from_time": a["time"].strftime("%Y-%m-%d %H:%M") if a else None,
                "to_time": b["time"].strftime("%Y-%m-%d %H:%M") if b else None,
                "minutes": dur(a["time"] if a else None, b["time"] if b else None)}

    origin = ev("occur") or ev("publish")
    durations = {
        "detect": span("发现时长", origin, ev("detect")),
        "detect_since_publish": span("最近一次错误产出到发现", last_publish, ev("detect")),
        "locate": span("定位时长", ev("detect"), ev("locate")),
        "fix": span("修复时长", ev("locate") or ev("detect"), ev("fix", last)),
        "recover": span("恢复时长", ev("detect"), ev("recover")),
        "exposure": span("错误数据暴露时长（第一次错误产出到恢复）" if len(publishes) > 1 else "错误数据暴露时长",
                         ev("publish") or ev("occur"), ev("recover")),
        "notify": span("发现到通知", ev("detect"), ev("notify")),
    }
    for d in durations.values():
        d["text"] = _fmt_duration(d["minutes"])
    window = None
    exposure_start, exposure_end = t("publish") or t("occur"), t("recover")
    if args.exposure_from:
        exposure_start = tparse(args.exposure_from)
    if args.exposure_to:
        exposure_end = tparse(args.exposure_to)
    if exposure_start and exposure_end:
        window = {"start": exposure_start.strftime("%Y-%m-%d %H:%M"), "end": exposure_end.strftime("%Y-%m-%d %H:%M")}
    result = {
        "events": [{"time": e["time"].strftime("%Y-%m-%d %H:%M") if e["time"] else None, "event": e["event"], "kind": e["kind"],
                    "kind_label": KIND_LABEL[e["kind"]]} for e in sorted(events, key=lambda e: (e["time"] is None, e["time"] or datetime.min, e["line"]))],
        "durations": durations, "exposure_window": window,
        "missing": [k for k in ORDER + ["notify"] if k not in first],
    }
    if args.access_log:
        if not window:
            raise SystemExit("算谁看到了错误数据需要暴露窗口：时间线里要有 publish（或 occur）和 recover，或者用 --exposure-from / --exposure-to 指定")
        result["exposure"] = exposure(args, tparse, exposure_start, exposure_end)
        # 每次错误数据产出是一版数据：按产出时间切段，分清谁看到的是哪一版
        cuts = [e["time"] for e in publishes if exposure_start <= e["time"] < exposure_end]
        if len(cuts) > 1:
            labels = {e["time"]: e["event"] for e in dated if e["kind"] == "publish"}
            bounds = cuts + [exposure_end]
            result["exposure"]["segments"] = []
            for lo, hi in zip(bounds, bounds[1:]):
                seg = exposure(args, tparse, lo, hi, inclusive_end=hi == exposure_end)
                result["exposure"]["segments"].append({"publish": labels.get(lo, ""), "start": lo.strftime("%Y-%m-%d %H:%M"), "end": hi.strftime("%Y-%m-%d %H:%M"),
                                                      "users": seg["users"], "exporters": seg["exporters"],
                                                      "viewers": [x["user"] for x in seg["people"]], "exported_by": [x["user"] for x in seg["people"] if x["exports"]]})
    result["checks"] = timeline_checks(result, events)
    return result


def exposure(args, tparse, start: datetime, end: datetime, inclusive_end: bool = True) -> dict:
    viewers: dict = defaultdict(lambda: {"role": "", "opens": 0, "exports": 0, "first": None, "modules": set()})
    rows_in = 0
    with sio.open_csv(args.access_log) as reader:
        header = reader.fieldnames or []
        for col in (args.log_time_col, args.log_user_col) + ((args.role_col,) if args.role_col else ()):
            if col not in header:
                raise SystemExit(f"访问日志缺少列：{col}。现有列：{'、'.join(header)}")
        for row in reader:
            moment = tparse.try_parse(row.get(args.log_time_col))
            user = (row.get(args.log_user_col) or "").strip()
            if not moment or not user or moment < start or moment > end or (moment == end and not inclusive_end):
                continue
            rows_in += 1
            v = viewers[user]
            v["role"] = (row.get(args.role_col) or "").strip() if args.role_col else ""
            event = (row.get(args.log_event_col) or "").strip().lower() if args.log_event_col in header else ""
            if event in ("export", "download", "导出", "下载"):
                v["exports"] += 1
            else:
                v["opens"] += 1
            if args.log_module_col in header and (row.get(args.log_module_col) or "").strip():
                v["modules"].add(row[args.log_module_col].strip())
            v["first"] = min(v["first"], moment) if v["first"] else moment
    people = sorted(({"user": u, "role": v["role"], "opens": v["opens"], "exports": v["exports"],
                      "first_seen": v["first"].strftime("%Y-%m-%d %H:%M"), "modules": sorted(v["modules"])} for u, v in viewers.items()),
                    key=lambda p: (-p["exports"], p["first_seen"]))
    by_role = Counter(p["role"] or "未标注" for p in people)
    exporters = [p for p in people if p["exports"]]
    return {"events_in_window": rows_in, "users": len(people), "exporters": len(exporters),
            "by_role": dict(by_role.most_common()), "export_by_role": dict(Counter(p["role"] or "未标注" for p in exporters).most_common()),
            "people": people}


def timeline_checks(r: dict, events: list[dict]) -> list[dict]:
    checks = []
    d = r["durations"]
    missing = r["missing"]
    if "occur" in missing and "publish" in missing:
        checks.append({"status": "warn", "title": "时间线里没有事故发生或错误数据产出的时间，发现时长和暴露时长都算不出",
                       "detail": "从调度日志查出错误分区的产出时间，或从上游变更记录查出引入时间，补进时间线。"})
    elif "occur" in missing:
        checks.append({"status": "info", "title": "没有事故发生时间，发现时长按错误数据产出时间起算", "detail": "上游变更时间能查到的话补上，发现时长会更准。"})
    for kind in ("detect", "recover"):
        if kind in missing:
            checks.append({"status": "warn", "title": f"时间线里没有“{KIND_LABEL[kind]}”事件", "detail": "相关时长写“待确认”。"})
    if "notify" in missing:
        checks.append({"status": "warn", "title": "没有记录通知业务方的时间",
                       "detail": "复盘要写明什么时候、通过什么渠道告诉了谁。没有通知过的话，这本身就是一条改进项。"})
    elif d["notify"]["minutes"] is not None and d["recover"]["minutes"] is not None and d["notify"]["minutes"] > d["recover"]["minutes"]:
        checks.append({"status": "info", "title": "恢复之后才通知业务方", "detail": "错误数据暴露期间业务方不知情，可能已经用错数做了决策。"})
    seq = [(k, r) for k in ORDER for r in [next((e for e in events if e["kind"] == k and e["time"]), None)] if r]
    for (k1, e1), (k2, e2) in zip(seq, seq[1:]):
        if e2["time"] < e1["time"]:
            checks.append({"status": "warn", "title": f"时间顺序不对：“{e2['event']}”（{KIND_LABEL[k2]}）早于“{e1['event']}”（{KIND_LABEL[k1]}）",
                           "detail": "检查时间是否写错、时区是否一致，或者事件类型是否标错。"})
    undated = [e for e in events if not e["time"]]
    if undated:
        checks.append({"status": "warn", "title": f"{len(undated)} 个事件没有时间：{'、'.join(e['event'] for e in undated[:5])}", "detail": ""})
    other = [e for e in events if e["kind"] == "other"]
    if other and len(other) == len(events):
        checks.append({"status": "warn", "title": "没有一个事件标了类型，所有时长都算不出",
                       "detail": "在 kind 列写 occur / publish / detect / locate / fix / recover / notify，或对应中文。"})
    if d["detect"]["minutes"] is not None and d["detect"]["minutes"] >= 12 * 60 and d["detect_since_publish"]["minutes"] is not None \
            and d["detect_since_publish"]["minutes"] < d["detect"]["minutes"]:
        checks.append({"status": "info", "title": f"从最近一次错误产出算，发现用了 {d['detect_since_publish']['text']}",
                       "detail": "按天产出的数据，这个时长更能说明监控快不快；从问题引入算的发现时长说明问题潜伏了多久。两个都写进复盘。"})
    if d["detect"]["minutes"] is not None and d["detect"]["minutes"] >= 12 * 60:
        checks.append({"status": "warn", "title": f"发现时长 {d['detect']['text']}，超过 12 小时",
                       "detail": "错误数据在被发现前已经过了至少一个工作时段。预防措施里要有能在产出后自动发现的监控，而不是靠业务方反馈。"})
    ex = r.get("exposure")
    if ex:
        if ex["users"]:
            roles = "、".join(f"{k} {v} 人" for k, v in ex["by_role"].items())
            checks.append({"status": "warn", "title": f"暴露窗口内 {ex['users']} 人打开过受影响的看板（{roles}）",
                           "detail": "这些人看到的是错误数据，“受影响的决策”要逐一确认，同步口径要发给他们。"})
        if ex["exporters"]:
            names = "、".join(f"{p['user']}（{p['role'] or '未标注'}）" for p in ex["people"] if p["exports"])
            checks.append({"status": "warn", "title": f"{ex['exporters']} 人在暴露窗口内导出过数据：{names}",
                           "detail": "导出的错误数据已经离开系统，可能进了周报、表格或对外材料，需要逐个联系确认并替换。"})
    return checks


def timeline_html(r: dict) -> str:
    d = r["durations"]
    tiles = [{"label": x["label"], "value": x["text"]} for k, x in d.items() if k in ("detect", "detect_since_publish", "recover", "exposure")]
    blocks = [viz.section("时长", viz.stat_tiles(tiles))]
    blocks.append(viz.section("发现", viz.checklist(r["checks"] or [{"status": "pass", "title": "时间线完整，没有发现问题"}])))
    blocks.append(viz.section("时间线", viz.table(["时间", "类型", "事件"], [[e["time"] or "待确认", e["kind_label"], e["event"]] for e in r["events"]])))
    ex = r.get("exposure")
    if ex:
        w = r["exposure_window"]
        rows = [[p["user"], p["role"] or "未标注", p["first_seen"], str(p["opens"]), str(p["exports"]), "、".join(p["modules"]) or "—"] for p in ex["people"]]
        blocks.append(viz.section(f"暴露窗口内看到错误数据的人（{w['start']} ~ {w['end']}）",
                                  viz.table(["用户", "角色", "首次打开", "打开", "导出", "看过的模块"], rows, numeric=(3, 4)),
                                  lead="按导出次数排序。导出过的人优先联系。"))
        if ex.get("segments"):
            srows = [[f"{x['start']} ~ {x['end']}", x["publish"], str(x["users"]), "、".join(x["exported_by"]) or "—"] for x in ex["segments"]]
            blocks.append(viz.section("按每次产出分段", viz.table(["时段", "这一版数据", "打开人数", "导出的人"], srows, numeric=(2,)),
                                      lead="每次错误数据产出是一版数据，不同版本的偏差可能差很多，结合 impact 的按日期差额看。"))
    return viz.html_report("事故时间线核算", blocks, subtitle="时长、暴露窗口和看到错误数据的人", brand="拾穗数据 · 事故复盘")


def cmd_timeline(args: argparse.Namespace) -> int:
    result = timeline(args)
    return _emit(result, args, timeline_html(result) if args.html else None)


def main() -> int:
    parser = argparse.ArgumentParser(description="事故复盘的数据核算（拾穗数据技能库）")
    sub = parser.add_subparsers(dest="command", required=True)

    i = sub.add_parser("impact", help="对比修复前后两版数据：精确差额、按维度分布、实际受影响的分区")
    i.add_argument("--before", required=True, help="修复前（错误）版本的导出 CSV")
    i.add_argument("--after", required=True, help="修复后版本的导出 CSV，粒度和列与修复前一致")
    i.add_argument("--key", action="append", required=True, help="粒度列，可重复，例如 --key dt --key channel")
    i.add_argument("--metric", action="append", required=True, help="指标列，可重复；第一个是主指标")
    i.add_argument("--claimed", type=float, help="报告里说的偏差（相对修复后），例如少算 18%% 写 -0.18")
    i.add_argument("--reported-scope", help="报告里说的影响范围，写成 列名=值1,值2，例如 dt=2026-05-20")
    i.add_argument("--tolerance", type=float, default=0.005, help="差额绝对值小于它当成没变，默认 0.005")
    i.add_argument("--html", help="输出 HTML 报告路径")
    i.add_argument("--json", help="同时把 JSON 写入文件")
    i.set_defaults(func=cmd_impact)

    t = sub.add_parser("timeline", help="计算发现、定位、修复、恢复时长和暴露窗口，有访问日志时列出看到错误数据的人")
    t.add_argument("--timeline", required=True, help="时间线 CSV，一行一个事件，格式见 references/timeline-format.md")
    t.add_argument("--time-col", default="time", help="时间列，默认 time")
    t.add_argument("--event-col", default="event", help="事件描述列，默认 event")
    t.add_argument("--kind-col", default="kind", help="事件类型列，默认 kind")
    t.add_argument("--access-log", help="受影响看板的访问日志 CSV，格式同 dashboard-reviewer 的访问日志")
    t.add_argument("--log-time-col", default="event_time", help="访问日志的时间列，默认 event_time")
    t.add_argument("--log-user-col", default="user_id", help="访问日志的用户列，默认 user_id")
    t.add_argument("--log-event-col", default="event", help="访问日志的事件类型列，默认 event")
    t.add_argument("--log-module-col", default="module", help="访问日志的模块列，默认 module")
    t.add_argument("--role-col", help="访问日志里的角色列")
    t.add_argument("--exposure-from", help="暴露窗口开始时间，默认取时间线里最早的 publish，没有时取 occur")
    t.add_argument("--exposure-to", help="暴露窗口结束时间，默认取时间线里最早的 recover")
    t.add_argument("--tz", default="+08:00", help="业务时区，带时区的时间会换算到这里，默认 +08:00")
    t.add_argument("--html", help="输出 HTML 报告路径")
    t.add_argument("--json", help="同时把 JSON 写入文件")
    t.set_defaults(func=cmd_timeline)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(sio.run_cli(main))
