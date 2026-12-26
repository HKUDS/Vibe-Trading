"""Static navigation across the six paper-v1 snapshots and their exact checks."""

from base64 import b64encode
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

from .portfolio_receipt import KINDS, STATES, _money, _subject, check_id
from .trade_performance import _fixed


def _cell(key, label, row):
    value = "—"
    if row["observed"] is not None:
        observed = Fraction(row["observed"])
        value = _fixed(observed) + "%" if row["unit"] == "pct" else _money(int(observed))
    return f"""<a class="{row["state"]}" href="portfolio/{key}.html#{check_id(row)}">
        <small>{label}</small><b>{value}</b><span>{STATES[row["state"]]}</span></a>"""


def render(cases, reports):
    css = Path(__file__).with_name("portfolio_matrix.css").read_text(encoding="utf-8")
    style_hash = b64encode(sha256(css.encode()).digest()).decode()
    base = reports["index"]
    columns = "".join(
        f'<a href="portfolio/{k}.html">{label} ↗<small>超限 {reports[k]["breaches"]} · 待核 {reports[k]["unknown"]}</small></a>'
        for k, label in cases.items()
    )
    rows = []
    for i, row in enumerate(base["checks"]):
        cap = str(row["limit"]) + "%" if row["unit"] == "pct" else _money(row["limit"]) + " USD"
        cells = "".join(_cell(k, label, reports[k]["checks"][i]) for k, label in cases.items())
        rows.append(
            f"""<section><h2>{_subject(row)} · {KINDS[row["kind"]]}<small>≤ {cap}</small></h2>{cells}</section>"""
        )
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'sha256-{style_hash}'; base-uri 'none'; form-action 'none'">
    <title>模拟组合 · 六场景对照 | Rix Journal</title><style>{css}</style>
    <main><header>RIX JOURNAL　/　demo · core　/　{base["policy"]["version"]}
    <h1>模拟组合风险对照</h1>{base["as_of"]}　·　美元现货　·　含现金净值</header>
    <p>选择任一数值或待核项，查看计算、限额与原始证据。六份快照独立核算。缺价或报价过期时，保留可独立核实的结论。</p>
    <div class="sheet"><nav><b>检查项与上限</b>{columns}</nav>{"".join(rows)}</div>
    <footer>规则 SHA256　{base["policy_sha256"]}<br>
    <a href="overview/index.html">查看 AAA 双策略总览 ↗</a>　另属 paper / sample，截止 1 月 8 日。成交、绩效和持仓与本表分开计算。</footer>
    </main></html>""".encode()
