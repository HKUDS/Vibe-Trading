"""CLI portfolio commands and their helpers."""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP, localcontext

from cli.commands import common
from cli.commands import connectors

def _portfolio_service(service: common.Any | None = None) -> common.Any:
    """Return the injected portfolio service, or build the default one."""
    if service is not None:
        return service
    from src.portfolio.service import PortfolioService

    return PortfolioService()


def _money(value, digits=2):
    """Match the Web currency formatter on half-cent and negative ties."""
    with localcontext() as context:
        context.rounding = ROUND_HALF_UP
        return f"{Decimal(str(value)):,.{digits}f}"


def _print_portfolio_snapshot(snapshot: dict[str, common.Any]) -> None:
    """Render one portfolio snapshot: totals, per-source accounts, holdings, warnings."""
    from src.portfolio.changes import unavailable_currencies
    from src.portfolio.compatibility import partial_valuation_basis, valuation_scope

    summary = valuation_scope(snapshot.get("accounts") or [])
    environments = " + ".join(summary["environments"]) or "—"
    totals = snapshot.get("totals") or {}
    usd = float(totals.get("usd") or 0.0)
    unavailable = unavailable_currencies(snapshot)
    cny = "—" if "CNY" in unavailable or totals.get("cny") is None else _money(totals["cny"], 0)
    state = "[green]complete[/green]" if snapshot.get("complete") else "[yellow]INCOMPLETE[/yellow]"
    common.console.print(
        f"Snapshot [cyan]{common.rich_escape(str(snapshot.get('created_at') or '?'))}[/cyan] · {state} · "
        f"{common.rich_escape(environments)} · total [bold]{_money(usd)} USD[/bold] / {cny} CNY"
    )

    currency = snapshot.get("display_currency")
    if currency and currency not in {"USD", "CNY"} and totals.get("display") is not None:
        amount = "—" if currency in unavailable else _money(totals["display"])
        common.console.print(f"Display total  {amount} {common.rich_escape(currency)}")
    if unavailable:
        common.console.print(f"[yellow]Cannot verify {', '.join(unavailable)} rates. Refresh the portfolio.[/yellow]")

    if summary["includes_test_data"]:
        common.console.print("[yellow]Includes test data. Check data sources before relying on these balances.[/yellow]")
    accounts = common.Table(title="Sources", box=common.box.SIMPLE_HEAVY, show_lines=False)
    accounts.add_column("Source")
    accounts.add_column("Connector")
    accounts.add_column("Environment")
    accounts.add_column("Status", justify="center")
    accounts.add_column("Total USD", justify="right")
    accounts.add_column("Last success")
    for row in snapshot.get("accounts") or []:
        ok = row.get("status") == "ok"
        total = row.get("total_usd")
        basis = partial_valuation_basis(row.get("broker", ""), row.get("include_cash", True))
        scope = {"holdings_only": "holdings only", "cash_excluded": "excludes cash"}.get(basis)
        accounts.add_row(
            common.rich_escape(str(row.get("label") or row.get("source_id") or "?")),
            common.rich_escape(str(row.get("broker") or "")),
            common.rich_escape(str(row.get("environment") or "unknown")),
            (f"[yellow]{scope}[/yellow]" if scope else "[green]ok[/green]") if ok else f"[red]{common.rich_escape(str(row.get('status')))}[/red]",
            _money(total) if total is not None else "[dim]excluded[/dim]",
            common.rich_escape(str(row.get("last_success_at") or "never")),
        )
    common.console.print(accounts)
    for row in snapshot.get("accounts", []):
        if row.get("status") == "ok" and row.get("balance_details"):
            common.console.print(common.rich_escape(str(row.get("label") or row.get("broker") or "")))
            connectors._print_balance_details(row["balance_details"])
        if row.get("import_metadata"):
            meta = row["import_metadata"]
            common.console.print(f"extraETF file mtime: {common.rich_escape(meta['source_mtime'])}; expires: {common.rich_escape(meta['expires_at'])}; holdings only, no cash")

    holdings = common.Table(title="Holdings (combined across sources)", box=common.box.SIMPLE_HEAVY, show_lines=False)
    holdings.add_column("Symbol")
    holdings.add_column("Type")
    holdings.add_column("Value USD", justify="right")
    holdings.add_column("Weight", justify="right")
    holdings.add_column("Unrealized P/L USD", justify="right")
    holdings.add_column("Sources")
    combined = snapshot.get("combined_holdings") or []
    if any(row.get("priced") is False or row.get("unrealized_pnl_usd") is None
           for row in snapshot.get("positions", [])):
        # Older pinned snapshots could sum partial values and gains.
        from src.portfolio.service import PortfolioService

        combined = PortfolioService._combine_holdings(snapshot["positions"])
    for row in combined[:common._PORTFOLIO_CLI_MAX_HOLDINGS]:
        value = float(row.get("market_value_usd") or 0.0)
        incomplete = row.get("valuation_incomplete") or row.get("nav_missing")
        pnl = None if incomplete else row.get("unrealized_pnl_usd")
        holdings.add_row(
            common.rich_escape(str(row.get("canonical_id") or row.get("symbol") or "?")),
            common.rich_escape(str(row.get("asset_type") or "")),
            "—" if incomplete else _money(value),
            f"{(value / usd * 100):.1f}%" if usd > 0 and not incomplete else "—",
            _money(pnl) if pnl is not None else "—",
            common.rich_escape(", ".join(str(item) for item in (row.get("sources") or row.get("brokers") or []))),
        )
    common.console.print(holdings)
    contracts = [p for p in snapshot.get("positions", []) if p.get("asset_type") == "contract"]
    if contracts:
        table = common.Table(title="Contract exposure · excluded from asset totals", box=common.box.SIMPLE_HEAVY)
        table.add_column("Account")
        table.add_column("Symbol")
        table.add_column("Signed exposure USD", justify="right")
        for position in contracts:
            exposure = position.get("contract_exposure_usd")
            table.add_row(common.rich_escape(str(position.get("source_label") or position["broker"])),
                          common.rich_escape(position["symbol"]), _money(exposure) if exposure is not None else "—")
        common.console.print(table)
    if any(row.get("valuation_incomplete") and row.get("asset_type") != "contract" for row in combined):
        common.console.print("[yellow]Missing quotes. Combined values, weights and P/L are unavailable for affected holdings.[/yellow]")
    for row in combined:
        if "nav_as_of" in row:
            dates = ", ".join(row["nav_as_of"]) or "unavailable"
            common.console.print(common.rich_escape(f"{row['symbol']} · NAV as of {dates}"))
    for warning in snapshot.get("warnings") or []:
        common.console.print(f"[yellow]![/yellow] {common.rich_escape(str(warning))}")


