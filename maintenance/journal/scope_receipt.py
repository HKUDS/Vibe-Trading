"""Offline links only to records admitted by the event and access checks."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from pathlib import Path

from .venue_receipt import NAMES

RES = dict(trades="成交", events="事件", assets="映射")
STATUS = dict(
    settled="结算已核",
    pending="结算待证",
    invalid_settlement="结算时间异常",
    duplicate_receipt="重复取得凭证",
    different_timestamp="成交与凭证时间不符",
    premature_receipt="取得早于成交",
    unmapped="无有效映射",
    ambiguous="多条有效映射",
    identity_conflict="类别或计价冲突",
)
DENIED = dict(
    invalid_key="凭据无效",
    inactive="授权不在有效期内",
    revoked="授权已撤销",
    action_denied="仅可读取",
    scope_denied="账户或期间不符",
    venue_denied="平台未授权",
)


def _panel(panel, integrated, fees):
    venue = panel["venue"]
    records = {}
    returns = {}

    def links(refs, anchor):
        anchors = []
        for r in refs:
            tag = f'{venue}-{r["resource"]}-{r["line"]}'
            label = f'{RES[r["resource"]]} L{r["line"]}'
            if r["end"] != r["line"]:
                label += f'–{r["end"]}'
            records[tag] = f'<article id="{tag}"><b>{label}</b><pre>{escape(r["raw"])}</pre>'
            if integrated:
                returns.setdefault(tag, []).append(f'<a href="#{anchor}">返回 {anchor}</a>')
            anchors.append(f'<a href="#{tag}">{label}</a>')
        return " ".join(anchors)

    lines = []
    for item in panel["rows"]:
        trade = item["trade"]
        asset = item["asset"]
        settlement = item["settlement"]
        state = settlement["state"]
        badge = "pass" if state == "settled" else "unknown" if state == "pending" else "breach"
        settled = ""
        if state == "settled":
            settled = f'<small>结算 {settlement["settled_at"]}</small><small>取得 {settlement["obtained_at"]}</small>'
        name = asset["key"] if asset["state"] == "mapped" else STATUS[asset["state"]]
        anchor = f'{venue}-{trade["execution_id"]}'
        fee = ""
        if fees is not None:
            ident = trade["execution_id"]
            line = fees[venue, ident]
            fee = f'<a href="venue/venues/index.html#{venue}-pair-{ident}">费用核对</a><a href="venue/venues/index.html#{venue}-ledger-{line}">结单 L{line}</a>'
        lines.append(f"""<div class="event" id="{anchor}">
        <div><b>{trade["execution_id"]} · {trade["symbol"]}</b>
        <small>{trade["side"]}　{trade["quantity"]} × {trade["price"]} {trade["currency"]}</small>
        <small>成交 {item["executed_at"]}</small><small>取得 {item["obtained_at"]}</small>
        <div class="refs">{links(item["refs"], anchor)}{fee}</div></div>
        <div class="{badge}"><strong>{STATUS[state]}</strong>{settled}
        <div class="refs">{links(settlement["refs"], anchor)}</div></div>
        <div><b>{name}</b><small>类别 / 基础资产 / 计价币种</small>
        <div class="refs">{links(asset["refs"], anchor)}</div></div></div>""")
    withheld = panel["withheld"]
    notice = ""
    if withheld:
        notice = f"""<p class="warn">未展示成交　截止时不可见或缺凭证 {withheld.get("unavailable",0)} 笔 ·
        取得记录异常 {withheld.get("invalid_receipt",0)} 笔</p>"""
    for issue in panel["issues"]:
        anchor = f'{venue}-issue-{issue["trade_line"]}'
        tag = f' id="{anchor}"' if integrated else ""
        notice += f'<div class="refs warn"{tag}>成交 L{issue["trade_line"]} · {STATUS[issue["reason"]]}　{links(issue["refs"], anchor)}</div>'
    body = (
        f"""<section class="block" id="{venue}"><h2>{NAMES[venue]}</h2>{notice}{"".join(lines)}</section>"""
    )
    hashes = "".join(f"<small>{RES[k]} SHA256　{v}</small>" for k, v in panel["files"].items())
    for tag in records:
        if tag in returns:
            records[tag] += f'<div class="refs">{"".join(returns[tag])}</div>'
        records[tag] += "</article>"
    proof = f"""<section class="block proof"><h2>{NAMES[venue]}　<a href="#{venue}">返回核对 ↑</a></h2>
    <small>{panel["adapter"]}　{panel["adapter_sha256"]}</small>{hashes}{"".join(records.values())}</section>"""
    return body, proof


def _groups(data):
    result = []
    for key, records in sorted(data["groups"].items()):
        links = "".join(
            f"""<a href="#{r["venue"]}-{r["execution_id"]}">{r["venue"]} · {r["symbol"]} · {r["execution_id"]}</a>"""
            for r in records
        )
        result.append(f'<article class="group"><b>{key}</b><div class="refs">{links}</div></article>')
    return "".join(result) or "<article>暂无可确认的资产身份</article>"


def render(data, key="result", cases=None, *, label=None, fees=None):
    integrated = label is not None
    scope, c = data["scope"], data["counts"]
    css = Path(__file__).with_name("portfolio_receipt.css").read_text(encoding="utf-8") + """
    .block{margin:16px 0;padding:18px;overflow-wrap:anywhere}
    .block h2{margin:0 0 12px;font-size:18px}
    .event{display:grid;grid-template-columns:1fr 1fr 1fr;gap:16px;border-top:1px solid #dce5eb;padding:14px 0}
    .event:target,.block:target{background:#effcf7;outline:2px solid #15836e}
    .event:target{padding:14px 8px}
    .refs{margin-top:7px}
    .warn{color:#934514}
    pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px}
    .proof article{margin-top:10px;padding:10px 14px}
    .proof a{font-size:14px}
    .denied{display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;padding:8px 0;border-top:1px solid #dce5eb}
    @media(max-width:800px){.event{grid-template-columns:100%;gap:12px}.block{padding:12px}.summary{overflow-wrap:anywhere}header div{letter-spacing:0}}
    """
    tabs = "".join(
        f'<a href="{k}.html" aria-current="{str(k==key).lower()}">{v}</a>' for k, v in (cases or {}).items()
    )
    if fees is not None:
        tabs += '<a href="venue/index.html">费用与组合总览 ↗</a>'
    if integrated:
        css += ".denied:target,.warn:target{outline:2px solid #15836e} .proof .refs a{font-size:13px}"
    style_hash = b64encode(sha256(css.encode()).digest()).decode()
    panels, proofs = zip(*(_panel(p, integrated, fees) for p in data["venues"]))
    refused = ""
    for i, r in enumerate(data.get("denied_tests", []), 1):
        tag = f' id="denied-{i}"' if integrated else ""
        reason = f'<a href="#denied-{i}">{r["reason"]}</a>' if integrated else ""
        refused += f'<div class="denied"{tag}><b>{r["test"]}</b><span>已阻断 · {DENIED[r["reason"]]}</span>{reason}</div>'
    demo = (
        f'<section class="block"><h2>独立越权测试 · 拒绝请求不返回数据</h2>{refused}</section>'
        if refused
        else ""
    )
    title = f"只读事件核对 · {label}" if label else "只读事件核对"
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'sha256-{style_hash}'; base-uri 'none'; form-action 'none'">
    <title>只读事件核对 · Rix Journal</title><style>{css}</style><main id="top">
    <header><div>RIX JOURNAL　/　模拟账户 {scope["account"]}　·　{scope["month"]}</div><h1>{title}</h1>
    数据截止 {scope["as_of"]}　·　全部时间为 UTC</header>
    <nav>{tabs}</nav><section class="summary">
    <div><small>可见 / 未展示</small><b>{c["visible"]} / {c["withheld"]}</b></div>
    <div><small>结算已核 / 待证</small><b>{c["settled"]} / {c["pending"]}</b></div>
    <div><small>结算异常</small><b>{c["invalid_settlement"]}</b></div>
    <div><small>身份组 / 待核记录</small><b>{len(data["groups"])} / {c["unresolved"]}</b></div></section>
    <section class="block"><h2>只读授权 · {", ".join(scope["venues"])}</h2>
    <p>访问 {scope["accessed_at"]}　·　有效期 {scope["starts"]} 至 {scope["expires"]}，到期即失效。</p>
    <small>仅限成交、事件和资产映射。成交月按 UTC 确定。缺少当时可见的结算凭证时显示待证。</small>
    <div class="refs"><a href="#groups">按身份核对</a><a href="#evidence">原始记录</a><a href="{key}.json">完整 JSON</a></div></section>
    {demo}{"".join(panels)}
    <h2 id="groups">资产身份对照</h2><p>按类别、基础资产标识与计价币种分组。仅引用唯一有效映射，不合计余额或换汇。</p>
    <div class="grid">{_groups(data)}</div>
    <h2 id="evidence">可见原始记录</h2><p>每条证据附源文件物理行号，摘要对应完整输入文件。不可见记录不展示原文。</p>
    {"".join(proofs)}<footer>仅用于本机模拟复核。　<a href="#top">回到顶部 ↑</a></footer></main></html>""".encode()
