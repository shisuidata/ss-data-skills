#!/usr/bin/env python3
"""数据文档草稿生成：从 DDL、SQL 和 eda.py 体检结果生成字段字典骨架，输出 Markdown、YAML 或 dbt schema.yml（仅依赖 Python 标准库）。

  python3 doc_gen.py draft --ddl table.sql --sql job.sql --eda eda.json --eda-table orders --format md --out doc.md
  python3 doc_gen.py draft --ddl table.sql --sql job.sql --sample sample.csv --out doc.md

脚本只整理能从材料里确定的信息，业务含义和使用边界写成【待补充】，由人或 Agent 结合上下文填写，绝不猜测。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sskit_io as sio  # noqa: E402

TODO = "【待补充】"


def _read(path: str) -> str:
    with open(path, encoding=sio.detect_encoding(path)) as handle:
        return handle.read()


def _split_columns(body: str) -> list[str]:
    parts, depth, start, quote = [], 0, 0, None
    for i, ch in enumerate(body):
        if quote:
            if ch == quote and body[i - 1] != "\\":
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif ch in "(<":
            depth += 1
        elif ch in ")>":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(body[start:i])
            start = i + 1
    parts.append(body[start:])
    return [p.strip() for p in parts if p.strip()]


def _matching(text: str, start: int) -> int:
    depth = 0
    quote = None
    for i in range(start, len(text)):
        ch = text[i]
        if quote:
            if ch == quote and text[i - 1] != "\\":
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
    raise SystemExit("DDL 括号不匹配")


COL_RE = re.compile(r"^[`\"]?([\w一-鿿]+)[`\"]?\s+([A-Za-z_]+(?:\s*[(<][^)>]*[)>])?)(.*)$", re.S)
COMMENT_RE = re.compile(r"\bcomment\s+'((?:[^'\\]|\\.|'')*)'", re.I)
CONSTRAINT = ("primary", "key", "unique", "index", "constraint", "foreign", "check", "watermark", "period", "distribute", "partition")


def parse_ddl(text: str) -> dict:
    clean = re.sub(r"--[^\n]*|/\*.*?\*/", " ", text, flags=re.S)
    head = re.search(r"\bcreate\s+(?:external\s+|temporary\s+|temp\s+)?table\s+(?:if\s+not\s+exists\s+)?([\w.`\"]+)", clean, re.I)
    if not head:
        raise SystemExit("没有找到 CREATE TABLE 语句")
    table = head.group(1).replace("`", "").replace('"', "")
    open_paren = clean.find("(", head.end())
    close_paren = _matching(clean, open_paren)
    columns, primary = [], []
    for part in _split_columns(clean[open_paren + 1:close_paren]):
        first = part.split()[0].strip('`"').lower()
        if first in CONSTRAINT:
            match = re.search(r"primary\s+key\s*\(([^)]*)\)", part, re.I)
            if match:
                primary = [c.strip(' `"') for c in match.group(1).split(",")]
            continue
        match = COL_RE.match(part)
        if not match:
            continue
        comment = COMMENT_RE.search(match.group(3))
        columns.append({"name": match.group(1), "type": match.group(2).strip(), "comment": comment.group(1) if comment else "",
                        "nullable": not re.search(r"\bnot\s+null\b", match.group(3), re.I)})
        if re.search(r"\bprimary\s+key\b", match.group(3), re.I):
            primary.append(match.group(1))
    tail = clean[close_paren + 1:]
    partition_cols = []
    match = re.search(r"partitioned\s+by\s*\(", tail, re.I) or re.search(r"\bpartition\s+by\s*\(", tail, re.I)
    if match:
        start = match.end() - 1
        inner = tail[start + 1:_matching(tail, start)]
        for part in _split_columns(inner):
            col = COL_RE.match(part)
            name = col.group(1) if col else re.sub(r".*\(([\w]+)\).*", r"\1", part).strip(' `"')
            partition_cols.append(name)
            if col:
                comment = COMMENT_RE.search(col.group(3))
                columns.append({"name": name, "type": col.group(2).strip(), "comment": comment.group(1) if comment else "", "nullable": False, "partition": True})
    for col in columns:
        if col["name"] in partition_cols:
            col["partition"] = True
    table_comment = COMMENT_RE.search(tail)
    order = re.search(r"\border\s+by\s*\(?([^)\n]+)\)?", tail, re.I)
    if not primary and order and re.search(r"engine\s*=", tail, re.I):
        primary = [c.strip(' `"') for c in order.group(1).split(",")]
    return {"table": table, "comment": table_comment.group(1) if table_comment else "", "columns": columns, "primary_key": primary, "partition": partition_cols}


def upstream_tables(sql: str) -> list[str]:
    clean = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S)
    ctes = {m.group(1).lower() for m in re.finditer(r"\b([A-Za-z_]\w*)\s+as\s*\(\s*(?:select|with)\b", clean, re.I)}
    found = [m.group(1).strip('`"') for m in re.finditer(r"\b(?:from|join)\s+([A-Za-z_][\w.`\"]*)", clean, re.I)]
    return sorted({t for t in found if t.lower() not in ctes and t.lower() not in ("select", "lateral", "unnest")})


def _select_name(expr: str) -> str | None:
    alias = re.search(r"\bas\s+[`\"]?([\w一-鿿]+)[`\"]?\s*$", expr, re.I)
    if alias:
        return alias.group(1)
    bare = re.fullmatch(r"[`\"]?[\w一-鿿.`\"]+", expr.strip())
    return expr.strip().replace("`", "").replace('"', "").split(".")[-1] if bare else None


def insert_mapping(sql: str, doc: dict) -> dict | None:
    """INSERT … SELECT 按位置写入：把 select 列表和建表列逐个对上，找出错位、改名和写死为 NULL 的列。"""
    clean = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S)
    head = re.search(r"\binsert\s+(?:overwrite|into)\s+(?:table\s+)?([\w.`\"]+)", clean, re.I)
    if not head:
        return None
    rest = clean[head.end():]
    static, dynamic = set(), []
    part = re.match(r"\s*partition\s*\(", rest, re.I)
    if part:
        close = _matching(rest, part.end() - 1)
        for item in _split_columns(rest[part.end():close]):
            name = item.split("=")[0].strip(' `"')
            (static.add(name) if "=" in item else dynamic.append(name))
        rest = rest[close + 1:]
    if re.match(r"\s*\(", rest):
        return {"explicit_columns": True, "columns": [], "checks": []}
    sel = re.search(r"\bselect\b", rest, re.I)
    if not sel:
        return None
    depth, end, i = 0, len(rest), sel.end()
    while i < len(rest):
        ch = rest[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and re.match(r"\bfrom\b", rest[i:i + 5], re.I) and not rest[i - 1].isalnum() and rest[i - 1] != "_":
            end = i
            break
        i += 1
    items = _split_columns(re.sub(r"^\s*distinct\b", "", rest[sel.end():end], flags=re.I))
    if any(x.strip() == "*" or x.strip().endswith(".*") for x in items):
        return {"select_star": True, "columns": [], "checks": [{"status": "warn", "title": "INSERT … SELECT * 按位置写入",
                "detail": "上游加字段或调整顺序都会让列错位，建议列出字段"}]}
    targets = [c["name"] for c in doc["columns"] if not c.get("partition")] + dynamic
    names_lower = {t.lower() for t in targets}
    columns, checks = [], []
    if len(items) != len(targets):
        checks.append({"status": "fail", "title": f"SELECT 有 {len(items)} 列，建表（不含静态分区）有 {len(targets)} 列",
                       "detail": "数量对不上，任务会报错，或者按位置写错列"})
    for target, expr in zip(targets, items):
        name = _select_name(expr)
        item = {"column": target, "expression": " ".join(expr.split()), "select_name": name}
        if re.fullmatch(r"(?:cast\s*\(\s*)?null\b.*", expr.strip(), re.I) or re.match(r"null\s+as\b", expr.strip(), re.I):
            item["always_null"] = True
            checks.append({"status": "warn", "title": f"{target} 在 SQL 里写死为 NULL", "detail": f"表达式：{item['expression']}。文档要写明目前没有数据"})
        if name and name.lower() != target.lower():
            if name.lower() in names_lower:
                item["misplaced"] = True
                checks.append({"status": "fail", "title": f"{target} 列写入的是 SELECT 里的 {name}",
                               "detail": "INSERT … SELECT 按位置写入，select 顺序和建表顺序不一致，两列的数据存反或错位了；先修数据，不要照着现有数据写文档"})
            else:
                item["renamed"] = True
                checks.append({"status": "info", "title": f"{target} 取自 {name}，名字不一致",
                               "detail": "按位置写入不受影响，但文档要写明来源字段，避免找不到口径"})
        if _zero_filled(expr):
            item["zero_filled"] = True
        columns.append(item)
    zeros = [c["column"] for c in columns if c.get("zero_filled")]
    if zeros:
        checks.append({"status": "info", "title": f"{'、'.join(zeros)} 用 coalesce 补 0",
                       "detail": "关联不上时写 0，0 既可能是当天确实没有，也可能是上游没产出或没关联上；文档要写明这一点"})
    return {"columns": columns, "checks": checks, "zero_filled": zeros}


def _zero_filled(expr: str) -> bool:
    """整个表达式就是 coalesce/nvl/ifnull(…, 0)，最后一个参数是 0。"""
    text = expr.strip()
    head = re.match(r"(?:coalesce|nvl|ifnull)\s*\(", text, re.I)
    if not head:
        return False
    close = _matching(text, head.end() - 1)
    tail = text[close + 1:].strip()
    if tail and not re.fullmatch(r"(?:as\s+)?[\w`\"]+", tail, re.I):
        return False
    args = _split_columns(text[head.end():close])
    return len(args) >= 2 and re.fullmatch(r"0(?:\.0+)?", args[-1].strip()) is not None


def merge_sample(doc: dict, path: str, zero_filled: list[str] | None = None) -> list[dict]:
    """直接读样本 CSV 做简单画像：空值率、取值范围、少量枚举；全空的列单独提示。
    zero_filled 是 SQL 里补 0 的列，统计这些列同时为 0 的行。"""
    rows = sio.read_csv(path)
    checks = []
    if not rows:
        return [{"status": "warn", "title": "样本为空", "detail": path}]
    by_name = {c["name"].lower(): c for c in doc["columns"]}
    extra = [k for k in rows[0] if k.lower() not in by_name]
    if extra and doc["columns"]:
        checks.append({"status": "warn", "title": f"样本里有建表没有的列：{'、'.join(extra)}", "detail": "确认样本和建表语句是不是同一个版本"})
    for name in rows[0]:
        col = by_name.get(name.lower())
        if col is None:
            continue
        values = [r[name] for r in rows]
        present = [v for v in values if not sio.is_null(v)]
        notes = []
        blank = 1 - len(present) / len(values)
        if not present:
            notes.append("样本全部为空")
            checks.append({"status": "warn", "title": f"{name} 在样本里全部为空", "detail": f"共 {len(values)} 行"})
        else:
            if blank:
                notes.append(f"空值 {blank:.1%}")
            numbers = [sio.parse_number(v, name) if re.fullmatch(r"-?[\d,]+(?:\.\d+)?", v.strip()) else None for v in present]
            if all(x is not None for x in numbers):
                notes.append(f"范围 {viz_num(min(numbers))} 到 {viz_num(max(numbers))}")
            else:
                distinct = sorted(set(present))
                notes.append("取值：" + "、".join(distinct) if len(distinct) <= 8 else f"{len(distinct)} 个不同取值")
        col["profile"] = "；".join(filter(None, [col.get("profile"), *notes]))
    doc["rows_profiled"] = len(rows)
    header = {k.lower(): k for k in rows[0]}
    zero_cols = [header[c.lower()] for c in zero_filled or [] if c.lower() in header]
    if len(zero_cols) >= 2:
        hits = [r for r in rows if all(_is_zero(r[c]) for c in zero_cols)]
        if hits:
            detail = ("这些列在 SQL 里补了 0，样本分不清当天没生意还是上游缺数；"
                      "要么在文档里写明，要么让 SQL 区分（比如保留 NULL 或加标记列）")
            parts = {c["name"].lower() for c in doc["columns"] if c.get("partition")}
            key = next((header[c["name"].lower()] for c in doc["columns"]
                        if not c.get("partition") and c["name"].lower() in header and header[c["name"].lower()] not in zero_cols), None)
            if key and parts:
                ids = {r[key] for r in hits}
                active = {r[key] for r in rows if r[key] in ids and not all(_is_zero(r[c]) for c in zero_cols)}
                if active:
                    detail = (f"涉及 {len(ids)} 个 {key}，其中 {len(active)} 个在样本的其他分区有非零数据，"
                              "某天所有指标同时归零更像上游缺数或没关联上，建议回查当天上游；") + detail
            checks.append({"status": "warn", "title": f"样本有 {len(hits)} 行（{len(hits) / len(rows):.1%}）{'、'.join(zero_cols)} 全为 0",
                           "detail": detail})
    return checks


def _is_zero(value: str) -> bool:
    try:
        return not sio.is_null(value) and float(value.replace(",", "")) == 0
    except ValueError:
        return False


def viz_num(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.4f}".rstrip("0").rstrip(".")


def merge_eda(doc: dict, path: str, table_name: str | None) -> None:
    with open(path, encoding="utf-8") as handle:
        eda = json.load(handle)
    tables = eda.get("tables") or []
    table = next((t for t in tables if t["name"] == table_name), None) if table_name else (tables[0] if len(tables) == 1 else None)
    if table is None:
        raise SystemExit(f"请用 --eda-table 指定表，可选：{[t['name'] for t in tables]}")
    by_name = {c["name"]: c for c in table["columns"]}
    if not doc["columns"]:
        doc["table"] = doc["table"] or table["name"]
        doc["columns"] = [{"name": c["name"], "type": c.get("type", ""), "comment": "", "nullable": c.get("missing_rate", 0) > 0} for c in table["columns"]]
    for col in doc["columns"]:
        profile = by_name.get(col["name"])
        if not profile:
            continue
        notes = []
        if profile.get("missing_rate"):
            notes.append(f"缺失率 {profile['missing_rate']:.1%}")
        if profile.get("type") == "category" and profile.get("distinct", 99) <= 8:
            notes.append("取值：" + "、".join(str(v) for v, _ in profile.get("top_values", [])))
        if (profile.get("stats") or {}).get("max") is not None:
            notes.append(f"范围 {profile['stats']['min']} 到 {profile['stats']['max']}")
        if profile.get("range"):
            notes.append(f"时间范围 {profile['range'][0][:10]} 到 {profile['range'][1][:10]}")
        col["profile"] = "；".join(notes)
    doc["rows_profiled"] = (table.get("meta") or {}).get("rows_total")
    key = table.get("key_check") or {}
    if key.get("columns") and not doc["primary_key"]:
        doc["primary_key"] = key["columns"]
        doc["primary_key_note"] = "由体检确认" if not key.get("duplicate_keys") else f"体检发现 {key['duplicate_keys']} 个重复键，粒度待确认"
    doc["quality_notes"] = [f"[{i['severity']}] {i.get('column') or '整表'}：{i['title']}" for i in eda.get("issues", []) if i.get("table") == table["name"]]


def to_md(doc: dict) -> str:
    def show(value) -> str:
        return (", ".join(value) if isinstance(value, list) else value) or TODO
    lines = [f"# 数据文档：{doc['table'] or TODO}", ""]
    blocking = [c for c in doc.get("checks", []) if c["status"] in ("fail", "warn")]
    if blocking:
        lines += ["> 生成草稿时发现以下问题，确认前文档里相关字段的说明都不可信：", ">"]
        lines += [f"> - {c['title']}：{c['detail']}" for c in blocking]
        lines.append("")
    lines += ["## 1. 基本信息", "", "| 项目 | 内容 |", "| --- | --- |",
             f"| 表名 | {doc['table'] or TODO} |", f"| 表说明 | {doc['comment'] or TODO} |",
             f"| 主键 / 粒度 | {show(doc['primary_key'])}{'（' + doc['primary_key_note'] + '）' if doc.get('primary_key_note') else ''} |",
             f"| 分区字段 | {show(doc['partition'])} |", f"| 更新频率 | {TODO} |", f"| 负责人 | {TODO} |", "",
             "## 2. 业务用途", "", TODO, "", "## 3. 数据粒度与更新策略", "", f"一行代表：{TODO}", "", "## 4. 字段字典", "",
             "| 字段 | 类型 | 含义 | 可空 | SQL 来源 | 数据画像 |", "| --- | --- | --- | --- | --- | --- |"]
    sources = {m["column"]: m for m in (doc.get("mapping") or {}).get("columns", [])}
    for c in doc["columns"]:
        tag = "（分区）" if c.get("partition") else ""
        src = sources.get(c["name"])
        origin = "—" if not src else f"`{src['expression'].replace('|', '/')}`" + ("（错位）" if src.get("misplaced") else "")
        lines.append(f"| {c['name']}{tag} | {c['type']} | {c['comment'] or TODO} | {'是' if c['nullable'] else '否'} | {origin} | {c.get('profile', '') or '—'} |")
    lines += ["", "## 5. 生产逻辑", "", TODO, "", "## 6. 上下游关系", "", "上游：" + (show(doc["upstream"]) if doc["upstream"] else TODO), "", f"下游：{TODO}", "",
              "## 7. 使用示例", "", TODO, "", "## 8. 质量规则与 SLA", ""]
    lines += [f"- {n}" for n in doc.get("quality_notes", [])] or [TODO]
    missing = sum(1 for c in doc["columns"] if not c["comment"])
    lines += ["", "## 9. 常见误用与风险", "", TODO, "", "## 10. 待补充信息", "", f"- {missing} 个字段缺少业务含义", "- 更新频率、负责人、下游、使用边界", ""]
    return "\n".join(lines)


def _yaml_text(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def to_yaml(doc: dict) -> str:
    lines = [f"table: {_yaml_text(doc['table'])}", f"description: {_yaml_text(doc['comment'] or TODO)}", f"grain: {json.dumps(doc['primary_key'], ensure_ascii=False)}",
             f"partition: {json.dumps(doc['partition'], ensure_ascii=False)}", f"upstream: {json.dumps(doc['upstream'], ensure_ascii=False)}", "columns:"]
    for c in doc["columns"]:
        lines += [f"  - name: {_yaml_text(c['name'])}", f"    type: {_yaml_text(c['type'])}", f"    description: {_yaml_text(c['comment'] or TODO)}", f"    nullable: {'true' if c['nullable'] else 'false'}"]
        if c.get("profile"):
            lines.append(f"    profile: {_yaml_text(c['profile'])}")
    return "\n".join(lines) + "\n"


def to_dbt(doc: dict) -> str:
    name = (doc["table"] or "model").split(".")[-1]
    lines = ["version: 2", "", "models:", f"  - name: {name}", f"    description: {_yaml_text(doc['comment'] or TODO)}", "    columns:"]
    for c in doc["columns"]:
        lines += [f"      - name: {c['name']}", f"        description: {_yaml_text(c['comment'] or TODO)}"]
        if not c["nullable"]:
            lines += ["        data_tests:", "          - not_null"]
    return "\n".join(lines) + "\n"


def cmd_draft(args: argparse.Namespace) -> int:
    if not (args.ddl or args.eda):
        raise SystemExit("至少需要 --ddl 或 --eda")
    doc = parse_ddl(_read(args.ddl)) if args.ddl else {"table": "", "comment": "", "columns": [], "primary_key": [], "partition": []}
    doc["upstream"] = upstream_tables(_read(args.sql)) if args.sql else []
    doc["checks"] = []
    if args.sql and doc["columns"]:
        doc["mapping"] = insert_mapping(_read(args.sql), doc)
        if doc["mapping"]:
            doc["checks"] += doc["mapping"]["checks"]
    if args.eda:
        merge_eda(doc, args.eda, args.eda_table)
    if args.sample:
        doc["checks"] += merge_sample(doc, args.sample, (doc.get("mapping") or {}).get("zero_filled"))
    if not doc["columns"]:
        raise SystemExit("没有解析到任何字段，请检查 DDL 格式")
    content = {"md": to_md, "yaml": to_yaml, "dbt": to_dbt}[args.format](doc)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(content)
    missing = [c["name"] for c in doc["columns"] if not c["comment"]]
    print(json.dumps({"table": doc["table"], "columns": len(doc["columns"]), "primary_key": doc["primary_key"], "partition": doc["partition"], "upstream": doc["upstream"],
                      "columns_missing_description": missing, "checks": doc["checks"],
                      "column_sources": (doc.get("mapping") or {}).get("columns", []), "format": args.format, "output": os.path.abspath(args.out) if args.out else None, "content": None if args.out else content,
                      "note": "【待补充】处需要结合业务上下文填写，脚本不会猜测业务含义"}, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="数据文档草稿生成（拾穗数据技能库）")
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("draft", help="生成文档草稿")
    d.add_argument("--ddl", help="CREATE TABLE 语句文件")
    d.add_argument("--sql", help="生产这张表的 SQL 文件，用于提取上游")
    d.add_argument("--eda", help="eda.py 的 JSON 输出")
    d.add_argument("--eda-table", help="--eda 中要使用的表名")
    d.add_argument("--sample", help="样本数据 CSV，直接做空值率、取值范围画像")
    d.add_argument("--format", choices=["md", "yaml", "dbt"], default="md", help="输出格式")
    d.add_argument("--out", help="输出文件路径")
    d.set_defaults(func=cmd_draft)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(sio.run_cli(main))