def cmd_portfolio_show(service: common.Any | None = None, snapshot_id: str | None = None) -> int:
    """Print the latest snapshot or one exact stored observation.

    Args:
        service: Optional portfolio service. Omit to use the default service.
        snapshot_id: Exact stored snapshot ID, or None to read the latest snapshot.

    Returns:
        Success after printing a snapshot or reporting that no latest snapshot exists. Failure if an
        explicitly requested snapshot is unavailable.
    """
    instance = _portfolio_service(service)
    snapshot = instance.latest() if snapshot_id is None else instance.snapshot_by_id(snapshot_id)
    if snapshot is None:
        if snapshot_id is not None:
            common.console.print("[red]The requested portfolio snapshot is unavailable.[/red]")
            return common.EXIT_RUN_FAILED
        common.console.print(
            "[dim]No portfolio snapshot yet. Select sources on the Web UI Portfolio page "
            "(or `vibe-trading portfolio sources`), then run `vibe-trading portfolio refresh`.[/dim]"
        )
        return common.EXIT_SUCCESS
    _print_portfolio_snapshot(snapshot)
    return common.EXIT_SUCCESS


def cmd_portfolio_refresh(service: common.Any | None = None) -> int:
    """Read every enabled source now, store a new snapshot, and print it.

    Args:
        service: Optional portfolio service. Omit to use the default service.

    Returns:
        EXIT_SUCCESS for a complete snapshot, or EXIT_RUN_FAILED if refresh fails or the snapshot is
        incomplete.
    """
    try:
        snapshot = _portfolio_service(service).refresh()
    except RuntimeError as exc:
        common.console.print(f"[red]{common.rich_escape(str(exc))}[/red]")
        return common.EXIT_RUN_FAILED
    _print_portfolio_snapshot(snapshot)
    return common.EXIT_SUCCESS if snapshot.get("complete") else common.EXIT_RUN_FAILED


