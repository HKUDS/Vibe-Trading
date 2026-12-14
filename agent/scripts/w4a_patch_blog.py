"""Refresh the published Alpha191 article from w4a_run_benches.py.

Default output is a review copy next to bench_summary.json. Use --in-place
only after reviewing the analysis against the new results.
"""

from __future__ import annotations

import argparse
import json
import re
from html import escape
from pathlib import Path

POST = Path(__file__).resolve().parents[2] / "wiki/research-lab/posts/alpha-191-in-2026.html"
REPORTS = Path.home() / ".vibe-trading" / "reports" / "w4a"
THEMES = {
    "Volume-price interaction": "volume",
    "Short-horizon volatility": "volatility",
    "Reversal": "reversal",
    "Momentum": "momentum",
    "Turnover / liquidity": "liquidity",
    "Microstructure / range": "microstructure",
    "Sentiment": "sentiment",
}


def _replace(text: str, pattern: str, replacement: str, count: int = 1) -> str:
    # Literal replacement keeps LaTeX backslashes out of the regex grammar.
    updated, found = re.subn(pattern, lambda m: m.groupdict().get("prefix", "") + replacement, text, flags=re.DOTALL)
    if found != count:
        raise ValueError(f"Expected {count} matches for {pattern}, found {found}")
    return updated


def _cards(rows: list[dict], category: str) -> str:
    cards = []
    for row in rows:
        name = escape(row["id"])
        if category == "reversed":
            name += " (reversed)"
        cards.append(
            '<article class="alpha-card">\n'
            f'          <span class="alpha-id">{name}</span>\n'
            f'          <pre class="formula-block"><code>{escape(row["formula_latex"])}</code></pre>\n'
            f'          <p class="alpha-note">Mean IC = {row["ic_mean"]:.4f}, IR = {row["ir"]:.4f}.</p>\n'
            "        </article>"
        )
    return "\n        ".join(cards)


