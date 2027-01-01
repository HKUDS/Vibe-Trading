"""Portfolio command parser registration."""
from __future__ import annotations
import argparse

def register(subparsers: argparse._SubParsersAction) -> None:
    """Register portfolio snapshot, source, import, and rebalance commands.

    Args:
        subparsers: Parent subparser collection for the portfolio command.
    """
    portfolio_parser = subparsers.add_parser("portfolio", help="Read-only multi-broker portfolio (the Web UI /portfolio page, in the terminal)")
    portfolio_subparsers = portfolio_parser.add_subparsers(dest="portfolio_command")
    portfolio_show_parser = portfolio_subparsers.add_parser("show", help="Print a stored snapshot")
    portfolio_show_parser.add_argument("--snapshot-id", help="Read this exact immutable snapshot")
    portfolio_subparsers.add_parser("recover", help="Confirm sources for one legacy snapshot in a local terminal")
    history = portfolio_subparsers.add_parser("history", help="Read the selected portfolio's historical balances as JSON")
    history.add_argument("--limit", type=int, default=180, help="Recent complete snapshots (1–2000, default 180)")
    attribution = portfolio_subparsers.add_parser("attribution", help="Reconcile investment results from an imported journal")
    attribution.add_argument("--version", required=True, help="Exact personal journal version")
    attribution.add_argument("--start", help="First included trading session (YYYY-MM-DD)")
    attribution.add_argument("--fx-csv", help="Translate journal returns using a UTF-8 native,target pair and date,rate rows")
    attribution.add_argument("--statement", help="Check UTF-8 statement totals and optional daily balances, holdings, trade groups, individual fills or dividend credits for every session. Fail on differences")
    attribution.add_argument("--end", help="Last included trading session (YYYY-MM-DD)")
    combine = portfolio_subparsers.add_parser("combine", help="Combine independent imported journals in one currency")
    combine.add_argument("--versions", nargs="+", required=True, help="Distinct journal versions from paper strategies")
    combine.add_argument("--currency", required=True, help="Reporting currency, e.g. USD")
    combine.add_argument("--anchor", help="Common opening close, excluded from returns")
    combine.add_argument("--through", help="Final common close, inclusive")
    combine.add_argument("--detail-date", help="Show account attribution for one session after the opening close")
    combine.add_argument("--fx-csv", help="Reporting units per foreign unit. Omit to obtain a dated template")
    accounts = portfolio_subparsers.add_parser("accounts", help="Compare separate broker, Paper and Shadow balances")
    accounts.add_argument("--snapshot-id", help="Pin the broker observation, keeping the latest simulation close")
    changes = portfolio_subparsers.add_parser("changes", help="Explain portfolio value changes between stored snapshots")
    from src.portfolio.fx import DISPLAY_RATE_CURRENCIES

    changes.add_argument("--currency", type=str.upper, choices=DISPLAY_RATE_CURRENCIES, default="USD")
    changes.add_argument("--snapshot-id", help="Ending observation (default: latest)")
    changes.add_argument("--baseline-id", help="Starting observation (default: previous complete)")
    portfolio_subparsers.add_parser("refresh", help="Read every enabled source now, store a new snapshot, and print it")
    import_parser = portfolio_subparsers.add_parser("import-extraetf", help="Import a local Investments CSV; never executes trades")
    import_parser.add_argument("file")
    import_parser.add_argument("--label", required=True)
    import_parser.add_argument("--expected-positions", required=True, type=int)
    import_parser.add_argument("--max-age-days", required=True, type=int)
    import_parser.add_argument("--select", action="store_true", help="Add this import to selected portfolio sources")
    review = portfolio_subparsers.add_parser("review", help="Read-only portfolio and execution diagnostics")
    request = review.add_mutually_exclusive_group(required=True)
    request.add_argument("--snapshot-id", help="Exact snapshot ID for risk coverage and account checks")
    request.add_argument("--file", help="JSON review document")
    request.add_argument("--example", action="store_true", help="Print a synthetic input to edit")
    request.add_argument("--sample", action="store_true", help="Run the offline example")
    rebalance_parser = portfolio_subparsers.add_parser("rebalance", help="Value-only proposal for a pinned snapshot")
    rebalance_parser.add_argument("--snapshot-id", required=True)
    rebalance_parser.add_argument("--targets", required=True, help="JSON file mapping canonical_id (or CASH) to target fraction")
    portfolio_subparsers.add_parser("sources", help="List local read-only connections and whether the portfolio uses them")
