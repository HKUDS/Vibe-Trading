"""Replay and verify the six simulations against the integrated fixed portfolio."""

import argparse
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from . import combined_portfolio
from .portfolio_trial import AS_OF, CASES
from .rebalance_trial import stages
from ..portfolio_receipt import KINDS, STATES, _money, _subject, check_id
from ..rebalance_receipt import STATUS, review_status
from ..review_bundle import _read_bounded
from ..strategy_card import digest, encode

# Canonical file map of the original standalone trial, with its before/ paths.
FIXED_JSON = "b2c96d809c8f36b04808743bf71e02f1b5fc8564086c3339235286020e711582"


def _scenario(key, plan, decision):
    url = f"rebalance/{key}.html"
    before, after = plan["before"], plan["after"]
    action = "、".join(f"{leg['symbol']} 减 {leg['shares']} 股" for leg in plan["legs"])
    if not action:
        action = STATUS[plan["state"]]
    risk = f"{before['breaches']} 超限 · {before['unknown']} 待核"
    cash = _money(before["cash_cents"])
    if after:
        risk += f" → {after['breaches']} 超限 · {after['unknown']} 待核"
        cash += " → " + _money(after["cash_cents"])
    else:
        risk += " → 未模拟"
    links = []
    for i, row in enumerate(before["checks"]):
        post = STATES[after["checks"][i]["state"]] if after else "—"
        links.append(f"""<a class="{row["state"]}" href="{url}#{check_id(row)}">
        {_subject(row)} · {KINDS[row["kind"]]}<small>{STATES[row["state"]]} → {post}</small></a>""")
    return f"""<article><h2><a href="{url}">{CASES[key]}</a></h2>
    <p>{risk}</p><div class="actions"><a href="{url}#proposal">{action}</a>
    <a href="{url}#review">{review_status(plan, decision)}</a></div>
    <p>现金 {cash} USD</p><div class="checks">{"".join(links)}</div></article>"""


def render(results):
    css = (
        Path(__file__).parents[1].joinpath("portfolio_receipt.css").read_text(encoding="utf-8")
        + """
    h2{margin:0}.actions{display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;font-weight:650}
    .checks{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px}
    .checks a{padding:8px;font-size:13px;border-radius:6px;text-decoration:none;background:#edf4f7}
    .checks .breach{background:#ffe3de;color:#88230e}.checks .unknown{background:#fff0c9;color:#694000}
    .checks small{color:inherit;font-weight:650}
    @media(max-width:520px){.checks{grid-template-columns:repeat(2,minmax(0,1fr))}}
    """
    )
    style_hash = b64encode(sha256(css.encode()).digest()).decode()
    cards = "".join(_scenario(key, *results[key]) for key in CASES)
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'sha256-{style_hash}'; base-uri 'none'; form-action 'none'">
    <title>模拟再平衡总览 | Rix Journal</title><style>{css}</style>
    <main><header><div>RIX JOURNAL　/　demo · core　/　{AS_OF}</div>
    <h1>模拟再平衡总览</h1>固定报价 · 零费用与滑点 · 仅限模拟，无实际交易</header>
    <nav><a href="baseline/index.html">查看原组合六场景 ↗</a>调整前 → 模拟后　·　— 表示证据不足，未模拟</nav>
    <p>选择检查项查看两侧的计算、规则和来源。减仓建议与独立复核分开记录，模拟批准由样例角色完成。</p>
    <div class="grid">{cards}</div></main></html>""".encode()


def verify(root: Path):
    """Rebuild the proposals and decision using fresh temporary roles, without writing to root."""
    baseline = combined_portfolio.verify(root / "baseline")
    files = {"baseline/" + name: value for name, value in baseline["files"].items()}
    output = root / "rebalance"
    with TemporaryDirectory() as temporary:
        expected = Path(temporary)
        results = stages(expected, root / "baseline/portfolio", integrated=True)
        paths = {p.relative_to(expected) for p in expected.rglob("*") if p.is_file()}
        if paths != {p.relative_to(output) for p in output.rglob("*") if p.is_file()}:
            raise ValueError("missing or extra simulation evidence")
        for path in sorted(paths):
            raw = _read_bounded(output / path)
            if raw != (expected / path).read_bytes():
                raise ValueError(f"simulation evidence differs: {path}")
            files["rebalance/" + path.as_posix()] = digest(raw)
    index = _read_bounded(root / "index.html")
    if index != render(results):
        raise ValueError("rebalance index differs")
    files["index.html"] = digest(index)
    pins = {
        k.replace("baseline/portfolio/", "before/").removeprefix("rebalance/"): v
        for k, v in files.items()
        if k.endswith(".json")
    }
    if digest(encode(pins)) != FIXED_JSON:
        raise ValueError("original simulation records changed")
    return dict(
        portfolio_sha256=baseline["portfolio_sha256"],
        rebalance_sha256=digest(encode(files)),
        before_checks=baseline["checks"],
        after_checks=sum(len(plan["after"]["checks"]) for plan, _ in results.values() if plan["after"]),
        files=files,
    )


def trial(root: Path):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    combined_portfolio.trial(root / "baseline")
    output = root / "rebalance"
    output.mkdir()
    results = stages(output, root / "baseline/portfolio", integrated=True)
    (root / "index.html").write_bytes(render(results))
    return verify(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verify", action="store_true", help="replay and compare without updating reports")
    args = parser.parse_args()
    try:
        result = (verify if args.verify else trial)(args.directory)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"rebalance trial: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
