"""Offline before/after comparison for the paper portfolio trial."""

from base64 import b64encode
from fractions import Fraction
from hashlib import sha256
from html import escape
from pathlib import Path

from .portfolio_receipt import KINDS, LABELS, REASONS, STATES, _money, _rule_id, _subject, check_id
from .strategy_card import digest, encode
from .trade_performance import _fixed

STATUS = dict(proposed="模拟减仓", unchanged="维持现状", blocked="已阻断")
BLOCKS = dict(
    incomplete_evidence="证据不足",
    budget_policy_required="总预算超限，减仓无法降低预算上限",
    cash_out_of_range="超出现金范围",
    recheck_failed="复算未通过",
)


def _percent(v):
    if v is None:
        return "待核"
    return _fixed(Fraction(v)) + "%"


def _value(row):
    if row is None:
        return '<span class="empty">未模拟</span>'
    text = _percent(row["observed"]) if row["unit"] == "pct" else _money(row["exposure_cents"])
    return f'<div class="{row["state"]}">{text} <strong>{STATES[row["state"]]}</strong></div>'


def _row(key, old, new, original, legs):
    unit = old["unit"]
    limit = f"{old['limit']}%" if unit == "pct" else _money(old["limit"])
    subject = _subject(old)
    links = []
    for name, label, item in ((original, "原始", old), ("after", "模拟", new)):
        if item:
            links.append(
                f'<div class="refs">{label} <a href="{name}/{key}.html#{check_id(item)}">计算</a>'
                f'<a href="{name}/{key}.html#{_rule_id(item["rule"])}">规则</a>'
                + "".join(f'<a href="{name}/{key}.html#{ref}">{LABELS[ref]}</a>' for ref in item["refs"])
                + "</div>"
            )
    for number, leg in enumerate(legs, 1):
        if any(check_id(reason) == check_id(old) for reason in leg["reasons"]):
            links.append(f'<a href="#leg-{number}">减仓建议 {number}</a>')
    links.append('<a href="#review">复核状态</a>')
    return f"""<article class="compare" id="{check_id(old)}"><div><b>{subject}</b><small>{KINDS[old["kind"]]} ≤ {limit}</small></div>
    <div><small>调整前</small>{_value(old)}</div><div><small>模拟后</small>{_value(new)}</div>
    <details><summary>查看证据</summary>{"".join(links)}</details></article>"""


def _action(plan, key, original):
    if plan["state"] == "unchanged":
        return "九项均通过，无需调整。按原持仓复算，不提交审批。"
    if plan["state"] == "blocked":
        before = plan["before"]
        gaps = sorted({r for check in before["checks"] for r in check["gaps"]})

        def explain(ref):
            if ref == "zero_nav":
                return "净值为零"
            return f'<a href="{original}/{key}.html#{ref}">{LABELS[ref]}{REASONS[before["sources"][ref]["state"]]}</a>'

        cause = "、".join(map(explain, gaps)) or BLOCKS[plan["reason"]]
        return f"{cause}。保留已知超限，未生成调整或批准记录。请核对证据后重新计算。"
    lines = []
    for number, leg in enumerate(plan["legs"], 1):
        reasons = "、".join(f'<a href="#{check_id(r)}">{KINDS[r["kind"]]}</a>' for r in leg["reasons"])
        lines.append(
            f"""<b id="leg-{number}">{leg["strategy"].replace("@", " v")} · 模拟减持 {leg["symbol"]} {leg["shares"]} 股</b>
        <p>按每股 {_money(leg["price_cents"])} USD，现金增加 {_money(leg["proceeds_cents"])} USD。
        对应{reasons}超限。</p>"""
        )
    return "".join(lines)


def review_status(plan, decision):
    if decision:
        before = plan["before"]
        if (
            plan["state"] != "proposed"
            or decision["proposal_sha256"] != digest(encode(plan) + b"\n")
            or decision["input_sha256"] != before["input_sha256"]
            or decision["policy_sha256"] != before["policy_sha256"]
            or decision["reviewed_by"] == plan["proposed_by"]
            or decision["scope"] != "simulation_only"
            or decision["decision"] not in ("approve", "reject")
        ):
            raise ValueError("wrong review reference")
        return "已模拟批准" if decision["decision"] == "approve" else "已驳回"
    return {"proposed": "待独立复核", "unchanged": "无需批准", "blocked": "不可批准"}[plan["state"]]


