#!/usr/bin/env python3
"""看板审查工具：结构审查与改版原型、访问日志分析（仅依赖 Python 标准库）。

  python3 dashboard_kit.py review --spec dashboard.json --html prototype.html
  python3 dashboard_kit.py usage --log access_log.csv --spec dashboard.json --html usage.html

review 只检查能从结构判断的问题，业务上该不该看这些指标，由 Agent 结合上下文判断。
原型中的数字全部来自 spec，缺数据的图显示“暂无数据”，不会生成任何假数字。
usage 从访问日志回答“有没有人看、谁在看、看到的是不是旧数据、哪些模块没人用、看完是不是还要导数”。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sskit_viz as viz  # noqa: E402
import sskit_io as sio  # noqa: E402

LEVELS = ("primary", "process", "explain", "guardrail")
BAD_CHARTS = {"dual_axis": "双 Y 轴会制造虚假相关，拆成两张图或做指数化", "pie_3d": "3D 饼图会扭曲比例", "gauge": "仪表盘占用大、信息少，用指标卡加目标值替代"}
MAX_PRIMARY, MAX_PIE_SLICES, MAX_MODULES = 5, 5, 12
SEVERITY = {"P0": 0, "P1": 1, "P2": 2}


def review(spec: dict) -> dict:
    modules = spec.get("modules") or []
    if not modules:
        raise SystemExit("spec 缺少 modules（看板模块列表）")
    findings: list[dict] = []

    def add(severity: str, where: str, problem: str, impact: str, fix: str) -> None:
        findings.append({"severity": severity, "where": where, "problem": problem, "impact": impact, "fix": fix})

    scores = {}
    # 决策服务
    score = 2
    if not spec.get("audience"):
        score -= 1
        add("P0", "整体", "没有写明目标受众", "无法判断指标和粒度是否合适", "写清谁在什么场景下看这个看板")
    if not spec.get("decisions"):
        score -= 1
        add("P0", "整体", "没有写明看板要支持的决策", "容易退化成指标陈列", "列出看完后要做的 1 到 3 个决策")
    no_question = [m["name"] for m in modules if not m.get("question")]
    if no_question:
        score = max(score - (1 if len(no_question) < len(modules) else 2), 0)
        add("P1", "、".join(no_question[:6]), f"{len(no_question)} 个模块没有说明回答什么问题", "只有展示价值，读者不知道该看什么", "为每个模块写一句业务问题，答不出来就删除")
    scores["决策服务"] = score

    # 指标层级
    by_level = {level: [m["name"] for m in modules if m.get("level") == level] for level in LEVELS}
    score = 2
    if not by_level["primary"]:
        score -= 1
        add("P0", "整体", "没有主指标", "读者不知道先看哪个数", "选定 1 到 3 个主指标放在首屏")
    elif sum(len(m.get("metrics") or [m]) for m in modules if m.get("level") == "primary") > MAX_PRIMARY:
        score -= 1
        add("P1", "主指标", "主指标超过 5 个", "重点被稀释", "收敛到 3 个以内，其余降级为过程指标")
    if not by_level["explain"] and not by_level["process"]:
        score -= 1
        add("P1", "整体", "只有结果指标，没有过程或解释指标", "发现下降后无法定位原因", "补充能拆解主指标的过程指标")
    if not by_level["guardrail"]:
        add("P2", "整体", "没有护栏指标", "容易为了主指标牺牲体验或利润", "补充退款、投诉、毛利等护栏")
    if len(modules) > MAX_MODULES:
        score = max(score - 1, 0)
        add("P2", "整体", f"模块过多（{len(modules)} 个）", "加载慢，读者抓不住主线", "拆成总览页和专题页")
    scores["指标层级"] = max(score, 0)

    # 图表匹配
    score = 2
    for m in modules:
        chart = (m.get("chart") or "").lower()
        if chart in BAD_CHARTS:
            score = max(score - 1, 0)
            add("P1", m["name"], f"使用了 {chart}", BAD_CHARTS[chart], "改用条形图、折线图或指标卡")
        if chart == "pie" and (m.get("categories") or 0) > MAX_PIE_SLICES:
            score = max(score - 1, 0)
            add("P1", m["name"], f"饼图有 {m['categories']} 个分类", "小扇区无法比较", "改用排序条形图，把长尾合并为“其他”")
        if chart == "table" and m.get("level") == "primary":
            add("P2", m["name"], "主指标用表格展示", "读者需要自己找重点", "改用指标卡加趋势")
    if any(not m.get("chart") for m in modules):
        score = max(score - 1, 0)
        add("P2", "部分模块", "没有写图表类型", "无法审查图表是否匹配问题", "补充每个模块的图表形式")
    scores["图表匹配"] = score

    # 定位与行动
    has_dims = any(m.get("dimensions") for m in modules) or bool(spec.get("filters"))
    no_drill = [m["name"] for m in modules if m.get("level") in ("primary", "process") and not m.get("drilldown") and not m.get("dimensions")]
    no_action = [m["name"] for m in modules if m.get("level") == "primary" and not m.get("action")]
    score = 2
    if not has_dims:
        score -= 2
        add("P0", "整体", "没有维度或筛选", "发现异常后无法定位问题", "加入渠道、地区、人群等能定位问题的维度")
    elif no_drill:
        score -= 1
        add("P1", "、".join(no_drill[:6]), "主要指标没有下钻路径", "看得到结果，定位不了原因", "明确从这个指标下钻到哪个维度或明细")
    if no_action:
        score = max(score - 1, 0)
        add("P1", "、".join(no_action[:6]), "主指标没有对应动作", "看完不知道该做什么", "写明指标异常时谁来做什么")
    scores["定位与行动"] = max(score, 0)

    # 数据可信
    metrics = [x for m in modules for x in (m.get("metrics") or []) if isinstance(x, dict)]
    no_definition = [x.get("name") for x in metrics if not x.get("definition")]
    score = 2
    if not metrics or len(no_definition) > len(metrics) / 2:
        score -= 1
        add("P1", "指标说明", "多数指标没有口径说明", "不同读者理解不一致，容易指标打架", "为每个指标写分子、分母、时间窗口和过滤条件")
    elif no_definition:
        add("P2", "指标说明", f"{len(no_definition)} 个指标没有口径说明", "存在理解偏差", "补齐口径说明")
    if not spec.get("refresh"):
        score -= 1
        add("P1", "整体", "没有写明刷新频率和数据延迟", "读者可能拿未产出的数据做判断", "在看板上显示数据更新时间")
    if not spec.get("owner"):
        add("P2", "整体", "没有写明负责人", "问题没人跟进", "写明看板负责人和反馈渠道")
    scores["数据可信"] = max(score, 0)

    total = sum(scores.values())
    findings.sort(key=lambda f: SEVERITY[f["severity"]])
    p0 = sum(1 for f in findings if f["severity"] == "P0")
    if p0 or total < 5:
        verdict = {"level": "bad", "code": "rework", "title": f"{total}/10 分：不能支持决策，需要重新梳理目标和指标"}
    elif total < 8:
        verdict = {"level": "warning", "code": "revise", "title": f"{total}/10 分：结构可用，按问题清单修改后上线"}
    else:
        verdict = {"level": "good", "code": "ok", "title": f"{total}/10 分：结构基本合格；业务判断仍需人工审查"}
    return {"name": spec.get("name", "看板"), "score": total, "max_score": 10, "scores": scores, "summary": {s: sum(1 for f in findings if f["severity"] == s) for s in SEVERITY},
            "findings": findings, "verdict": verdict, "limits": ["只检查结构，判断不了业务上该不该看这些指标"]}


def _chart(row: dict) -> str:
    kind = (row.get("chart") or "").lower()
    title, note = row.get("title"), row.get("question")
    categories, values = row.get("categories") or [], row.get("values") or []
    fmt = {"pct": (lambda v: viz.fmt_pct(v, 1)), "num": viz.fmt_num}.get(row.get("fmt"), viz.fmt_num)
    if kind == "line":
        return viz.line_chart(categories, row.get("series") or [{"name": title or "指标", "values": values}], title=title, caption=note, fmt=fmt)
    if kind == "paired_bar":
        return viz.paired_bar_chart(categories, row.get("current") or [], row.get("baseline") or [], title=title, caption=note, fmt=fmt)
    if kind == "diverging":
        return viz.diverging_bar_chart(categories, values, title=title, caption=note)
    if kind == "table":
        return viz.section(title or "明细", viz.table(row.get("headers") or [], row.get("rows") or []), lead=note)
    return viz.bar_chart(categories, values, title=title, caption=note, fmt=fmt)


def render(spec: dict, result: dict) -> str:
    plan = spec.get("redesign") or {}
    blocks = [viz.callout("warning", "这是改版原型，不是线上看板", "图中的数字来自审查输入，用于确认结构和读图路径。缺数据的图显示“暂无数据”。")]
    if plan.get("headline"):
        blocks.append(viz.callout("neutral", plan["headline"]))
    if plan.get("kpis"):
        blocks.append(viz.section("首屏：主指标", viz.stat_tiles(plan["kpis"])))
    for group in plan.get("sections") or []:
        blocks.append(viz.section(group.get("title", ""), *[_chart(row) for row in group.get("rows") or []], lead=group.get("lead")))
    rows = [[f["severity"], f["where"], f["problem"], f["fix"]] for f in result["findings"]]
    blocks.append(viz.section(f"审查结果：{result['score']}/10", viz.table(["维度", "得分"], [[k, f"{v}/2"] for k, v in result["scores"].items()], numeric=(1,)),
                              viz.table(["级别", "位置", "问题", "建议"], rows) if rows else viz.paragraph("没有发现结构问题。")))
    return viz.html_report(plan.get("title") or f"{result['name']} · 改版原型", blocks, subtitle=spec.get("audience"), brand="拾穗数据 · 看板审查")


def cmd_review(args: argparse.Namespace) -> int:
    with open(args.spec, encoding=sio.detect_encoding(args.spec)) as handle:
        spec = json.load(handle)
    result = review(spec)
    if args.html:
        viz.save(args.html, render(spec, result))
        result["html_prototype"] = os.path.abspath(args.html)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            handle.write(text)
    print(text)
    return 0


# ---------------------------------------------------------------------------
# usage：访问日志
# ---------------------------------------------------------------------------

EVENT_ALIASES = {
    "view": ("view", "open", "visit", "pageview", "page_view", "打开", "查看", "访问", "浏览"),
    "filter": ("filter", "筛选", "过滤"),
    "drill": ("drill", "drilldown", "drill_down", "下钻", "钻取"),
    "export": ("export", "download", "导出", "下载"),
}
_EVENT_LOOKUP = {alias: kind for kind, aliases in EVENT_ALIASES.items() for alias in aliases}


def _event_kind(raw: str | None) -> str:
    """没有事件类型时按打开处理；认不出的写法归为 other。"""
    key = (raw or "").strip().lower()
    return _EVENT_LOOKUP.get(key, "other") if key else "view"


def _refresh_time(text: str | None) -> time | None:
    if not text:
        return None
    match = re.search(r"(\d{1,2})\s*[:：点]\s*(\d{2}|半)?", text)
    if not match:
        return None
    tail = match.group(2)
    hour, minute = int(match.group(1)), 30 if tail == "半" else int(tail or 0)
    if hour > 23 or minute > 59:
        return None
    return time(hour, minute)


def _avg(value: float) -> str:
    """周均人数保留一位小数，四舍五入（9.25 → 9.3）。"""
    return f"{Decimal(str(value)).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)}"


def _week(day) -> str:
    return (day - timedelta(days=day.weekday())).isoformat()


def _sessions(events: list[dict], gap: timedelta) -> list[dict]:
    sessions = []
    by_user: dict = defaultdict(list)
    for event in events:
        by_user[event["user"]].append(event)
    for user, items in by_user.items():
        items.sort(key=lambda e: e["time"])
        current = None
        for event in items:
            if current is None or event["time"] - current["end"] > gap:
                current = {"user": user, "role": event["role"], "start": event["time"], "end": event["time"], "events": []}
                sessions.append(current)
            current["end"] = event["time"]
            current["events"].append(event)
    for session in sessions:
        kinds = Counter(e["kind"] for e in session["events"])
        session["kinds"] = kinds
        session["modules"] = {e["module"] for e in session["events"] if e["module"]}
    sessions.sort(key=lambda s: s["start"])
    return sessions


def usage(args: argparse.Namespace, spec: dict | None) -> dict:
    tparse = sio.TimeParser(args.tz)
    events, skipped = [], 0
    with sio.open_csv(args.log) as reader:
        header = reader.fieldnames or []
        # 时间、用户必须有；角色是显式指定的，也必须有；事件、模块、明细缺了就降级
        missing = [c for c in (args.time_col, args.user_col, args.role_col) if c and c not in header]
        if missing:
            raise SystemExit(f"日志缺少列：{'、'.join(missing)}。现有列：{'、'.join(header)}")
        for row in reader:
            moment = tparse.try_parse(row.get(args.time_col))
            user = (row.get(args.user_col) or "").strip()
            if moment is None or not user:
                skipped += 1
                continue
            events.append({
                "time": moment, "user": user,
                "kind": _event_kind(row.get(args.event_col) if args.event_col in header else ""),
                "module": (row.get(args.module_col) or "").strip() if args.module_col in header else "",
                "detail": (row.get(args.detail_col) or "").strip() if args.detail_col in header else "",
                "role": (row.get(args.role_col) or "").strip() if args.role_col else "",
            })
    if not events:
        raise SystemExit("日志没有可用的行（时间或用户为空）")

    sessions = _sessions(events, timedelta(minutes=args.session_gap))
    days = sorted({e["time"].date() for e in events})
    weeks = sorted({_week(d) for d in days})
    weekly_users: dict = defaultdict(set)
    weekly_sessions = Counter()
    for s in sessions:
        weekly_users[_week(s["start"].date())].add(s["user"])
        weekly_sessions[_week(s["start"].date())] += 1
    weekly = [{"week": w, "users": len(weekly_users[w]), "sessions": weekly_sessions[w]} for w in weeks]
    # 最后一周只覆盖到周四或更早时不算完整周，不参与前后对比
    full = weeks[:-1] if len(weeks) > 2 and (days[-1] - datetime.fromisoformat(weeks[-1]).date()).days < 4 else weeks
    span = max(1, min(4, len(full) // 2))
    early_weeks, late_weeks = set(full[:span]), set(full[-span:])
    early = sum(len(weekly_users[w]) for w in early_weeks) / span
    late = sum(len(weekly_users[w]) for w in late_weeks) / span

    per_user = Counter(s["user"] for s in sessions)
    total_sessions = len(sessions)
    top = per_user.most_common(3)
    first_users = {s["user"] for s in sessions if _week(s["start"].date()) in early_weeks}
    last_users = {s["user"] for s in sessions if _week(s["start"].date()) in late_weeks}
    role_stats: dict = defaultdict(lambda: {"users": set(), "sessions": 0, "early_users": set(), "early_sessions": 0,
                                            "late_users": set(), "late_sessions": 0})
    for s in sessions:
        stat, week = role_stats[s["role"] or "未标注"], _week(s["start"].date())
        stat["users"].add(s["user"]); stat["sessions"] += 1
        for window, weeks_in in (("early", early_weeks), ("late", late_weeks)):
            if week in weeks_in:
                stat[f"{window}_users"].add(s["user"]); stat[f"{window}_sessions"] += 1
    roles = [{"role": role, **{k: len(v) if isinstance(v, set) else v for k, v in stat.items()}}
             for role, stat in sorted(role_stats.items(), key=lambda kv: -kv[1]["sessions"])]

    refresh = _refresh_time(args.refresh or (spec or {}).get("refresh"))
    hours = Counter(s["start"].hour for s in sessions)
    before = sum(1 for s in sessions if refresh and s["start"].time() < refresh)

    spec_modules = [m["name"] for m in (spec or {}).get("modules") or [] if m.get("name")]
    module_sessions = Counter(m for s in sessions for m in s["modules"])
    modules = [{"name": name, "sessions": module_sessions.get(name, 0), "share": module_sessions.get(name, 0) / total_sessions,
                "in_spec": name in spec_modules} for name in list(dict.fromkeys([*spec_modules, *sorted(module_sessions, key=lambda m: -module_sessions[m])]))]
    filters = Counter(e["detail"] or "未标注" for e in events if e["kind"] == "filter")
    drills = Counter(e["detail"] or "未标注" for e in events if e["kind"] == "drill")
    spec_filters = [str(f) for f in (spec or {}).get("filters") or []]
    export_sessions = [s for s in sessions if s["kinds"].get("export")]
    export_modules = Counter(m for s in export_sessions
                             for m in {e["module"] or "未标注" for e in s["events"] if e["kind"] == "export"})
    export_by_role = Counter(s["role"] or "未标注" for s in export_sessions)
    glance = sum(1 for s in sessions if not (s["kinds"].get("filter") or s["kinds"].get("drill") or s["kinds"].get("export")))

    return {
        "name": (spec or {}).get("name", "看板"),
        "events": len(events), "skipped_rows": skipped, "users": len(per_user), "sessions": total_sessions,
        "range": [days[0].isoformat(), days[-1].isoformat()], "session_gap_minutes": args.session_gap,
        "weekly": weekly, "trend": {"weeks_compared": span, "early_users": early, "late_users": late,
                                    "change": (late - early) / early if early else None},
        "users_detail": {
            "one_time_users": sum(1 for c in per_user.values() if c == 1),
            "top3": [{"user": u, "sessions": c} for u, c in top],
            "top3_share": sum(c for _, c in top) / total_sessions,
            "early_window_users": len(first_users), "retained_from_early": len(first_users & last_users),
        },
        "audience": (spec or {}).get("audience") or "",
        "roles": roles,
        "refresh": {"time": refresh.strftime("%H:%M") if refresh else None, "sessions_before": before,
                    "share_before": before / total_sessions if refresh else None,
                    "hours": {str(h): hours.get(h, 0) for h in range(24)}},
        "modules": modules,
        "logged": {"modules": bool(module_sessions), "filters": bool(filters), "drills": bool(drills)},
        # 日志里完全没有模块或筛选事件时，说明没记录，不能据此判断“没人用”
        "unused_modules": [m["name"] for m in modules if m["in_spec"] and m["sessions"] == 0] if module_sessions else [],
        "always_logged_modules": [m["name"] for m in modules if m["share"] >= 0.95] if len(modules) > 1 else [],
        "filters": dict(filters.most_common()), "unused_filters": [f for f in spec_filters if f not in filters] if filters else [],
        "drills": dict(drills.most_common()),
        "exports": {"sessions": len(export_sessions), "share": len(export_sessions) / total_sessions,
                    "by_module": dict(export_modules.most_common()), "by_role": dict(export_by_role.most_common())},
        "glance_sessions": glance, "glance_share": glance / total_sessions,
    }


def usage_checks(r: dict) -> list[dict]:
    checks = []
    t = r["trend"]
    if t["change"] is not None and t["change"] <= -0.3:
        checks.append({"status": "warn", "title": f"周活跃人数从前 {t['weeks_compared']} 周平均 {_avg(t['early_users'])} 人降到最近 {_avg(t['late_users'])} 人（{viz.fmt_signed_pct(t['change'], 0)}）",
                       "detail": "先看下面按角色的变化，找出是谁不来了，再去问原因。"})
    gone = [x for x in r["roles"] if x["early_sessions"] and not x["late_sessions"] and x["role"] != "未标注"]
    if gone:
        names = "、".join(f"{x['role']}（{x['users']} 人）" for x in gone)
        outside = [x["role"] for x in gone if r["audience"] and x["role"] not in r["audience"]]
        detail = "这类角色流失通常说明看板没回答他们的问题，改版前先访谈。"
        if outside:
            detail += f"其中{'、'.join(outside)}不在看板描述的目标受众（{r['audience']}）里，先确认这版看板要不要服务他们。"
        checks.append({"status": "warn", "title": f"{names}最近 {t['weeks_compared']} 周没有打开过看板", "detail": detail})
    u = r["users_detail"]
    if u["one_time_users"] and u["one_time_users"] / r["users"] >= 0.2:
        checks.append({"status": "info", "title": f"{u['one_time_users']} 个用户只打开过一次", "detail": "打开一次就不再来，通常是看不懂或没找到想要的东西。"})
    if r["users"] >= 5 and u["top3_share"] >= 0.6:
        checks.append({"status": "warn", "title": f"前 3 个用户贡献了 {viz.fmt_pct(u['top3_share'], 0)} 的访问",
                       "detail": "看板实际只服务少数人，审查时以他们的决策为准，或者确认目标受众是不是写错了。"})
    ref = r["refresh"]
    if ref["share_before"] is not None and ref["share_before"] >= 0.15:
        checks.append({"status": "warn", "title": f"{viz.fmt_pct(ref['share_before'], 0)} 的访问发生在 {ref['time']} 刷新之前",
                       "detail": "这些人看到的是前一天的旧数据，可能还以为是最新的。在看板显著位置显示数据更新时间；数据能更早产出的话把刷新提前。"})
    if r["always_logged_modules"]:
        checks.append({"status": "info", "title": "、".join(f"「{m}」" for m in r["always_logged_modules"]) + "出现在几乎每个会话里",
                       "detail": "模块事件可能是页面加载时自动记录的曝光，不是用户主动点开。问清埋点口径再解读模块使用率；首屏以下的模块可能根本没有曝光记录。"})
    missing = [name for key, name in (("modules", "模块"), ("filters", "筛选"), ("drills", "下钻")) if not r["logged"][key]]
    if missing:
        checks.append({"status": "info", "title": f"日志里没有{'、'.join(missing)}事件",
                       "detail": "可能是埋点没记录，也可能确实没人用，先问清埋点范围。相关结论写“日志未记录”。"})
    if r["unused_modules"]:
        checks.append({"status": "warn", "title": f"{len(r['unused_modules'])} 个模块在 {r['range'][0]} ~ {r['range'][1]} 没人点开过：{'、'.join(r['unused_modules'])}",
                       "detail": "先确认日志是否记录模块级事件；确实没人用的模块，改版时删掉或移到专题页。"})
    if r["unused_filters"]:
        checks.append({"status": "info", "title": f"筛选项没人用过：{'、'.join(r['unused_filters'])}", "detail": ""})
    ex = r["exports"]
    if ex["share"] >= 0.15:
        top_module = next(iter(ex["by_module"]), "未标注")
        top_role = next(iter(ex["by_role"]), "")
        who = f"，主要是{top_role}" if top_role and top_role != "未标注" else ""
        checks.append({"status": "warn", "title": f"{viz.fmt_pct(ex['share'], 0)} 的会话里有导出{who}，导出最多的模块是「{top_module}」",
                       "detail": "导出说明看板没直接回答问题，用户拿数据去别处分析。问清导出后做了什么计算，把它做进看板（通常是下钻维度或拆解指标）。"})
    if r["glance_share"] >= 0.7:
        checks.append({"status": "info", "title": f"{viz.fmt_pct(r['glance_share'], 0)} 的会话只看不操作（没有筛选、下钻、导出）",
                       "detail": "首屏承担了大部分价值，首屏的主指标和异常提示最值得打磨。"})
    if r["skipped_rows"]:
        checks.append({"status": "warn", "title": f"{r['skipped_rows']} 行日志时间或用户为空，已跳过", "detail": ""})
    return checks


def usage_html(r: dict) -> str:
    blocks = []
    t, u, ref, ex = r["trend"], r["users_detail"], r["refresh"], r["exports"]
    tiles = [
        {"label": "访问人数", "value": viz.fmt_num(r["users"]), "note": f"{r['range'][0]} ~ {r['range'][1]}"},
        {"label": "周活跃（最近）", "value": f"{_avg(t['late_users'])} 人", "delta": f"{viz.fmt_signed_pct(t['change'], 0)} vs 最早 {t['weeks_compared']} 周" if t["change"] is not None else "",
         "tone": "bad" if (t["change"] or 0) <= -0.3 else "neutral"},
        {"label": "刷新前打开", "value": viz.fmt_pct(ref["share_before"], 0) if ref["share_before"] is not None else "—", "note": f"刷新时间 {ref['time'] or '未知'}"},
        {"label": "会话里有导出", "value": viz.fmt_pct(ex["share"], 0), "note": f"{viz.fmt_num(ex['sessions'])} / {viz.fmt_num(r['sessions'])} 个会话"},
    ]
    blocks.append(viz.section(f"{r['name']} · 使用情况", viz.stat_tiles(tiles)))
    items = [{"status": c["status"], "title": c["title"], "detail": c["detail"]} for c in r["checks"]] or \
        [{"status": "pass", "title": "没有发现使用层面的明显问题", "detail": ""}]
    blocks.append(viz.section("发现", viz.checklist(items), lead="日志只能说明“怎么用”，不能说明“为什么”。结论要和用户访谈一起看。"))
    blocks.append(viz.section("有没有人在看", viz.line_chart([w["week"][5:] for w in r["weekly"]], [{"name": "周活跃人数", "values": [w["users"] for w in r["weekly"]]}],
                                                       title="每周打开看板的人数", caption="按周一所在日期标注", fmt=viz.fmt_num),
                              viz.table(["角色", "人数", "会话", f"最早 {t['weeks_compared']} 周（人 / 会话）", f"最近 {t['weeks_compared']} 周（人 / 会话）"],
                                        [[x["role"], viz.fmt_num(x["users"]), viz.fmt_num(x["sessions"]),
                                          f"{x['early_users']} / {x['early_sessions']}", f"{x['late_users']} / {x['late_sessions']}"] for x in r["roles"]],
                                        numeric=(1, 2, 3, 4))))
    hours = [h for h in range(24) if ref["hours"][str(h)]]
    cutoff = int(ref["time"][:2]) if ref["time"] else -1
    caption = (f"数据每天 {ref['time']} 刷新，{viz.fmt_num(ref['sessions_before'])} 个会话开始得更早，看到的是前一天的数据"
               if ref["time"] else "spec 里没有刷新时间，可用 --refresh 指定")
    blocks.append(viz.section("什么时候看", viz.bar_chart(
        [f"{h:02d}:00" for h in hours], [ref["hours"][str(h)] for h in hours], title="会话开始的时间（按小时）", caption=caption,
        colors=["var(--warning)" if h < cutoff else "var(--series-1)" for h in hours],
        labels=[f"{viz.fmt_num(ref['hours'][str(h)])} · 刷新前" if h < cutoff else viz.fmt_num(ref["hours"][str(h)]) for h in hours])))
    mods = r["modules"]
    blocks.append(viz.section("哪些模块有人用", viz.bar_chart([m["name"] for m in mods], [m["share"] for m in mods],
                                                       title="点开过这个模块的会话占比", fmt=lambda v: viz.fmt_pct(v, 0))))
    rows = [["筛选", k, viz.fmt_num(v)] for k, v in r["filters"].items()] + [["下钻", k, viz.fmt_num(v)] for k, v in r["drills"].items()] + \
           [["导出（按会话）", k, viz.fmt_num(v)] for k, v in ex["by_module"].items()]
    if rows:
        blocks.append(viz.section("筛选、下钻和导出", viz.table(["操作", "字段或模块", "次数"], rows, numeric=(2,))))
    return viz.html_report(f"{r['name']} · 访问日志分析", blocks, subtitle=f"{viz.fmt_num(r['sessions'])} 个会话 · {viz.fmt_num(r['users'])} 人", brand="拾穗数据 · 看板审查")


def cmd_usage(args: argparse.Namespace) -> int:
    spec = None
    if args.spec:
        with open(args.spec, encoding=sio.detect_encoding(args.spec)) as handle:
            spec = json.load(handle)
    result = usage(args, spec)
    result["checks"] = usage_checks(result)
    if args.html:
        viz.save(args.html, usage_html(result))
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


def main() -> int:
    parser = argparse.ArgumentParser(description="看板审查工具（拾穗数据技能库）")
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("review", help="结构审查并生成改版原型")
    r.add_argument("--spec", required=True, help="看板描述 JSON，见 references/spec-format.md")
    r.add_argument("--html", help="输出改版原型 HTML")
    r.add_argument("--json", help="同时把 JSON 写入文件")
    r.set_defaults(func=cmd_review)

    u = sub.add_parser("usage", help="分析访问日志：活跃趋势、刷新前访问、模块与筛选使用、导出")
    u.add_argument("--log", required=True, help="访问日志 CSV，一行一个事件，格式见 references/usage-log.md")
    u.add_argument("--spec", help="看板描述 JSON，用来找出没人用的模块和筛选项，并读取刷新时间")
    u.add_argument("--time-col", default="event_time", help="事件时间列，默认 event_time")
    u.add_argument("--user-col", default="user_id", help="用户列，默认 user_id")
    u.add_argument("--event-col", default="event", help="事件类型列，默认 event；没有这一列时全部按打开处理")
    u.add_argument("--module-col", default="module", help="模块列，默认 module")
    u.add_argument("--detail-col", default="detail", help="筛选字段或下钻维度列，默认 detail")
    u.add_argument("--role-col", help="用户角色或部门列")
    u.add_argument("--refresh", help="每日刷新时间，例如 09:00；默认从 spec 的 refresh 里读")
    u.add_argument("--session-gap", type=int, default=30, help="同一用户两次事件相隔多少分钟算新会话，默认 30")
    u.add_argument("--tz", default="+08:00", help="业务时区，带时区的时间会换算到这里，默认 +08:00")
    u.add_argument("--html", help="输出 HTML 报告路径")
    u.add_argument("--json", help="同时把 JSON 写入文件")
    u.set_defaults(func=cmd_usage)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(sio.run_cli(main))