def cmd_portfolio_sources(service: common.Any | None = None) -> int:
    """List the local read-only connections and whether the portfolio uses them.

    Args:
        service: Optional portfolio service. Omit to use the default service.

    Returns:
        Success exit code after displaying the source list, including when it is empty.
    """
    rows = _portfolio_service(service).sources()
    table = common.Table(title="Portfolio sources", box=common.box.SIMPLE_HEAVY, show_lines=False)
    table.add_column("Selected", justify="center", width=8)
    table.add_column("Connection")
    table.add_column("Connector")
    table.add_column("Env")
    table.add_column("Transport")
    table.add_column("Credentials", justify="center")
    for row in rows:
        connection_cell = (
            f"[cyan]{common.rich_escape(str(row.get('connection_id') or row.get('id')))}[/cyan]"
            f"\n[dim]{common.rich_escape(str(row.get('label') or ''))}[/dim]"
        )
        if (row.get("portfolio_compatibility") or {}).get("level") == "experimental":
            connection_cell += "\n[yellow]experimental[/yellow]"
        if row.get("margin_limits_only"):
            connection_cell += "\n[yellow]disabled · margin limits only[/yellow]"
        account_ref = str(row.get("account_ref") or "")
        if account_ref:
            connection_cell += f"\n[dim]account ····{common.rich_escape(account_ref[-4:])}[/dim]"
        elif row.get("account_selection_required"):
            connection_cell += "\n[yellow]no account selected[/yellow]"
        table.add_row(
            "[green]*[/green]" if row.get("selected") else "",
            connection_cell,
            common.rich_escape(str(row.get("connector") or "")),
            common.rich_escape(str(row.get("environment") or "")),
            common.rich_escape(str(row.get("transport") or "")),
            "[dim]configured[/dim]" if row.get("credentials_configured") else "[dim]-[/dim]",
        )
    common.console.print(table)
    if not rows:
        common.console.print("[dim]No local connections yet. Create one on the Web UI Portfolio page (Manage accounts → Connection center).[/dim]")
    return common.EXIT_SUCCESS


def _recover_portfolio_snapshot() -> int:
    """Confirm an original source mapping from a local interactive terminal."""
    if not common.sys.stdin.isatty() or not common.sys.stdout.isatty():
        common.console.print("Snapshot recovery requires an interactive terminal.")
        return common.EXIT_USAGE_ERROR
    service = _portfolio_service()

    def confirm(created_at, sources):
        common.console.print(f"Observation {created_at}", markup=False)
        for key, profile, original, current in sources:
            common.console.print(f"{key} ({profile})  {original!r} -> {current!r}", markup=False)
        return common.Confirm.ask(
            "The original account identities cannot be fully verified. Have you independently verified that "
            "every current source is the same account and want to make this snapshot available to portfolio readers?",
            default=False,
        )

    try:
        found = False
        for key, observed in service.recovery_candidates():
            found = True
            common.console.print(f"{observed}  {key}", markup=False)
        if not found:
            common.console.print("No legacy snapshots for this valuation version.")
            return common.EXIT_SUCCESS
        key = common.Prompt.ask("Snapshot ID to recover").strip()
        restored = service.recover_legacy(key, confirm)
    except (EOFError, KeyboardInterrupt):
        return common.EXIT_RUN_FAILED
    except (ValueError, OSError) as exc:
        common.console.print(str(exc), markup=False)
        return common.EXIT_RUN_FAILED
    common.console.print("Snapshot recovered." if restored else "No changes made.")
    return common.EXIT_SUCCESS


def _dispatch_portfolio(args: common.argparse.Namespace) -> int:
    """Route ``vibe-trading portfolio <subcommand>``; bare ``portfolio`` shows."""
    from src.portfolio.config import InvalidPortfolioScope
    from src.trading.connections import DuplicateConnectionId

    try:
        return _run_portfolio(args)
    except (DuplicateConnectionId, InvalidPortfolioScope) as exc:
        common.console.print(f"[red]{common.rich_escape(str(exc))}[/red]")
        return common.EXIT_RUN_FAILED