def render(key, cases, plan, decision, *, integrated=False):
    head = digest(encode(plan) + b"\n")
    original = "../baseline/portfolio" if integrated else "before"
    home = '<a href="../index.html">再平衡总览</a>' if integrated else ""
    before, after = plan["before"], plan["after"]
    old = before["checks"]
    new = after["checks"] if after else [None] * len(old)
    rows = "".join(_row(key, a, b, original, plan["legs"]) for a, b in zip(old, new, strict=True))
    review = review_status(plan, decision)
    note = "尚无批准记录。"
    if decision:
        note = f"""{escape(decision["reviewed_by"])} · {escape(decision["reviewed_at"])}
        <p>{escape(decision["note"])}</p><a href="{key}.decision.json">独立复核记录</a>"""
    tabs = "".join(f'<a href="{k}.html" aria-current="{str(key == k).lower()}">{v}</a>' for k, v in cases.items())
    css = (
        Path(__file__).with_name("portfolio_receipt.css").read_text(encoding="utf-8")
        + """
    .compare{display:grid;grid-template-columns:1.4fr 1fr 1fr 1fr;align-items:center;gap:8px;padding:13px 18px}
    .compare+.compare{margin-top:5px}
    .compare details[open]{grid-column:1/-1}
    summary{cursor:pointer;color:#125682}
    .refs{margin:6px 0}
    details>a{margin-right:14px}
    b:target{background:#def4eb}
    .grid{margin-top:14px}
    .empty{color:#617487}
    footer{overflow-wrap:anywhere}
    @media(max-width:760px){.compare{grid-template-columns:repeat(2,minmax(0,1fr))}
    .compare>div:first-child,.compare details{grid-column:1/-1}
    .compare strong{font-size:13px;padding:2px 5px}}
    """
    )
    style_hash = b64encode(sha256(css.encode()).digest()).decode()
    summary = []
    for stage, label, data in ((original, "调整前", before), ("after", "模拟后", after)):
        if data:
            summary.append(f"""<article><b>{label} · {data["breaches"]} 项超限 / {data["unknown"]} 项待核</b>
            <p>净值 {_money(data["nav_cents"])}　现金 {_money(data["cash_cents"])}（{_percent(data["cash_weight_pct"])}）</p>
            <a href="{stage}/{key}.html">查看{label}风控明细</a></article>""")
        else:
            summary.append("<article><b>模拟后 · 无结果</b><p>缺失值不会按零计算。</p></article>")
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'sha256-{style_hash}'; base-uri 'none'; form-action 'none'">
    <title>模拟再平衡 · {cases[key]} | Rix Journal</title><style>{css}</style>
    <main id="top"><header><div>RIX JOURNAL　/　demo · core　/　{before["policy"]["version"]}</div>
    <h1>模拟再平衡</h1>截止 {before["as_of"]}　·　固定报价，费用与滑点为零　·　无实际交易</header>
    <nav aria-label="固定场景">{home}{tabs}</nav>
    <div class="grid"><article id="proposal"><small>建议 · {escape(plan["proposed_by"])} · {plan["proposed_at"]}</small>
    <h2>{STATUS[plan["state"]]}</h2>{_action(plan, key, original)}
    <p><a href="{key}.proposal.json">建议与计算记录</a></p></article>
    <article id="review"><small>独立复核 · 仅限模拟</small><h2>{review}</h2>{note}</article></div>
    <div class="grid">{"".join(summary)}</div>
    <h2>风险对照</h2><p>金额以 USD 计。权重分母包含现金，按未舍入数值判定。模拟结果不代表已批准或已执行。</p>
    {rows}<footer>建议 SHA256 <small>{head}</small><a href="#top">回到顶部 ↑</a></footer>
    </main></html>""".encode()
