#!/usr/bin/env python3
"""指标口径对账：在同一份明细上按多套口径计算，并把差异拆到每一条口径规则（仅依赖 Python 标准库）。

  python3 metric_diff.py reconcile --spec spec.json --csv orders.csv --html reconcile.html

口径定义写成 JSON，格式见 references/spec-format.md。脚本回答“差在哪几条规则、各差多少、是哪些行”，
不回答“哪套口径是对的”，那是业务决策。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sskit_viz as viz  # noqa: E402
import sskit_io as sio  # noqa: E402

AGGS = ("count", "count_distinct", "sum")
OPS = {
    "eq": "等于", "ne": "不等于", "in": "属于", "not_in": "不属于",
    "gt": "大于", "gte": "大于等于", "lt": "小于", "lte": "小于等于",
    "null": "为空", "not_null": "不为空",
}
MAX_COMPONENTS = 10
SAMPLE_ROWS = 5


# ---------------------------------------------------------------------------
# 口径定义
# ---------------------------------------------------------------------------

def _text(value) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _fail(message: str):
    raise SystemExit(f"口径定义有误：{message}")


def _norm_filter(raw: dict, where: str) -> dict:
    if not isinstance(raw, dict) or not raw.get("column") or raw.get("op") not in OPS:
        _fail(f"{where} 的过滤规则需要 column 和 op（{'、'.join(OPS)}）：{raw}")
    op = raw["op"]
    value = raw.get("value")
    if op in ("in", "not_in"):
        if not isinstance(value, list) or not value:
            _fail(f"{where} 的 {op} 规则需要非空数组 value")
        value = [_text(v) for v in value]
    elif op in ("null", "not_null"):
        value = None
    elif value is None:
        _fail(f"{where} 的 {op} 规则缺少 value")
    elif op in ("gt", "gte", "lt", "lte"):
        try:
            value = float(value)
        except (TypeError, ValueError):
            _fail(f"{where} 的 {op} 规则 value 必须是数字")
    else:
        value = _text(value)
    name = raw.get("name") or f"{raw['column']} {OPS[op]}"
    return {"name": str(name), "column": raw["column"], "op": op, "value": value}


def _norm_filters(raw, where: str) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, list):
        _fail(f"{where} 的 filters 应是数组")
    out = {}
    for item in raw:
        rule = _norm_filter(item, where)
        if rule["name"] in out:
            _fail(f"{where} 里有两条同名过滤规则：{rule['name']}，同名规则会被当成同一条来对比")
        out[rule["name"]] = rule
    return out


def _norm_agg(raw, where: str) -> dict:
    if not isinstance(raw, dict) or raw.get("agg") not in AGGS:
        _fail(f"{where} 需要 agg（{'、'.join(AGGS)}）")
    if raw["agg"] != "count" and not raw.get("column"):
        _fail(f"{where} 的 {raw['agg']} 需要 column")
    return {"agg": raw["agg"], "column": raw.get("column") if raw["agg"] != "count" else None,
            "filters": _norm_filters(raw.get("filters"), where)}


def _norm_time(raw, where: str):
    if raw is None:
        return None
    if not isinstance(raw, dict) or not raw.get("column"):
        _fail(f"{where} 的 time 需要 column")
    tz = raw.get("tz", "+08:00")
    sio.parse_offset(tz)
    parser = sio.TimeParser(tz)
    bounds = []
    for key in ("start", "end"):
        text = raw.get(key)
        if text is None:
            bounds.append(None)
            continue
        moment = parser.try_parse(str(text))
        if moment is None:
            _fail(f"{where} 的 time.{key} 无法解析：{text}")
        if key == "end" and len(str(text).strip()) <= 10:
            moment += timedelta(days=1)  # 只写日期时，结束日整天都算在内
            bounds.append((moment, False))
        else:
            bounds.append((moment, key == "end"))
    return {"column": raw["column"], "tz": tz, "start": raw.get("start"), "end": raw.get("end"),
            "lower": bounds[0][0] if bounds[0] else None, "upper": bounds[1]}


def _norm_dedup(raw, where: str):
    if raw is None or raw == []:
        return None
    if isinstance(raw, list):
        raw = {"keys": raw}
    if not isinstance(raw, dict) or not raw.get("keys"):
        _fail(f"{where} 的 dedup 需要 keys")
    keep = raw.get("keep", "last")
    if keep not in ("first", "last"):
        _fail(f"{where} 的 dedup.keep 只能是 first 或 last")
    return {"keys": [str(k) for k in raw["keys"]], "order_by": raw.get("order_by"), "keep": keep}


def load_spec(path: str, base: str | None) -> dict:
    with open(path, encoding="utf-8") as handle:
        spec = json.load(handle)
    raw_defs = spec.get("definitions")
    if not isinstance(raw_defs, dict) or not raw_defs:
        _fail("需要 definitions，至少一套口径")
    defs = {}
    for name, raw in raw_defs.items():
        where = f"口径「{name}」"
        ratio = "numerator" in raw or "denominator" in raw
        if ratio and not ("numerator" in raw and "denominator" in raw):
            _fail(f"{where} 是比率指标时 numerator 和 denominator 都要写")
        if not ratio and "value" not in raw:
            _fail(f"{where} 需要 value，或者 numerator + denominator")
        parts = {"numerator": _norm_agg(raw["numerator"], f"{where}.numerator"),
                 "denominator": _norm_agg(raw["denominator"], f"{where}.denominator")} if ratio \
            else {"value": _norm_agg(raw["value"], f"{where}.value")}
        defs[name] = {"name": name, "ratio": ratio, "parts": parts,
                      "filters": _norm_filters(raw.get("filters"), where),
                      "time": _norm_time(raw.get("time"), where),
                      "dedup": _norm_dedup(raw.get("dedup"), where)}
    kinds = {d["ratio"] for d in defs.values()}
    if len(kinds) > 1:
        _fail("比率口径和非比率口径不能放在一起对账")
    names = list(defs)
    base = base or names[0]
    if base not in defs:
        _fail(f"--base 指定的口径不存在：{base}")
    return {"metric": spec.get("metric", "指标"), "unit": spec.get("unit", ""), "defs": defs, "base": base,
            "parts": list(defs[base]["parts"])}


# ---------------------------------------------------------------------------
# 规则描述
# ---------------------------------------------------------------------------

def describe_filter(rule: dict | None) -> str:
    if rule is None:
        return "不限制"
    value = rule["value"]
    if isinstance(value, list):
        value = "[" + ", ".join(value) + "]"
    elif isinstance(value, float):
        value = _text(value)
    return f"{rule['column']} {OPS[rule['op']]}" + (f" {value}" if value is not None else "")


def describe_time(time: dict | None) -> str:
    if time is None:
        return "不限制"
    return f"{time['column']} 在 {time['start'] or '不限'} ~ {time['end'] or '不限'}（{time['tz']}）"


def describe_dedup(dedup: dict | None) -> str:
    if dedup is None:
        return "不去重"
    keep = "最新" if dedup["keep"] == "last" else "最早"
    order = f"，按 {dedup['order_by']} 保留{keep}一条" if dedup.get("order_by") else f"，保留文件里{'最后一条' if dedup['keep'] == 'last' else '第一条'}"
    return f"按 {'+'.join(dedup['keys'])} 去重{order}"


def describe_agg(agg: dict) -> str:
    if agg["agg"] == "count":
        return "count(*)"
    if agg["agg"] == "count_distinct":
        return f"count(distinct {agg['column']})"
    return f"sum({agg['column']})"


def _agg_key(agg: dict) -> tuple:
    return agg["agg"], agg["column"]


def _filter_key(rule: dict | None):
    return None if rule is None else (rule["column"], rule["op"], json.dumps(rule["value"], ensure_ascii=False))


def _time_key(time: dict | None):
    return None if time is None else (time["column"], time["tz"], time["lower"], time["upper"])


def _dedup_key(dedup: dict | None):
    return None if dedup is None else (tuple(dedup["keys"]), dedup.get("order_by"), dedup["keep"])


# ---------------------------------------------------------------------------
# 差异来源（组件）
# ---------------------------------------------------------------------------

def components_between(a: dict, b: dict, parts: list[str]) -> list[dict]:
    """列出 a、b 两套口径之间不同的规则。每条是一个可以单独切换的组件。"""
    comps = []

    def add_filters(fa: dict, fb: dict, scope: str, label: str):
        for name in list(dict.fromkeys([*fa, *fb])):
            ra, rb = fa.get(name), fb.get(name)
            if _filter_key(ra) != _filter_key(rb):
                comps.append({"name": f"{label}{name}", "kind": "filter", "scope": scope,
                              "a": ra, "b": rb, "a_text": describe_filter(ra), "b_text": describe_filter(rb)})

    add_filters(a["filters"], b["filters"], "all", "")
    for part in parts:
        label = {"numerator": "分子·", "denominator": "分母·", "value": ""}[part]
        add_filters(a["parts"][part]["filters"], b["parts"][part]["filters"], part, label)
    if _time_key(a["time"]) != _time_key(b["time"]):
        comps.append({"name": "时间口径", "kind": "time", "scope": "all", "a": a["time"], "b": b["time"],
                      "a_text": describe_time(a["time"]), "b_text": describe_time(b["time"])})
    if _dedup_key(a["dedup"]) != _dedup_key(b["dedup"]):
        comps.append({"name": "去重", "kind": "dedup", "scope": "all", "a": a["dedup"], "b": b["dedup"],
                      "a_text": describe_dedup(a["dedup"]), "b_text": describe_dedup(b["dedup"])})
    for part in parts:
        pa, pb = a["parts"][part], b["parts"][part]
        if _agg_key(pa) != _agg_key(pb):
            label = {"numerator": "分子聚合", "denominator": "分母聚合", "value": "聚合方式"}[part]
            comps.append({"name": label, "kind": "agg", "scope": part, "a": pa, "b": pb,
                          "a_text": describe_agg(pa), "b_text": describe_agg(pb)})
    return comps


def comp_columns(comp: dict) -> list[str]:
    if comp["kind"] == "filter":
        columns = [r["column"] for r in (comp["a"], comp["b"]) if r]
    elif comp["kind"] == "time":
        columns = [t["column"] for t in (comp["a"], comp["b"]) if t]
    elif comp["kind"] == "dedup":
        columns = [col for dd in (comp["a"], comp["b"]) if dd for col in [*dd["keys"], dd.get("order_by")] if col]
    else:
        columns = [agg["column"] for agg in (comp["a"], comp["b"]) if agg["column"]]
    return list(dict.fromkeys(columns))


# ---------------------------------------------------------------------------
# 读数据
# ---------------------------------------------------------------------------

class Data:
    def __init__(self, path: str, spec: dict):
        self.columns: list[str] = []
        self.rows: list[dict] = []
        needed = set()
        for d in spec["defs"].values():
            for rule in d["filters"].values():
                needed.add(rule["column"])
            for agg in d["parts"].values():
                if agg["column"]:
                    needed.add(agg["column"])
                for rule in agg["filters"].values():
                    needed.add(rule["column"])
            if d["time"]:
                needed.add(d["time"]["column"])
            if d["dedup"]:
                needed.update(d["dedup"]["keys"])
                if d["dedup"].get("order_by"):
                    needed.add(d["dedup"]["order_by"])
        with sio.open_csv(path) as reader:
            self.columns = list(reader.fieldnames or [])
            missing = sorted(c for c in needed if c not in self.columns)
            if missing:
                raise SystemExit(f"CSV 缺少口径里用到的列：{'、'.join(missing)}。现有列：{'、'.join(self.columns)}")
            self.id_columns = self._id_columns(spec, needed)
            keep = sorted(needed | set(self.id_columns))
            for row in reader:
                self.rows.append({c: (row.get(c) or "").strip() for c in keep})
        if not self.rows:
            raise SystemExit("CSV 没有数据行")
        self._time_cache: dict = {}
        self._dedup_cache: dict = {}
        self.time_issues: dict = {}

    def _id_columns(self, spec: dict, needed: set) -> list[str]:
        for d in spec["defs"].values():
            if d["dedup"]:
                return d["dedup"]["keys"]
        for name in self.columns:
            low = name.lower()
            if low.endswith("_id") or low == "id":
                return [name]
        return [self.columns[0]] if self.columns else []

    def times(self, column: str, tz: str) -> list:
        key = (column, tz)
        if key not in self._time_cache:
            parser = sio.TimeParser(tz)
            values, bad = [], 0
            for row in self.rows:
                text = row[column]
                moment = parser.try_parse(text) if text else None
                if text and moment is None:
                    bad += 1
                values.append(moment)
            self._time_cache[key] = values
            self.time_issues[column] = {"blank": sum(1 for r in self.rows if not r[column]), "unparsed": bad}
        return self._time_cache[key]

    def kept(self, dedup: dict | None) -> list[bool]:
        """去重在过滤之前做：同一个键只保留一行，这和 SQL 里 row_number() 取一条再过滤一致。"""
        if dedup is None:
            return [True] * len(self.rows)
        key = _dedup_key(dedup)
        if key in self._dedup_cache:
            return self._dedup_cache[key]
        parser = sio.TimeParser()
        best: dict = {}
        for i, row in enumerate(self.rows):
            k = tuple(row[c] for c in dedup["keys"])
            if dedup.get("order_by"):
                text = row[dedup["order_by"]]
                moment = parser.try_parse(text) if text else None
                rank = (1, moment.isoformat()) if moment else (0, text)
            else:
                rank = (0, f"{i:012d}")
            if k not in best:
                best[k] = (rank, i)
                continue
            if (rank > best[k][0]) if dedup["keep"] == "last" else (rank < best[k][0]):
                best[k] = (rank, i)
            elif rank == best[k][0] and dedup["keep"] == "last":
                best[k] = (rank, i)
        flags = [False] * len(self.rows)
        for _, i in best.values():
            flags[i] = True
        self._dedup_cache[key] = flags
        return flags


SQL_NULLS = {"", "null", "\\n", "nan"}


def is_blank(value: str | None) -> bool:
    """只把数据库导出的 NULL 写法当空值。none、n/a 之类在业务枚举里可能是正常取值（例如 refund_status=none）。"""
    return value is None or value.strip().lower() in SQL_NULLS


def passes(rule: dict | None, value: str) -> bool:
    """按 SQL 语义判断：空值和任何值比较都不成立，所以 != 和 NOT IN 也会排除空值。"""
    if rule is None:
        return True
    op = rule["op"]
    blank = is_blank(value)
    if op == "null":
        return blank
    if op == "not_null":
        return not blank
    if blank:
        return False
    if op in ("gt", "gte", "lt", "lte"):
        try:
            number = float(value.replace(",", ""))
        except ValueError:
            return False
        return {"gt": number > rule["value"], "gte": number >= rule["value"],
                "lt": number < rule["value"], "lte": number <= rule["value"]}[op]
    if op == "eq":
        return value == rule["value"]
    if op == "ne":
        return value != rule["value"]
    if op == "in":
        return value in rule["value"]
    return value not in rule["value"]


def in_window(time: dict | None, moment) -> bool:
    if time is None:
        return True
    if moment is None:
        return False
    if time["lower"] is not None and moment < time["lower"]:
        return False
    if time["upper"] is not None:
        upper, inclusive = time["upper"]
        if moment > upper or (moment == upper and not inclusive):
            return False
    return True


def number(value: str):
    if is_blank(value):
        return None
    try:
        result = float(value.replace(",", ""))
    except ValueError:
        return None
    return result if math.isfinite(result) else None


# ---------------------------------------------------------------------------
# 计算
# ---------------------------------------------------------------------------

class Engine:
    """把每行在各组件 a / b 两个版本下是否通过记成签名，按签名汇总，之后任意组合都只在签名上算。"""

    def __init__(self, data: Data, a: dict, b: dict, parts: list[str], comps: list[dict]):
        self.data, self.a, self.b, self.parts, self.comps = data, a, b, parts, comps
        n = len(data.rows)
        common_flags = [True] * n
        # 两套口径完全相同的规则：先算一遍，不通过的行直接不参与
        for name, rule in a["filters"].items():
            if _filter_key(rule) == _filter_key(b["filters"].get(name)):
                col = rule["column"]
                common_flags = [ok and passes(rule, row[col]) for ok, row in zip(common_flags, data.rows)]
        if _time_key(a["time"]) == _time_key(b["time"]) and a["time"]:
            moments = data.times(a["time"]["column"], a["time"]["tz"])
            common_flags = [ok and in_window(a["time"], m) for ok, m in zip(common_flags, moments)]
        if _dedup_key(a["dedup"]) == _dedup_key(b["dedup"]):
            common_flags = [ok and k for ok, k in zip(common_flags, data.kept(a["dedup"]))]
        part_common = {}
        for part in parts:
            flags = [True] * n
            for name, rule in a["parts"][part]["filters"].items():
                if _filter_key(rule) == _filter_key(b["parts"][part]["filters"].get(name)):
                    flags = [ok and passes(rule, row[rule["column"]]) for ok, row in zip(flags, data.rows)]
            part_common[part] = flags

        comp_flags = []
        for comp in comps:
            pair = []
            for side in ("a", "b"):
                if comp["kind"] == "filter":
                    rule = comp[side]
                    pair.append([passes(rule, row[rule["column"]]) for row in data.rows] if rule else [True] * n)
                elif comp["kind"] == "time":
                    t = comp[side]
                    pair.append([in_window(t, m) for m in data.times(t["column"], t["tz"])] if t else [True] * n)
                elif comp["kind"] == "dedup":
                    pair.append(data.kept(comp[side]))
                else:
                    pair.append(None)
            comp_flags.append(pair)

        self.groups: dict = {}
        self.row_sig: list = [None] * n
        for i, row in enumerate(data.rows):
            if not common_flags[i]:
                continue
            sig = tuple((flags[0][i], flags[1][i]) if flags[0] is not None else None for flags in comp_flags)
            sig += tuple(part_common[p][i] for p in parts)
            group = self.groups.get(sig)
            if group is None:
                group = self.groups[sig] = {"count": 0}
                for part in parts:
                    for side in ("a", "b"):
                        agg = (a if side == "a" else b)["parts"][part]
                        group[(part, side)] = set() if agg["agg"] == "count_distinct" else 0.0
            group["count"] += 1
            self.row_sig[i] = sig
            for part in parts:
                for side in ("a", "b"):
                    agg = (a if side == "a" else b)["parts"][part]
                    if agg["agg"] == "count":
                        group[(part, side)] += 1
                    elif agg["agg"] == "count_distinct":
                        if not is_blank(row[agg["column"]]):
                            group[(part, side)].add(row[agg["column"]])
                    else:
                        value = number(row[agg["column"]])
                        if value is not None:
                            group[(part, side)] += value
        self.k = len(comps)
        self._cache: dict = {}

    def included(self, sig: tuple, mask: int, part: str) -> bool:
        for j, comp in enumerate(self.comps):
            if comp["kind"] == "agg" or (comp["scope"] not in ("all", part)):
                continue
            if not sig[j][1 if mask >> j & 1 else 0]:
                return False
        return sig[self.k + self.parts.index(part)]

    def part_value(self, mask: int, part: str) -> float:
        side = "a"
        for j, comp in enumerate(self.comps):
            if comp["kind"] == "agg" and comp["scope"] == part and mask >> j & 1:
                side = "b"
        source = self.a if side == "a" else self.b
        distinct = source["parts"][part]["agg"] == "count_distinct"
        total: float | set = set() if distinct else 0.0
        for sig, group in self.groups.items():
            if self.included(sig, mask, part):
                if distinct:
                    total |= group[(part, side)]
                else:
                    total += group[(part, side)]
        return float(len(total)) if distinct else total

    def value(self, mask: int) -> dict:
        if mask not in self._cache:
            if "value" in self.parts:
                v = self.part_value(mask, "value")
                self._cache[mask] = {"value": v}
            else:
                num, den = self.part_value(mask, "numerator"), self.part_value(mask, "denominator")
                self._cache[mask] = {"value": num / den if den else None, "numerator": num, "denominator": den}
        return self._cache[mask]

    def rows_flipped(self, j: int) -> dict:
        """只切换第 j 个组件时，进出结果的行。共用规则看分母（比率）或指标本身。

        样本按这条规则涉及的列的取值分桶轮流取，避免全是同一种情况（例如退款行把空值行挤掉）。
        """
        scope = self.comps[j]["scope"]
        part = scope if scope in self.parts else self.parts[-1]
        moves = {}
        for sig in self.groups:
            before, after = self.included(sig, 0, part), self.included(sig, 1 << j, part)
            if before != after:
                moves[sig] = "dropped" if before else "added"
        columns = comp_columns(self.comps[j])
        buckets: dict = {"dropped": {}, "added": {}}
        counts = {"dropped": 0, "added": 0}
        for i, sig in enumerate(self.row_sig):
            side = moves.get(sig) if sig is not None else None
            if side is None:
                continue
            counts[side] += 1
            bucket = buckets[side].setdefault(tuple(self.data.rows[i][c] for c in columns), [])
            if len(bucket) < SAMPLE_ROWS:
                bucket.append(i)
        return {"dropped": _interleave(list(buckets["dropped"].values())),
                "added": _interleave(list(buckets["added"].values())),
                "dropped_count": counts["dropped"], "added_count": counts["added"]}


def _interleave(groups: list[list[int]]) -> list[int]:
    """从每个桶里轮流取，凑够 SAMPLE_ROWS 行。"""
    picked = []
    for i in range(SAMPLE_ROWS):
        for rows in groups:
            if i < len(rows) and len(picked) < SAMPLE_ROWS:
                picked.append(rows[i])
    return sorted(picked)


def shapley(engine: Engine) -> tuple[list[float | None], list[float | None]]:
    k = engine.k
    full = (1 << k) - 1
    weights = [math.factorial(s) * math.factorial(k - s - 1) / math.factorial(k) for s in range(k)]
    base = engine.value(0)["value"]
    shap: list[float | None] = []
    solo: list[float | None] = []
    for j in range(k):
        bit = 1 << j
        total = 0.0
        broken = False
        others = full & ~bit
        subset = others
        while True:
            with_j, without = engine.value(subset | bit)["value"], engine.value(subset)["value"]
            if with_j is None or without is None:
                broken = True
                break
            total += weights[bin(subset).count("1")] * (with_j - without)
            if subset == 0:
                break
            subset = (subset - 1) & others
        shap.append(None if broken else total)
        flipped = engine.value(bit)["value"]
        solo.append(None if flipped is None or base is None else flipped - base)
    return shap, solo


# ---------------------------------------------------------------------------
# 检查
# ---------------------------------------------------------------------------

def run_checks(data: Data, spec: dict, results: dict) -> list[dict]:
    checks = []
    seen_values: dict[str, set] = {}

    def values_of(column: str) -> set:
        if column not in seen_values:
            seen_values[column] = {row[column] for row in data.rows if not is_blank(row[column])}
        return seen_values[column]

    reported = set()
    # 同一条规则可能出现在几套口径里，按规则内容合并，只报一次
    users: dict = {}
    for d in spec["defs"].values():
        for rule in list(d["filters"].values()) + [r for agg in d["parts"].values() for r in agg["filters"].values()]:
            entry = users.setdefault(_filter_key(rule), {"rule": rule, "defs": []})
            if d["name"] not in entry["defs"]:
                entry["defs"].append(d["name"])
    for entry in users.values():
        rule, owners = entry["rule"], "「" + "」「".join(entry["defs"]) + "」"
        if rule["op"] in ("eq", "ne", "in", "not_in"):
            wanted = rule["value"] if isinstance(rule["value"], list) else [rule["value"]]
            absent = [v for v in wanted if v not in values_of(rule["column"])]
            if absent:
                present = sorted(values_of(rule["column"]))
                shown = "、".join(present[:12]) + ("等" if len(present) > 12 else "")
                checks.append({"status": "fail" if len(absent) == len(wanted) else "warn", "definition": "、".join(entry["defs"]),
                               "title": f"{owners}的规则「{rule['name']}」用到的值在数据里不存在：{'、'.join(absent)}",
                               "detail": f"{rule['column']} 实际出现的值：{shown}。可能是拼写错了或枚举值变了，这个值等于没起作用。"})
        if rule["op"] in ("ne", "not_in"):
            blank_values = [row[rule["column"]] for row in data.rows if is_blank(row[rule["column"]])]
            if blank_values:
                empty = sum(1 for v in blank_values if v is None or not v.strip())
                caveat = (f"其中 {empty} 行是空单元格：CSV 分不出 NULL 和空字符串 ''，这里按 NULL 算；"
                          f"如果库里存的是 ''，SQL 不会排除它们，结果以库里实际取值为准。") if empty else ""
                checks.append({"status": "warn", "definition": "、".join(entry["defs"]),
                               "title": f"{owners}的规则「{rule['name']}」会把 {len(blank_values)} 行空值一起排除",
                               "detail": f"SQL 里 {rule['column']} {'!=' if rule['op'] == 'ne' else 'NOT IN'} … 对 NULL 不成立。空值行要保留的话，要写成 ({rule['column']} IS NULL OR …)。" + caveat})
    for d in spec["defs"].values():
        for part, agg in d["parts"].items():
            if agg["agg"] == "sum":
                bad = sum(1 for row in data.rows if not is_blank(row[agg["column"]]) and number(row[agg["column"]]) is None)
                blanks = sum(1 for row in data.rows if is_blank(row[agg["column"]]))
                if bad and ("sum", agg["column"]) not in reported:
                    reported.add(("sum", agg["column"]))
                    checks.append({"status": "warn", "definition": d["name"],
                                   "title": f"{agg['column']} 有 {bad} 行不是数字，求和时被跳过", "detail": ""})
                if blanks and ("blank", agg["column"]) not in reported:
                    reported.add(("blank", agg["column"]))
                    checks.append({"status": "info", "definition": d["name"],
                                   "title": f"{agg['column']} 有 {blanks} 行为空，求和时按 0 处理", "detail": ""})
        if d["time"]:
            data.times(d["time"]["column"], d["time"]["tz"])
            issue = data.time_issues[d["time"]["column"]]
            if issue["unparsed"] and ("time", d["time"]["column"]) not in reported:
                reported.add(("time", d["time"]["column"]))
                checks.append({"status": "warn", "definition": d["name"],
                               "title": f"{d['time']['column']} 有 {issue['unparsed']} 行无法解析成时间，任何时间窗口都不会包含它们",
                               "detail": ""})

    # 重复主键与去重
    for d in spec["defs"].values():
        if d["dedup"]:
            dup = sum(1 for flag in data.kept(d["dedup"]) if not flag)
            keys = "+".join(d["dedup"]["keys"])
            undeduped = [o["name"] for o in spec["defs"].values() if o["dedup"] is None]
            if dup and undeduped and ("dup", keys) not in reported:
                reported.add(("dup", keys))
                checks.append({"status": "warn", "definition": "、".join(undeduped),
                               "title": f"数据里有 {dup} 行按 {keys} 重复，「{'」「'.join(undeduped)}」没有去重",
                               "detail": "重复行会被重复计数或重复求和。"})

    # 比率：分子应是分母的子集
    for name, result in results.items():
        d = spec["defs"][name]
        if not d["ratio"]:
            continue
        num, den = d["parts"]["numerator"], d["parts"]["denominator"]
        engine = result["engine"]
        if num["agg"] == "count_distinct" and den["agg"] == "count_distinct" and num["column"] == den["column"]:
            num_set, den_set = set(), set()
            for sig, group in engine.groups.items():
                if engine.included(sig, 0, "numerator"):
                    num_set |= group[("numerator", "a")]
                if engine.included(sig, 0, "denominator"):
                    den_set |= group[("denominator", "a")]
            outside = num_set - den_set
            if outside:
                checks.append({"status": "fail", "definition": name,
                               "title": f"「{name}」的分子里有 {len(outside)} 个 {num['column']} 不在分母里",
                               "detail": "分子不是分母的子集，比率可能超过 100%，也没法解释成“分母中有多少比例”。示例："
                                         + "、".join(sorted(outside)[:5])})
        value = result["value"].get("value")
        if value is not None and value > 1 and num["agg"] != "sum":
            checks.append({"status": "fail", "definition": name,
                           "title": f"「{name}」的比率是 {viz.fmt_pct(value, 1)}，超过 100%", "detail": "先确认分子分母的范围。"})
    return checks


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def _exact(value: float) -> str:
    """对账要看到个位，不缩写成“万”。"""
    text = f"{abs(value):,.2f}".rstrip("0").rstrip(".")
    return text


def _fmt(value, ratio: bool) -> str:
    if value is None:
        return "—"
    return viz.fmt_pct(value, 2) if ratio else ("−" if value < 0 else "") + _exact(value)


def _fmt_diff(value, ratio: bool) -> str:
    if value is None:
        return "—"
    if ratio:
        return viz.fmt_pp(value)
    if round(value, 6) == 0:
        return "0"
    return ("+" if value > 0 else "−") + _exact(value)


def _fmt_share(value) -> str:
    if value is None:
        return "—"
    return ("−" if value < 0 else "") + viz.fmt_pct(abs(value), 0)


def _fmt_gap(value, ratio: bool) -> str:
    """不带符号的差距，用在“高 / 低 多少”这种句子里。"""
    return _fmt_diff(value, ratio).lstrip("+−")


def build_html(spec: dict, payload: dict, data: Data) -> str:
    ratio = spec["defs"][spec["base"]]["ratio"]
    unit = spec["unit"]
    blocks = []
    tiles = []
    for d in payload["definitions"]:
        note = "基准口径" if d["name"] == spec["base"] else ""
        if ratio:
            note = (note + " · " if note else "") + f"{viz.fmt_num(d['numerator'])} / {viz.fmt_num(d['denominator'])}"
        tiles.append({"label": d["name"], "value": _fmt(d["value"], ratio) + ("" if ratio else f" {unit}" if unit else ""), "note": note})
    first = payload["comparisons"][0] if payload["comparisons"] else None
    if first and first["components"]:
        top = max(first["components"], key=lambda c: abs(c["shapley"] or 0))
        share = f"，占 {_fmt_share(top['share'])}" if top.get("share") is not None else ""
        blocks.append(viz.callout(
            "warning", f"「{first['target']}」比「{first['base']}」{'高' if (first['diff'] or 0) > 0 else '低'} {_fmt_gap(first['diff'] or 0, ratio)}{'' if ratio else unit}，最大来源是「{top['name']}」{share}",
            f"共 {len(first['components'])} 条规则不同，下面按贡献排序。贡献用 Shapley 值分摊，各条相加等于总差异。"))
    elif first:
        blocks.append(viz.callout("good", "两套口径规则相同", "规则完全一致，算出的数也一致。"))
    blocks.append(viz.section("各口径结果", viz.stat_tiles(tiles)))

    for comp in payload["comparisons"]:
        if not comp["components"]:
            continue
        ordered = sorted(comp["components"], key=lambda c: -abs(c["shapley"] or 0))
        chart = viz.diverging_bar_chart([c["name"] for c in ordered], [c["shapley"] for c in ordered],
                                        title=f"从「{comp['base']}」到「{comp['target']}」的差异来源",
                                        caption="正值表示这条规则让目标口径更大，负值表示更小",
                                        fmt=lambda v: _fmt_diff(v, ratio))
        rows = [[c["name"], _fmt_diff(c["solo"], ratio), _fmt_diff(c["shapley"], ratio), _fmt_share(c.get("share"))]
                for c in ordered]
        rule_rows = [[c["name"], c["base_rule"], c["target_rule"]] for c in ordered]
        sample_blocks = []
        for c in ordered:
            s = c["samples"]
            if not (s["dropped"] or s["added"]):
                continue
            headers = ["方向", *data.id_columns, *[col for col in c["columns"] if col not in data.id_columns]]
            body = [["移出", *[r.get(h, "") for h in headers[1:]]] for r in s["dropped"]] + \
                   [["移入", *[r.get(h, "") for h in headers[1:]]] for r in s["added"]]
            sample_blocks.append(viz.section(
                f"样本：{c['name']}", viz.table(headers, body),
                lead=f"只切换这一条规则时，移出 {s['dropped_count']} 行，移入 {s['added_count']} 行。下面最多各列 {SAMPLE_ROWS} 行，用来核对。"))
        lead = f"总差异 {_fmt_diff(comp['diff'], ratio)}（{viz.fmt_signed_pct(comp['diff_pct'])}）。" if comp.get("diff_pct") is not None \
            else f"总差异 {_fmt_diff(comp['diff'], ratio)}。"
        if comp.get("interaction") and abs(comp["interaction"]) > 1e-9:
            lead += f"单独切换各条规则的影响相加后，和总差异相差 {_fmt_diff(comp['interaction'], ratio)}，说明有的行同时被多条规则影响，以 Shapley 分摊为准。"
        blocks.append(viz.section(
            f"{comp['base']} → {comp['target']}", chart,
            viz.table(["规则", "单独切换", "分摊贡献", "占比"], rows, numeric=(1, 2, 3)),
            viz.table(["规则", comp["base"], comp["target"]], rule_rows),
            lead=lead))
        blocks.extend(sample_blocks)

    items = [{"status": c["status"], "title": c["title"], "detail": c.get("detail", "")} for c in payload["checks"]]
    if not items:
        items = [{"status": "pass", "title": "没有发现规则失效、空值误排除、重复未去重或分子越界", "detail": ""}]
    blocks.append(viz.section("数据检查", viz.checklist(items),
                              lead="这些问题只有拿数据跑一遍才看得出来，请先处理“不通过”的项再解读差异。"))
    metric = spec["metric"]
    title = f"{metric} 口径对账" if metric[-1:].isascii() and metric[-1:].isalnum() else f"{metric}口径对账"
    return viz.html_report(title, blocks,
                           subtitle=f"明细 {viz.fmt_num(payload['rows'])} 行 · 基准口径「{spec['base']}」")


def cmd_reconcile(args: argparse.Namespace) -> int:
    spec = load_spec(args.spec, args.base)
    if args.name:
        spec["metric"] = args.name
    data = Data(args.csv, spec)
    defs, base, parts = spec["defs"], spec["base"], spec["parts"]
    ratio = defs[base]["ratio"]

    results = {}
    for name, d in defs.items():
        engine = Engine(data, d, d, parts, [])
        results[name] = {"engine": engine, "value": engine.value(0)}

    comparisons = []
    for name, d in defs.items():
        if name == base:
            continue
        comps = components_between(defs[base], d, parts)
        if len(comps) > MAX_COMPONENTS:
            raise SystemExit(f"「{base}」和「{name}」有 {len(comps)} 条规则不同，超过 {MAX_COMPONENTS} 条。请先合并同类规则，或者分几轮对账。")
        engine = Engine(data, defs[base], d, parts, comps)
        base_value, target_value = engine.value(0)["value"], engine.value((1 << len(comps)) - 1)["value"]
        diff = None if base_value is None or target_value is None else target_value - base_value
        shap, solo = shapley(engine) if comps else ([], [])
        items = []
        for j, comp in enumerate(comps):
            flipped = engine.rows_flipped(j)
            columns = comp_columns(comp)
            show = list(dict.fromkeys([*data.id_columns, *columns]))
            sample = {"dropped": [{c: data.rows[i][c] for c in show} for i in flipped["dropped"]],
                      "added": [{c: data.rows[i][c] for c in show} for i in flipped["added"]],
                      "dropped_count": flipped["dropped_count"], "added_count": flipped["added_count"]}
            if comp["kind"] == "agg":
                sample = {"dropped": [], "added": [], "dropped_count": 0, "added_count": 0}
            items.append({"name": comp["name"], "kind": comp["kind"], "scope": comp["scope"],
                          "base_rule": comp["a_text"], "target_rule": comp["b_text"],
                          "solo": solo[j], "shapley": shap[j],
                          "share": (shap[j] / diff) if diff and shap[j] is not None else None,
                          "columns": columns, "samples": sample})
        known = [s for s in solo if s is not None]
        comparisons.append({
            "base": base, "target": name, "base_value": base_value, "target_value": target_value, "diff": diff,
            "diff_pct": (diff / abs(base_value)) if diff is not None and base_value and not ratio else None,
            "interaction": (diff - sum(known)) if diff is not None and len(known) == len(solo) else None,
            "components": sorted(items, key=lambda c: -abs(c["shapley"] or 0)),
        })

    payload = {
        "metric": spec["metric"], "unit": spec["unit"], "rows": len(data.rows), "base": base, "ratio": ratio,
        "id_columns": data.id_columns,
        "definitions": [{"name": name, "is_base": name == base, **{k: v for k, v in r["value"].items()},
                         "rules": {"filters": [describe_filter(f) for f in defs[name]["filters"].values()],
                                   "time": describe_time(defs[name]["time"]), "dedup": describe_dedup(defs[name]["dedup"]),
                                   **{part: {"agg": describe_agg(agg), "filters": [describe_filter(f) for f in agg["filters"].values()]}
                                      for part, agg in defs[name]["parts"].items()}}}
                        for name, r in results.items()],
        "comparisons": comparisons,
    }
    payload["checks"] = run_checks(data, spec, results)
    if args.html:
        viz.save(args.html, build_html(spec, payload, data))
        payload["html_report"] = os.path.abspath(args.html)
    text = json.dumps(_round(payload), ensure_ascii=False, indent=2, default=str)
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
    parser = argparse.ArgumentParser(description="指标口径对账（拾穗数据技能库）")
    sub = parser.add_subparsers(dest="command", required=True)

    r = sub.add_parser("reconcile", help="在同一份明细上按多套口径计算，把差异拆到每条规则")
    r.add_argument("--spec", required=True, help="口径定义 JSON（见 references/spec-format.md）")
    r.add_argument("--csv", required=True, help="明细 CSV，每行一条记录，UTF-8 或 GBK")
    r.add_argument("--base", help="基准口径名称，默认取 definitions 里的第一个")
    r.add_argument("--name", help="报告标题里的指标名，默认取 spec 的 metric")
    r.add_argument("--html", help="输出 HTML 报告路径")
    r.add_argument("--json", help="同时把 JSON 写入文件")
    r.set_defaults(func=cmd_reconcile)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(sio.run_cli(main))
