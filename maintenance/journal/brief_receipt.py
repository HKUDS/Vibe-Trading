"""Render the paper brief with local evidence anchors and no active content."""

from base64 import b64encode
from fractions import Fraction
from hashlib import sha256
from html import escape
from pathlib import Path

from .portfolio_receipt import KINDS, LABELS, REASONS, _links, _money, _row, _rule_terms, _source, check_id
from .strategy_card import digest, encode
from .trade_performance import _fixed

NAMES = dict(
    max_symbol_pct="单标的上限",
    max_strategy_pct="单策略上限",
    min_cash_pct="现金下限",
    min_invested_pct="持仓下限",
)
REASONS_PREF = dict(
    budget_capacity="按当前净值和策略预算无法达到最低持仓",
    different_sources="同一指标有不同取值",
    policy_boundary="超出固定风控边界",
    incompatible_targets="最低持仓和其他目标无法同时满足",
)
RESULTS = dict(unknown="待核", within="符合", outside="偏离")


def _pct(value):
    return "待核" if value is None else _fixed(Fraction(value)) + "%"


def _lines(lines):
    return " ".join(f'<a href="#f{line}">原行 {line}</a>' for line in lines)


def _allocation_index(history):
    result = {}
    for fill in history["fills"]:
        for link in fill["links"]:
            strategy = f"{link['strategy_id']}@{link['version']}"
            result.setdefault((strategy, fill["line"]), []).append(link["index"])
    return result


def _matches(index, strategy, lines):
    indices = (n for line in lines for n in index.get((strategy, line), ()))
    return " ".join(f'<a href="#allocation-{n}">分配 #{n}</a>' for n in indices)


def _pref_id(row):
    return f"pref-{row['kind']}-{row['subject'].replace('@', '-')}"


def _pref_links(ids):
    return " ".join(f'<a href="#p-{key}">{key}</a>' for key in ids)


def _preferences(data):
    profile = data["profile"]
    if not profile["entries"]:
        return "<article>没有可用的声明偏好。仅展示固定风控与历史事实。</article>"
    personal = data["personal"]
    issues = "".join(
        f"""<p class="conflict" id="conflict-{n}"><b>{REASONS_PREF[c["reason"]]}</b> · 暂停使用
        {_pref_links(c["entries"])}　<a href="#policy">核对规则</a></p>"""
        for n, c in enumerate(personal["conflicts"], 1)
    )
    rows = []
    for r in sorted(personal["comparisons"], key=lambda r: r["state"] == "within"):
        subject = "组合" if r["subject"] == "core" else r["subject"].replace("@", " v")
        target = check_id(dict(kind=r["check"], subject=r["subject"]))
        rows.append(
            f"""<div class="preference {r["state"]}" id="{_pref_id(r)}"><div><b>{subject}</b> · {NAMES[r["kind"]]} {r["limit"]}%
        <small>当前 {_pct(r["observed"])}　{RESULTS[r["state"]]}</small></div>
        <div class="refs">{_pref_links(r["entries"])} <a href="#{target}">固定风控</a> {_links(r["refs"])}</div></div>"""
        )
    return f"<article>{issues}{''.join(rows)}</article>"


def _books(data, index):
    risk, hist = data["risk"], data["history"]
    allocation = risk["sources"]["allocation"]
    parts = []
    for name in risk["policy"]["budget_cents"]:
        weight = next(r for r in risk["checks"] if r["kind"] == "weight" and r["subject"] == name)
        shares = "持仓分配待核"
        if allocation["state"] == risk["sources"]["inventory"]["state"] == "ok":
            shares = " · ".join(f"{k} × {v}" for k, v in allocation["value"][name].items() if v) or "空仓"
        stats = ""
        version = hist["versions"].get(name)
        if version is None:
            stats = '<p>没有该版本的可用归因记录。<a href="#ledger">核对成交</a></p>'
        else:
            for period, label in (("recent_30_days", "近 30 日"), ("history", "导入累计")):
                s = version[period]
                rate = (s["win_rate_pct"] + "%") if s["count"] else "无样本"
                payoff = s["payoff_ratio"] or "样本不足"
                stats += f"""<div class="period"><b>{label} · {s["count"]} 单</b>　净额 {s["net_usd"]} USD
                <small>胜率 {rate}　赔率 {payoff}　费用 {s["fees_usd"]} USD</small>
                <div class="refs">{_lines(s["lines"]) or '<a href="#ledger">核对范围</a>'} {_matches(index, name, s["lines"])}</div></div>"""
        parts.append(f"""<article><b>{name.replace("@", " v")}　{_pct(weight["observed"])}</b>
        <p>{shares}</p><div class="refs"><a href="#{check_id(weight)}">策略权重</a>{_links(weight["refs"])}</div>{stats}</article>""")
    return "".join(parts)