def _run_portfolio(args: common.argparse.Namespace) -> int:
    sub = getattr(args, "portfolio_command", None) or "show"
    if sub == "recover":
        return _recover_portfolio_snapshot()
    if sub == "show":
        return cmd_portfolio_show(snapshot_id=getattr(args, "snapshot_id", None))
    if sub in {"attribution", "combine"}:
        from src.portfolio.attribution import journal_attribution

        from src.portfolio.statement import MAX_CHARS

        uploads = {}
        for option, field in (("statement", "statement_csv"), ("fx_csv", "fx_csv")):
            path = getattr(args, option, None)
            if path is not None:
                try:
                    with open(path, encoding="utf-8-sig") as stream:
                        uploads[field] = stream.read(MAX_CHARS + 1)
                except (OSError, UnicodeError):
                    common.console.print(f"Cannot read {option}. Choose a readable UTF-8 CSV file.")
                    return common.EXIT_RUN_FAILED
        try:
            if sub == "combine":
                from src.portfolio.combined import combined_attribution

                report = combined_attribution(args.versions, args.currency, anchor=args.anchor,
                                              through=args.through, detail_date=args.detail_date, **uploads)
            else:
                report = journal_attribution(args.version, args.start, args.end, **uploads)
        except ValueError as exc:
            common.console.print(str(exc), markup=False)
            return common.EXIT_RUN_FAILED
        common.console.print_json(data=report)
        if "statement_csv" in uploads and not report["statement"]["matched"]:
            return common.EXIT_RUN_FAILED
        return common.EXIT_SUCCESS
    if sub == "history":
        if not 1 <= args.limit <= 2000:
            common.console.print("Use --limit from 1 to 2000.")
            return common.EXIT_RUN_FAILED
        common.console.print_json(data={"status": "ok", "history": _portfolio_service().history(args.limit)})
        return common.EXIT_SUCCESS
    if sub == "accounts":
        try:
            overview = _portfolio_service().accounts(args.snapshot_id)
        except ValueError as exc:
            common.console.print(str(exc))
            return common.EXIT_RUN_FAILED
        common.console.print_json(data=overview)
        return common.EXIT_SUCCESS if overview["paper_status"] == "ok" else common.EXIT_RUN_FAILED
    if sub == "changes":
        report = _portfolio_service().changes(args.snapshot_id, args.baseline_id, currency=getattr(args, "currency", "USD"))
        common.console.print_json(data=report)
        return common.EXIT_SUCCESS if report["status"] == "ok" else common.EXIT_RUN_FAILED
    if sub == "refresh":
        return cmd_portfolio_refresh()
    if sub == "sources":
        return cmd_portfolio_sources()
    if sub == "import-extraetf":
        from datetime import datetime, timezone
        from src.portfolio.imports import MAX_IMPORT_BYTES
        try:
            path = common.Path(args.file).expanduser()
            with path.open("rb") as handle:
                data = handle.read(MAX_IMPORT_BYTES + 1)
                modified = common.os.fstat(handle.fileno()).st_mtime
            if len(data) > MAX_IMPORT_BYTES:
                raise ValueError("extraETF export exceeds the 4 MiB import limit")
            instance = _portfolio_service()
            imported = instance.settings_store.import_store.create(
                csv_text=data.decode("utf-8-sig"), label=args.label,
                source_mtime=datetime.fromtimestamp(modified, timezone.utc).isoformat(),
                expected_positions=args.expected_positions, max_age_days=args.max_age_days,
            )
            if args.select:
                settings = instance.settings()
                settings["sources"].append({"connection_id": imported["id"], "source_kind": "extraetf",
                                            "label": imported["label"], "include_cash": False})
                instance.save_settings(settings)
            common.console.print_json(data=imported)
            return 0
        except (ValueError, OSError) as exc:
            common.console.print(f"[red]{common.rich_escape(str(exc))}[/red]")
            return 1
    if sub == "review":
        from src.portfolio.review import example

        try:
            payload = example() if args.sample else {"snapshot_id": args.snapshot_id}
            if args.file:
                payload = common.json.loads(common.Path(args.file).read_text(encoding="utf-8"))
            result = example() if args.example else _portfolio_service().review(payload)
            print(common.json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
            return 0
        except (ValueError, OSError) as exc:
            common.console.print(f"[red]{common.rich_escape(str(exc))}[/red]")
            return 1
    if sub == "rebalance":
        try:
            target = common.json.loads(common.Path(args.targets).read_text())
            common.console.print_json(data=_portfolio_service().rebalance(args.snapshot_id, target))
            return 0
        except (ValueError, OSError) as exc:
            common.console.print(f"[red]{common.rich_escape(str(exc))}[/red]")
            return 1
    common.console.print(f"[red]Unknown portfolio subcommand: {sub}[/red]")
    return common.EXIT_USAGE_ERROR