def _patch(text: str, summary: dict) -> str:
    entry = summary["zoos"]["gtja191_csi300"]
    meta = entry.get("meta", {})
    if (
        entry["status"] != "ok"
        or entry["zoo"] != "gtja191"
        or entry["universe"] != "csi300"
        or entry["period"] != "2018-2025"
        or entry["horizon"] != 1
        or meta.get("pit_membership") is not True
        or meta.get("degraded")
        or meta.get("price_adjustment") != "qfq"
    ):
        raise ValueError("Need a successful daily CSI 300 run with historical membership and adjusted prices")
    tested = entry["n_alphas_tested"]
    alive, rev, dead = (entry[k] for k in ("alive", "reversed", "dead"))
    if alive + rev + dead != tested or tested + entry["n_skipped"] != 191:
        raise ValueError("Counts do not reconcile to Alpha191")
    date = escape(summary["generated_at"][:10])
    text = _replace(
        text,
        r"(?<=<h2>TL;DR</h2>\n        <p>).*?(?=</p>)",
        f"Of 191 GTJA alphas, {tested} could be tested on the CSI 300 over 2018&ndash;2025. "
        f"{alive} passed all three filters, {rev} reversed sign and {dead} fell short in both directions. "
        f"The remaining {entry['n_skipped']} could not be scored.",
    )
    text = _replace(
        text,
        r'(?<=<p class="callout">)Numbers below.*?(?=</p>)',
        f"Numbers below come from the {date} run on the available CSI 300 sample. See Universe for coverage.",
    )
    fields = {field["field"]: field for field in meta["data_availability"]["fields"]}
    close = fields["close"]["validation"]
    average = close["symbols"] * close["non_null_ratio"]
    text = _replace(
        text,
        r"(?<=<h3>Universe</h3>\n        <p>).*?(?=</p>)",
        f"The CSI 300 panel contains {int(meta['constituent_count'])} distinct names across "
        f"{int(close['rows'])} trading days. It averages {average:.1f} usable closing prices per day. "
        "The loader applies historical membership masks and adjusts prices for corporate actions. "
        "Missing rosters or prices can change which stocks enter the daily rankings.",
    )
    text = _replace(
        text,
        r"(?<=<h3>Survivorship bias in the universe</h3>\n        <p>).*?(?=</p>)",
        "The original run used a single roster throughout the window. This run uses dated rosters, "
        "but the loader can carry the earliest available roster back to earlier dates. "
        "Partial coverage and hindsight selection can both bias IC estimates.",
    )
    skipped = entry["skipped"]
    if len(skipped) != entry["n_skipped"]:
        raise ValueError("Missing skipped factor details")
    details = " ".join(
        f"<code>{escape(row['id'])}</code> ({escape(row['reason'].removeprefix(row['id'] + ': '))})." for row in skipped
    )
    text = _replace(
        text,
        r"(?<=<h3>Tushare data scope</h3>\n        <p>).*?(?=</p>)",
        "Tushare provides end-of-day bars and traded amounts. Some formulas use a benchmark proxy, "
        "so their results depend on the available cross-section. "
        + (f"Skipped formulas include {details}" if skipped else "All formulas were scored."),
    )
    text = _replace(text, r"up to more than \d+\.", f"up to more than {tested}.")
    for key in ("alive", "reversed", "dead"):
        text = _replace(text, rf'(?<=<span class="num-{key}">)\d+(?=</span>)', str(entry[key]), 2)

    themes = entry["by_theme"]
    for label, tag in THEMES.items():
        bucket = themes[tag]
        n, passed = bucket["count"], bucket["alive"]
        cells = f"<td>{n}</td>\n              <td>{passed / n:.0%} ({passed}/{n})</td>"
        pattern = rf"(?P<prefix><td>{re.escape(label)}</td>\s*<td>.*?</td>\s*)"
        text = _replace(text, pattern + r"<td>[^<]*</td>\s*<td>[^<]*</td>", cells)
    best = max(THEMES, key=lambda label: themes[THEMES[label]]["alive"] / themes[THEMES[label]]["count"])
    bucket = themes[THEMES[best]]
    text = _replace(
        text,
        r"(?<=</table>\n\n        <p>).*?(?=</p>)",
        f"{best} had a survival rate of {bucket['alive'] / bucket['count']:.0%}, "
        f"with {bucket['alive']} of {bucket['count']} factors passing. Small groups can give unstable rates.",
    )
    for heading, category, size, rows in (
        ("Top 5 surviving alphas", "alive", 5, entry["top5_by_ir"]),
        ("Three alphas that now point the other way", "reversed", 3, entry["dead_examples"][:3]),
    ):
        if len(rows) != size or any(row["category"] != category for row in rows):
            raise ValueError(f"Results no longer support the heading '{heading}'")
        start = text.index(f"<h3>{heading}</h3>")
        end = text.index("<h3>", start + 1)
        section = text[start:end]
        if section.count('<article class="alpha-card">') != size:
            raise ValueError(f"Unexpected card count under {heading}")
        section = _replace(section, r'<article class="alpha-card">.*</article>', _cards(rows, category))
        text = text[:start] + section + text[end:]
    text = _replace(
        text,
        r"(?<=<h3>One paragraph of reflection</h3>\n        <p>).*?(?=</p>)",
        f"Only {alive} of {tested} tested formulas passed all three filters. This result describes "
        "short-horizon signals on the CSI 300. It says little about other markets or holding periods.",
    )
    mt = entry["multiple_testing"]
    text = _replace(
        text,
        r"<h3>\d+ formulas, one test each</h3>\s*<p>.*?</p>",
        f"<h3>{tested} formulas, one test each</h3>\n        <p>Across {tested} trials, the expected maximum IR "
        f"under the null is {mt['expected_max_ir_under_null']:.3f}. The highest observed IR was "
        f"{mt['best_ir']:.3f} (<code>{escape(mt['best_id'])}</code>). "
        f"The deflated probability was {mt['deflated_probability']:.4f}.</p>",
    )
    return text


def main() -> int:
    """Render a review copy or update the article.

    Returns:
        Zero after a successful write.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", type=Path, default=REPORTS / "bench_summary.json")
    parser.add_argument("--in-place", action="store_true")
    args = parser.parse_args()
    target = POST if args.in_place else args.summary.with_name(f"{POST.stem}.preview.html")
    try:
        summary = json.loads(args.summary.read_text(encoding="utf-8"))
        result = _patch(POST.read_text(encoding="utf-8"), summary)
    except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError) as exc:
        parser.error(f"Article unchanged. Check the benchmark and template ({exc})")
    target.write_text(result, encoding="utf-8")
    print(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