def _ledger(hist):
    rows = []
    cycles = {line: c["lines"][0] for c in hist["cycles"] for line in c["lines"]}
    for f in hist["fills"]:
        cycle = cycles.get(f["line"])
        back = f'<a href="#cycle-{cycle}">查看本轮归因</a>' if cycle else ""
        links = "".join(
            f"""<small id="allocation-{link["index"]}">分配 #{link["index"]} · {escape(link["strategy_id"])} v{escape(link["version"])}
        × {escape(link["quantity"])} · 运行 {escape(link["run_id"])} · 决定 {escape(link["decision_id"])}
        · 订单 {escape(link["order_id"])}</small>"""
            for link in f["links"]
        )
        rows.append(f"""<article id="f{f["line"]}"><b>原行 {f["line"]} · {escape(f["id"])}</b>
        <p><code>{escape(f["raw"])}</code></p>{links or "缺少分配"}{back}</article>""")
    return "".join(rows)


def _behavior(history, index):
    rows = []
    for cycle in reversed(history["cycles"]):
        breakdown = "".join(
            f'<div class="refs">{escape(p["strategy"]).replace("@", " v")}　{p["net_usd"]} USD　{_lines(p["lines"])} {_matches(index, p["strategy"], p["lines"])}</div>'
            for p in cycle["portions"]
        )
        rows.append(
            f"""<article id="cycle-{cycle["lines"][0]}"><b>{escape(cycle["symbol"])}　{cycle["buys"]} 次买入 · {cycle["sells"]} 次卖出</b>
        <p>跨 {cycle["days"]} 个自然日 · 净额 {cycle["net_usd"]} USD</p>
        <small>平仓 {cycle["closed_at"]} UTC</small><div class="refs">{_lines(cycle["lines"])}</div>{breakdown or "本轮归因待补证"}</article>"""
        )
    return "".join(rows) or '<article>没有可核对的完整开平仓。<a href="#ledger">查看范围</a></article>'


def _focus(data):
    risk, history = data["risk"], data["history"]
    notes = []
    for r in risk["checks"]:
        if r["state"] == "breach":
            diff = -Fraction(r["headroom"])
            extra = (
                _money(int(diff)) + " USD"
                if r["unit"] == "cents"
                else ("&lt;0.01" if diff < Fraction(1, 100) else _fixed(diff)) + " 个百分点"
            )
            subject = "组合" if r["subject"] == "core" else r["subject"].replace("@", " v")
            notes.append(
                f'<p class="alert">{subject} {KINDS[r["kind"]]}超限 {extra}。<a href="#{check_id(r)}">核对限额</a></p>'
            )
    gaps = sorted({k for r in risk["checks"] for k in r["gaps"]})
    for k in gaps:
        message = (
            "净值为零" if k == "zero_nav" else f'<a href="#{k}">{LABELS[k]}{REASONS[risk["sources"][k]["state"]]}</a>'
        )
        notes.append(f'<p class="conflict">{message}。相关比率待核，暂停依赖这些证据的判断。</p>')
    for r in data["personal"]["comparisons"]:
        if r["state"] == "outside":
            subject = "组合" if r["subject"] == "core" else r["subject"].replace("@", " v")
            notes.append(f"""<p>{subject} 当前 {_pct(r["observed"])}，偏离{NAMES[r["kind"]]} {r["limit"]}%。
            <a href="#{_pref_id(r)}">查看偏好与来源</a></p>""")
    if data["personal"]["conflicts"]:
        notes.append('<p class="conflict">冲突偏好已暂停。<a href="#preferences">查看涉及的声明</a></p>')
    if not notes:
        notes.append('<p>当前九项固定检查通过。<a href="#checks">核对限额</a></p>')
    inventory = risk["sources"]["inventory"]
    if inventory["state"] == "ok":
        latest = {}
        for c in history["cycles"]:
            if inventory["value"].get(c["symbol"]):
                latest[c["symbol"]] = c
        for symbol, c in latest.items():
            detail = " · ".join(f"{escape(p['strategy']).replace('@', ' v')} {p['net_usd']} USD" for p in c["portions"])
            if detail:
                detail = f'<a href="#cycle-{c["lines"][0]}">{detail}</a>'
            notes.append(f"""<p><a href="#inventory">{symbol} 当前 {inventory["value"][symbol]} 股</a>。
            该标的最近一轮已平仓交易有 {c["buys"]} 次买入、{c["sells"]} 次卖出，净额 {c["net_usd"]} USD。
            {detail}　{_lines(c["lines"])}</p>""")
    return "".join(notes)


