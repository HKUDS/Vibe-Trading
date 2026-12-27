"""Navigate the four fixed fee scenarios by venue and execution, never by row order."""

from base64 import b64encode
from hashlib import sha256
from pathlib import Path

from .venue_receipt import REASONS, pair_id


def _cell(case, label, venue, pair, trade):
    state = pair["state"]
    if state == "matched":
        fee = trade["normalized"]["fee"]
        result = f"一致 · {fee} {pair['fee_asset']}"
    elif state == "mismatch":
        delta = pair["delta"]
        sign = "" if delta.startswith("-") else "+"
        result = f"差额 {sign}{delta} {pair['fee_asset']}"
    else:
        result = REASONS[pair["reason"]]
    return f"""<a class="{state}" href="venues/{case}.html#{pair_id(venue, pair)}">
    <small>{label}</small>{result}</a>"""


def render(cases, reports, cycles):
    css = (
        Path(__file__).with_name("portfolio_receipt.css").read_text(encoding="utf-8")
        + """
    .trade{display:grid;grid-template-columns:1.1fr repeat(4,1fr);align-items:center;gap:6px;padding:9px}
    .trade+.trade{border-top:1px solid #dde6ec}
    .trade a{background:#e8f5f1;color:#12604c;text-decoration:none;padding:9px;border-radius:7px;font-weight:650}
    .trade .mismatch{background:#ffebe5;color:#922f18}.trade .unknown{background:#fff3d4;color:#785100}
    .trade small{font-weight:400;margin-bottom:2px}
    .trade a small{color:inherit}
    .trade b{padding:6px}
    .grid{grid-template-columns:repeat(3,1fr)}
    article h2{margin:0 0 6px;font-size:17px}
    @media(max-width:900px){.grid{grid-template-columns:1fr}.trade{grid-template-columns:repeat(2,minmax(0,1fr))}
    .trade b{grid-column:1/-1}.trade b small{display:inline;margin-left:10px}.trade a{font-size:13px;overflow-wrap:anywhere}}
    """
    )
    style_hash = b64encode(sha256(css.encode()).digest()).decode()
    rows = {}
    for case, label in cases.items():
        for report in reports[case]:
            venue = report["scope"]["venue"]
            trades = {r["line"]: r for r in report["trades"]["rows"]}
            for pair in report["pairs"]:
                trade = trades[pair["fill_lines"][0]]
                identity = (venue, pair["execution_id"])
                if case == "index":
                    fill = trade["normalized"]
                    side = "买入" if fill["side"] == "buy" else "卖出"
                    rows[identity] = [
                        f"""<b>{venue.title()} · {pair["execution_id"]}
                        <small>{fill["symbol"]}　{side} {fill["quantity"]}</small></b>"""
                    ]
                rows[identity].append(_cell(case, label, venue, pair, trade))
    matrix = "".join('<div class="trade">' + "".join(cells) + "</div>" for cells in rows.values())
    cards = []
    for venue, report in cycles.items():
        stats = report["history"]
        cards.append(f"""<article><h2>{venue.title()} · 模拟券商</h2>
        费用 {stats["fees_usd"]} USD　净额 {stats["net_usd"]} USD
        <div class="refs"><a href="venues/index/{venue}.normalized.csv">标准成交</a>
        <a href="venues/index/{venue}.cycles.json">分费与回放</a></div></article>""")
    spot = next(r for r in reports["index"] if r["scope"]["venue"] == "orbit")
    totals = "　".join(f"{total['export']} {asset}" for asset, total in spot["compared_totals"].items())
    tabs = "".join(f'<a href="venues/{k}.html">{v}</a>' for k, v in cases.items())
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'sha256-{style_hash}'; base-uri 'none'; form-action 'none'">
    <title>模拟成交与费用 | Rix Journal</title><style>{css}</style>
    <main><header><div>RIX JOURNAL　/　demo　/　2026-01 UTC</div>
    <h1>逐笔费用对照</h1>两家模拟券商 · 一家模拟现货交易所 · 同七笔成交的四种核对结果</header>
    <nav aria-label="场景明细">{tabs}</nav>
    <p>选择一项查看成交、费用结单原行和映射。差额为成交费用减结单费用，负费用表示返佣。缺证不补零。</p>
    <section>{matrix}</section>
    <h2>正常场景 · 导入结果</h2>
    <p>两份股票样例各自声明期初空仓，分别复算至 1 月末。其余三个场景均暂停股票导出。现货只按原币核对。</p>
    <div class="grid">{"".join(cards)}<article><h2>Orbit · 模拟现货</h2>{totals}
    <div class="refs"><a href="venues/index.html#orbit">逐币汇总</a></div></article></div>
    <footer><a href="brief/index.html">当前组合与交易员简报 ↗</a>　独立样例，未提供策略分配，以上成交不计入原组合。</footer>
    </main></html>""".encode()
