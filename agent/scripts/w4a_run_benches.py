"""Reproduce the Alpha191 article from the repository root.

Run python agent/scripts/w4a_run_benches.py, then w4a_patch_blog.py.
Use --all to include the original S&P 500 and Qlib comparisons. The old
single-asset BTC run cannot measure cross-sectional rank IC.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

AGENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))
REPORTS = Path.home() / ".vibe-trading" / "reports" / "w4a"
BENCHES = [
    ("gtja191", "csi300", "2018-2025"),
    ("alpha101", "sp500", "2020-2025"),
    ("qlib158", "csi300", "2020-2025"),
]


def _run(zoo: str, universe: str, period: str, output: Path) -> dict:
    from src.factors.bench_runner import run_bench
    from src.tools.alpha_bench_tool import _CSP, _REPORT_CSS, _render_html

    key = f"{zoo}_{universe}"
    result = run_bench(zoo=zoo, universe=universe, period=period, top=20)
    if result["status"] != "ok":
        return result
    rows = result.pop("rows")
    skipped = result.pop("skipped")
    if not rows:
        return {**result, "status": "error", "error": "No factors could be tested"}
    report = output / f"bench_{key}.html"
    report.write_text(
        _render_html(
            {
                **result,
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "csp": _CSP,
                "css": _REPORT_CSS,
                "top": [dict(row, zoo=zoo) for row in sorted(rows, key=lambda r: -r["ir"])[:20]],
                "failures": [dict(row, alpha_id=row["id"]) for row in skipped[:10]],
            }
        ),
        encoding="utf-8",
    )
    result.update(key=key, report_path=str(report))
    raw = {"meta": result, "rows": rows, "skipped": skipped}
    (output / f"bench_{key}.json").write_text(json.dumps(raw, indent=2, default=str), encoding="utf-8")
    return {**result, "skipped": skipped}


def main() -> int:
    """Run the selected panels and save the summary.

    Returns:
        Nonzero if any requested panel failed.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="Include both comparison panels")
    parser.add_argument("--output-dir", type=Path, default=REPORTS)
    args = parser.parse_args()
    load_dotenv(AGENT / ".env")
    # Keep universe caches outside the checkout even with a project-local runtime.
    os.environ["VIBE_TRADING_HOME"] = str(Path.home() / ".vibe-trading")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    entries = {}
    for zoo, universe, period in BENCHES if args.all else BENCHES[:1]:
        key = f"{zoo}_{universe}"
        print(f"Running {key} ({period})", flush=True)
        try:
            entry = _run(zoo, universe, period, output)
        except Exception as exc:
            entry = {"status": "error", "error": str(exc)}
        entries[key] = entry
        print(key, entry.get("error", entry["status"]), flush=True)
    summary = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "zoos": entries}
    path = output / "bench_summary.json"
    path.write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    print(path)
    return int(any(entry["status"] != "ok" for entry in entries.values()))


if __name__ == "__main__":
    sys.exit(main())