def render(data, key="brief", pages=None, *, simulation=None):
    risk, history, profile = data["risk"], data["history"], data["profile"]
    index = _allocation_index(history)
    personal = data["personal"]
    css = (
        Path(__file__).with_name("portfolio_receipt.css").read_text(encoding="utf-8")
        + """
    .formula{grid-column:1/-1;background:#f5f8fa;padding:5px 10px;border-radius:6px;overflow-wrap:anywhere}
    [id]{scroll-margin:16px}
    .line>*,.preference>*{min-width:0;overflow-wrap:anywhere}
    .line:target,.preference:target,small:target,div:target,.conflict:target,section:target{outline:3px solid #15836e;background:#effcf7}
    .related{display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:12px 16px;margin:12px 0}
    .period,.preference+.preference{border-top:1px solid #dce5eb;margin-top:12px;padding-top:12px}
    .preference{display:grid;grid-template-columns:1fr 2fr;gap:12px}
    .preference small{font-size:14px}
    .alert,.outside small{color:#9f321d;font-weight:600}
    .conflict{color:#815000;font-weight:600}
    .focus{border-left:4px solid #188273;margin-top:14px}
    .focus p{margin:5px 0}
    .refs{margin-top:6px}
    .summary{overflow-wrap:anywhere}
    .hash{overflow-wrap:anywhere;margin-bottom:6px}
    #ledger{scroll-margin:12px}
    h2{scroll-margin:12px}
    @media(max-width:760px){.preference{grid-template-columns:100%;gap:0}nav a{font-size:13px}header div{letter-spacing:0}}
    """
    )
    style_hash = b64encode(sha256(css.encode()).digest()).decode()
    tabs = "".join(
        f'<a href="{k}.html" aria-current="{str(key == k).lower()}">{v}</a>' for k, v in (pages or {}).items()
    )
    unknown = sum(r["state"] == "unknown" for r in personal["comparisons"])
    count = sum(r["state"] == "outside" for r in personal["comparisons"])
    related = ""
    comparison = None
    if simulation:
        case, action, review = simulation
        comparison = f"simulation/rebalance/{case}.html"
        related = f"""<article class="related"><b>原组合 · {escape(pages[case])}</b>
        <a href="simulation/baseline/portfolio/{case}.input.json">持仓快照</a>
        <a href="simulation/index.html">再平衡总览</a>
        <a href="{comparison}#proposal">{escape(action)}</a>
        <a href="{comparison}#review">{escape(review)}</a>
        <small>仅限模拟，偏好不会改变建议或批准状态。</small></article>"""
    evidence = "".join(
        _source(k, item, risk["checks"], risk["as_of"], prefix="/risk") for k, item in risk["sources"].items()
    )
    checks = "".join(_row(row, risk, i, prefix="/risk", comparison=comparison) for i, row in enumerate(risk["checks"]))
    prefs = "".join(
        f"""<article id="p-{r["entry"]}"><b>{r["entry"]} · {NAMES[r["kind"]]} {r["pct"]}%</b>
    <p>主动声明 · 来源 {r["source"]} · 版本 {r["revision"]}</p><small>{r["at"]}</small></article>"""
        for r in profile["entries"]
    )
    policy = risk["policy"]
    warning = ""
    if history["withheld"]:
        missing = "、".join(escape(g["execution_id"]) for group in history["withheld"] for g in group["gaps"])
        warning = f'<p class="alert">归因不完整，{missing} 缺少分配。相关整轮已排除，绩效仅含可归因部分。<a href="#ledger">核对原行</a></p>'
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'sha256-{style_hash}'; base-uri 'none'; form-action 'none'">
    <title>交易员简报 · {profile["trader"]} | Rix Journal</title><style>{css}</style>
    <main id="top"><header><div>RIX JOURNAL　/　demo · core　/　{profile["trader"]}</div>
    <h1>交易员简报</h1>截止 {risk["as_of"]}　·　模拟组合　·　USD　·　只读</header>
    <nav aria-label="演练场景">{tabs}</nav>
    <section class="summary" id="nav">
    <div><small>组合净值 · USD</small><b>{_money(risk["nav_cents"])}</b></div>
    <div><small>现金占比</small><b>{_pct(risk["cash_weight_pct"])}</b></div>
    <div><small>硬限额 · 超限 / 待核</small><b>{risk["breaches"]} / {risk["unknown"]}</b></div>
    <div><small>偏好 · 偏离 / 冲突 / 待核</small><b>{count} / {len(personal["conflicts"])} / {unknown}</b></div></section>
    <article class="focus"><b>本次关注</b>{_focus(data)}{warning}</article>{related}
    <nav aria-label="简报目录"><a href="#books">策略绩效</a><a href="#behavior">逐轮交易</a><a href="#preferences">风险偏好</a>
    <a href="#checks">固定风控</a><a href="#ledger">成交证据</a><a href="{key}.json">完整 JSON</a></nav>
    <h2 id="books">当前持仓与策略绩效</h2>
    <p>持仓来自独立快照，历史成交仅供复盘，无法据此还原当前持仓。按相同策略版本和最终平仓日统计。
    近 30 日自 {history["recent_start"]} 起。样本数按完整开平仓计算，赔率需同时有盈利与亏损样本。</p>
    <div class="grid">{_books(data, index)}</div>
    <h2 id="behavior">历史交易行为 · 账户口径</h2>
    <p>按标的从空仓到清仓合并，包含不同策略的成交。历史行为不会写入偏好。</p>
    <div class="grid">{_behavior(history, index)}</div>
    <h2 id="preferences">个人风险偏好</h2>
    <p>仅采用截止时点可用的主动声明。偏好偏离单独提示，固定限额始终独立计算。</p>
    {_preferences(data)}<div class="grid">{prefs}</div>
    <h2 id="checks">固定风控 · <a href="#policy">{policy["version"]}</a></h2>
    <p>上限含等号，按含现金净值和未舍入数值判断。净值依据 {_links(risk["nav_refs"])}</p>
    <section><div class="line head"><div>检查项</div><div>实际</div><div>上限与余量</div><div>结论</div><div>证据</div></div>{checks}</section>
    <h2>持仓、报价与规则原件</h2><div class="grid">{evidence}
    <article id="policy"><b>{policy["version"]} · <span id="rule-max_age_seconds">有效期 {policy["max_age_seconds"]} 秒</span></b>
    {_rule_terms(policy)}<small>规则 SHA256　{risk["policy_sha256"]}</small></article>
    <article><b>证据摘要 · SHA256</b><p>组合快照</p><small>{risk["input_sha256"]}</small>
    <p>本次偏好</p><small>{digest(encode(profile))}</small><p><a href="#top">回到顶部 ↑</a></p></article></div>
    <h2 id="ledger">成交原行与策略分配</h2>
    <p>截止前及当时共 {history["coverage"]["included_rows"]} 条，已归因 {history["coverage"]["attributed_rows"]} 条。
    期初声明空仓，仅覆盖导入记录。时间按 UTC 解释。</p>
    <small class="hash">CSV SHA256　{history["source_sha256"]}</small>
    <small class="hash">分配清单 SHA256　{history["manifest_sha256"]}</small>
    <div class="grid">{_ledger(history)}</div>
    <footer>离线静态副本 · 更正或清除后请重新导出。已导出的文件不会随记忆库变化。　<a href="#top">回到顶部 ↑</a></footer></main></html>""".encode()
