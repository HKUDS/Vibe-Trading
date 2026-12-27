"""Local fee receipt with links to the two input records and the mapping contract."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from pathlib import Path

NAMES = dict(north="North · 模拟券商", harbor="Harbor · 模拟券商", orbit="Orbit · 模拟现货交易所")
REASONS = dict(
    equal="一致",
    fee_mismatch="费用差异",
    duplicate_id="编号重复",
    statement_only="仅见结单",
    missing_evidence="缺结单记录",
    unverified_row="记录待补证",
    currency_mismatch="费用币种不同",
    empty_file="文件为空",
    invalid_header="空白或重复表头",
    missing_field="缺字段或空值",
    wrong_width="列数不符",
    no_records="缺少数据行",
    missing_file="未提供独立结单",
    invalid_utf8="文件编码无效",
    invalid_csv="CSV 格式异常",
    invalid_id="成交编号无效",
    wrong_scope="平台、账户或期间不符",
    invalid_statement="结单编号、币种或笔数无效",
    not_final="结单尚未确认",
    mixed_statements="结单编号不唯一",
    incomplete_scope="结单声明笔数与记录数不一致",
    invalid_time="时间格式不符",
    invalid_side="未知方向",
    invalid_gross="数量、单价或毛额不符",
    invalid_currency="不支持的币种",
    invalid_symbol="标的格式不符",
    invalid_decimal="数值格式无效",
    same_source="成交与费用文件相同",
)
FEE_RULES = dict(
    total="总费用原值，费用币种同报价币种",
    sum="佣金与场地费相加，费用币种同报价币种",
    balance_change="费用余额变动取反，保留原费用币种",
)


def _ref(venue, side, line):
    name = "成交" if side == "trades" else "结单"
    if line is None:
        return name
    return f'<a href="#{venue}-{side}-{line}">{name} L{line}</a>'


def _amount(row):
    data = row.get("normalized")
    return f"{data['fee']} {data['fee_asset']}" if data else "待核"


def pair_id(venue, pair):
    return f"{venue}-pair-{pair['execution_id']}"


def _panel(result, key):
    scope = result["scope"]
    venue = scope["venue"]
    rows = []
    problems = []
    lookup = {}
    for side in ("trades", "ledger"):
        lookup[side] = {r["line"]: r for r in result[side]["rows"]}
        for issue in result[side]["issues"]:
            ref = _ref(venue, side, issue["line"])
            problems.append(f'<p class="issue">{ref}　{REASONS[issue["code"]]} {escape(issue.get("field", ""))}</p>')
        if result[side]["unmapped_columns"]:
            extra = "、".join(escape(c) for c in result[side]["unmapped_columns"])
            problems.append(f'<p class="issue">{_ref(venue, side, 1)}　未参与核对的列　{extra}</p>')
    standard = {r["source_line"]: r["normalized_record"] for r in result["lineage"]}
    for pair in result["pairs"]:
        refs = []
        amounts = []
        for side, field in (("trades", "fill_lines"), ("ledger", "fee_lines")):
            lines = pair[field]
            refs.extend(_ref(venue, side, n) for n in lines)
            amounts.append(_amount(lookup[side][lines[0]]) if len(lines) == 1 else "待核")
        refs.append(f'<a href="#{venue}-map">映射规则</a>')
        if len(pair["fill_lines"]) == 1 and pair["fill_lines"][0] in standard:
            n = standard[pair["fill_lines"][0]]
            refs.append(f'<a href="#{venue}-standard-{n}">标准记录 {n}</a>')
        delta = "—" if pair["delta"] is None else pair["delta"] + " " + pair["fee_asset"]
        state = dict(matched="pass", unknown="unknown", mismatch="breach")[pair["state"]]
        rows.append(f"""<div class="pair {state}" id="{pair_id(venue, pair)}"><b>{pair["execution_id"]}</b>
        <div><small>成交费用</small>{amounts[0]}</div><div><small>结单费用</small>{amounts[1]}</div>
        <div><small>差额</small>{delta}</div><div><strong>{REASONS[pair["reason"]]}</strong></div>
        <div class="refs">{" ".join(refs)}</div></div>""")
    status = "已核对" if result["verified"] else "未通过"
    totals = "".join(
        f"<p>{asset}　成交 {s['export']}　结单 {s['statement']}　差额 {s['delta']}</p>"
        for asset, s in result["compared_totals"].items()
    )
    if result["equity_preflight"]:
        target = f"{key}/{venue}.normalized.csv" if key != "result" else "normalized.csv"
        output = (
            f'<a href="{target}">美股标准 CSV</a>'
            if result["equity_preflight"]["status"] == "ready"
            else "美股预检未通过，请查看 JSON"
        )
    else:
        output = "现货交易对单独核对" if venue == "orbit" else "暂停输出标准成交"
    return f"""<section class="panel" id="{venue}"><div class="heading"><h2>{NAMES[venue]} · {status}</h2>
    <a href="#{venue}-map">字段映射与原件 ↓</a></div>{"".join(problems)}{"".join(rows)}
    <div class="totals"><small>仅汇总可比较的记录　·　{output}</small>{totals or "无可比较记录"}</div></section>"""


def _evidence(result, key):
    scope = result["scope"]
    venue = scope["venue"]
    profile = result["rules"]["profile"]
    mapping = "".join(f"<span>{v} → {k}</span>" for k, v in profile["columns"].items())
    sides = "　".join(f"{k} → {v}" for k, v in profile["sides"].items())
    cards = []
    standard = {r["source_line"]: r["normalized_record"] for r in result["lineage"]}
    pairs = {p["execution_id"]: p for p in result["pairs"]}
    for side, label in (("trades", "成交导出"), ("ledger", "费用结单")):
        doc = result[side]
        records = []
        for row in doc["rows"]:
            span = str(row["line"]) if row["line"] == row["end"] else f"{row['line']}–{row['end']}"
            detail = ""
            if "normalized" in row:
                detail = "　".join(f"{k}={escape(v)}" for k, v in row["normalized"].items())
            identity = row.get("fields", {}).get("execution_id")
            back = ""
            if identity in pairs:
                back = f'<a href="#{pair_id(venue, pairs[identity])}">返回 {identity} 逐笔核对 ↑</a>'
            if side == "trades" and row["line"] in standard:
                n = standard[row["line"]]
                detail = f'<b id="{venue}-standard-{n}">美股标准记录 {n}</b>　{detail}'
            records.append(f"""<article id="{venue}-{side}-{row["line"]}"><b>{label} · L{span}</b>
            <pre>{escape(row["raw"])}</pre><small>{detail}</small>{back}</article>""")
        original = ""
        if key != "result" and doc["sha256"]:
            suffix = "csv" if side == "trades" else "fees.csv"
            original = f'<a href="{key}/{venue}.{suffix}">原始 CSV</a>'
        cards.append(
            f"<div><b>{label}</b>　{original}<small>SHA256　{doc['sha256'] or '未提供'}</small>{''.join(records)}</div>"
        )
    return f"""<section class="panel proof" id="{venue}-map"><div class="heading"><h2>{NAMES[venue]}</h2>
    <a href="#{venue}">返回逐笔核对 ↑</a></div>
    <p>{profile["version"]}　·　UTC+{profile["offset"]} 转 UTC　·　{sides}　·　{FEE_RULES[profile["fee_rule"]]}</p>
    <div class="mapping">{mapping}</div><p>独立结单 paper.fees.v1　·　execution_id 关联成交，total_fee 按 fee_asset 核对</p>
    <small>映射规则 SHA256　{result["rules_sha256"]}</small><div class="grid">{"".join(cards)}</div></section>"""


def render(reports, key="result", cases=None, *, integrated=False):
    css = (
        Path(__file__).with_name("portfolio_receipt.css").read_text(encoding="utf-8")
        + """
    .panel{padding:18px;margin:16px 0;scroll-margin:8px;overflow-wrap:anywhere}
    .heading,.mapping{display:flex;align-items:center;flex-wrap:wrap;gap:8px;justify-content:space-between}
    .heading h2{margin:0}
    .heading{margin-bottom:12px}
    .mapping{justify-content:flex-start}
    .mapping span{font-size:13px;background:#eaf2f8;border-radius:5px;padding:4px 8px}
    .pair{display:grid;grid-template-columns:.6fr 1fr 1fr 1fr 1fr 1.4fr;align-items:center;gap:8px;
      padding:12px 0;border-top:1px solid #dce5eb}
    .issue{color:#824d10}
    .totals{background:#f0f6f6;padding:10px 14px;border-radius:8px}
    .totals p{margin:3px 0;color:#18514b;font-weight:600}
    .grid{margin-top:16px}
    .grid>div{min-width:0}
    article{margin-top:10px}
    pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px}
    .pair:target,b:target{background:#effcf7;outline:3px solid #15836e;scroll-margin:15px}
    .panel:target{outline:2px solid #15836e}
    @media(max-width:850px){.pair{grid-template-columns:1fr 1fr}.pair>b,.pair>.refs{grid-column:1/-1}
    .panel{padding:12px}.heading h2{font-size:17px}.summary b{font-size:18px}}
    """
    )
    style_hash = b64encode(sha256(css.encode()).digest()).decode()
    tabs = "".join(
        f'<a href="{k}.html" aria-current="{str(k == key).lower()}">{v}</a>' for k, v in (cases or {}).items()
    )
    if integrated:
        tabs = '<a href="../index.html">← 逐笔对照</a>' + tabs
    scope = reports[0]["scope"]
    good = sum(d["verified"] for d in reports)
    matched = sum(p["state"] == "matched" for d in reports for p in d["pairs"])
    mismatch = sum(d["mismatches"] for d in reports)
    unknown = sum(d["unknown"] for d in reports)
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'sha256-{style_hash}'; base-uri 'none'; form-action 'none'">
    <title>费用结单复核 · Rix Journal</title><style>{css}</style><main id="top">
    <header><div>RIX JOURNAL　/　模拟数据　·　{scope["account"]}</div><h1>费用结单复核</h1>
    {scope["month_utc"]} UTC　·　按平台、账户、期间和成交编号匹配　·　不换汇</header>
    <nav aria-label="演练场景">{tabs}</nav>
    <section class="summary"><div><small>通过平台</small><b>{good} / {len(reports)}</b></div>
    <div><small>逐笔一致</small><b>{matched}</b></div><div><small>费用不同</small><b>{mismatch}</b></div>
    <div><small>待核编号</small><b>{unknown}</b></div></section>
    <p>差额为成交费用减结单费用。负费用为返佣。差额相互抵消仍逐笔提示。缺少证据时不补零。
    <a href="{key}.json">核对完整 JSON</a></p>
    {"".join(_panel(r, key) for r in reports)}
    <h2>映射规则与原始记录</h2>{"".join(_evidence(r, key) for r in reports)}
    <footer>仅核对模拟费用，不证明来源真实、持仓闭合或资金一致。　<a href="#top">回到顶部 ↑</a></footer></main></html>""".encode()
