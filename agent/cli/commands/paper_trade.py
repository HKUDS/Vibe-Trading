"""Forward-only paper accounts and local matching."""

import json
from pathlib import Path
from subprocess import SubprocessError
from uuid import uuid4


def _movements(text):
    from src.personal.settlement import journal_json

    return journal_json(text)


def add_parser(subparsers):
    """Register paper commands.

    Args:
        subparsers: Parent parser registry.
    """
    parser = subparsers.add_parser("paper", help="Simulated accounts and strategy execution")
    commands = parser.add_subparsers(dest="paper_command", required=True)
    preview = commands.add_parser("preview", help="Check a saved strategy without opening or advancing an account")
    preview.add_argument("--strategy-ref", required=True, help="Saved run ID or authorized run directory")
    preview.add_argument("--report-sha256", help="Require the exact saved run-card digest")
    create = commands.add_parser("create", help="Open a simulated account with optional backtest strategy")
    create.add_argument("--label", required=True)
    create.add_argument("--base-currency", required=True, choices=["USD", "HKD", "CNY"])
    create.add_argument("--cash")
    create.add_argument("--interval", choices=["1D", "5m"])
    create.add_argument("--positions", type=json.loads, help="JSON array of opening positions")
    create.add_argument("--snapshot", type=json.loads, help="JSON object containing cash and positions")
    create.add_argument("--report-sha256", help="Require this exact local report and strategy files")
    create.add_argument("--strategy-ref", help="Backtest run directory")
    create.add_argument("--request-id")
    create.add_argument("--manual", dest="automatic", action="store_false", help="Disable automatic settlement")
    for name in ("list", "show", "history", "settle", "order", "cancel", "attach", "detach", "hide"):
        cmd = commands.add_parser(name)
        if name == "list":
            cmd.add_argument("--include-hidden", action="store_true")
        else:
            cmd.add_argument("account_id")
        if name in ("list", "history"):
            cmd.add_argument("--offset", type=int, default=0)
            cmd.add_argument("--limit", type=int, default=100)
        if name in ("order", "attach", "detach"):
            cmd.add_argument("--request-id")
        if name == "attach":
            cmd.add_argument("--report-sha256", help="Require this exact local report and strategy files")
            cmd.add_argument("--strategy-ref", required=True)
        elif name == "order":
            cmd.add_argument("--symbol", required=True)
            cmd.add_argument("--side", choices=["buy", "sell"], required=True)
            cmd.add_argument("--qty", type=int, required=True)
            cmd.add_argument("--limit-price")
            cmd.add_argument("--lot-size", type=int)
        elif name == "cancel":
            cmd.add_argument("--order-id", required=True)
        elif name == "hide":
            cmd.add_argument("--unhide", action="store_true")
    fx = commands.add_parser("fx", help="Queue a simulated currency conversion")
    fx.add_argument("account_id")
    for arg in ("--from-ccy", "--to-ccy"):
        fx.add_argument(arg, required=True, choices=["CNY", "USD", "HKD"])
    fx.add_argument("--cash", required=True)
    fx.add_argument("--request-id")
    combined = commands.add_parser("combine", help="Compare independently funded shadows in one currency")
    combined.add_argument("--account-ids", nargs="+", required=True)
    combined.add_argument("--base-currency", required=True, choices=["CNY", "USD", "HKD"])
    commands.add_parser("daily", help="Settle due local accounts and review persistent exceptions")
    commands.add_parser("strategies", help="List local personal strategy versions")
    for name in ("import", "backtest", "review", "track", "switch", "stop", "compare"):
        cmd = commands.add_parser(name)
        if name in ("switch", "stop", "compare"):
            cmd.add_argument("account_id")
        else:
            cmd.add_argument("--source-id", required=name != "import")
        if name not in ("import", "stop", "compare"):
            cmd.add_argument("--version", required=True)
        if name in ("import", "backtest"):
            cmd.add_argument("--hk-lot-sizes", type=json.loads)
        if name == "import":
            cmd.add_argument("--journal-path", required=True, help="Single-market export. For foreign amounts supply currency and fx_CODE per row in market units per foreign unit.")
            cmd.add_argument("--through", required=True)
            cmd.add_argument("--cash", required=True)
            cmd.add_argument("--flows", type=_movements, help="Signed opening cash by session date, at most two decimal places.")
            cmd.add_argument("--transfers", type=_movements)
            cmd.add_argument("--reconcile-from")
            cmd.add_argument("--initial", type=json.loads)
        if name == "backtest":
            cmd.add_argument("--target", nargs="+")
            cmd.add_argument("--cash")
            cmd.add_argument("--robustness", action="store_true")
        if name == "track":
            cmd.add_argument("--automatic", action="store_true", default=None,
                             help="Enable automatic settlement on creation (default off)")
            cmd.add_argument("--snapshot-id")
            cmd.add_argument("--portfolio-source", help="Live connector source with settled cash. Pair with --snapshot-id and reuse both values on retries.")
            cmd.add_argument("--label", required=True)
            cmd.add_argument("--request-id")
    commands.add_parser("simulate", help="Match a snapshot without saving it").add_argument("payload")
    commands.add_parser("reconcile", help="Audit an initial account_state and simulation result").add_argument("payload")


def dispatch(args):
    """Execute a paper command.

    Args:
        args: Parsed CLI arguments.

    Returns:
        Nonzero for a failed operation.
    """
    from src.paper.service import PaperAction, read, write

    action = args.paper_command
    try:
        from src.personal.service import PersonalAction, execute, strategies

        if action == "preview":
            from src.tools.paper_account_tool import PaperAccountTool

            fields = {k: v for k, v in vars(args).items() if k in {"strategy_ref", "report_sha256"} and v is not None}
            result = json.loads(PaperAccountTool().execute(action="preview", **fields))
        elif action == "daily":
            from src.paper.daily import run_daily

            result = run_daily()
        elif action == "strategies":
            result = strategies()
        elif action == "compare":
            result = read("show", args.account_id)["comparison"]
        elif action in PersonalAction.model_fields["action"].annotation.__args__:
            params = {
                k: v for k, v in vars(args).items() if k in PersonalAction.model_fields and v is not None
            }
            if action == "track":
                params.setdefault("request_id", uuid4().hex)
            result = execute(PersonalAction(action=action, **params), timeout=None)
        elif action in ("simulate", "reconcile"):
            payload = json.loads(Path(args.payload).read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object")
            params = {"simulation": payload} if action == "simulate" else payload
            result = write(PaperAction.model_validate({**params, "action": action}), timeout=None)
        elif action in ("list", "history", "show"):
            result = read(
                action,
                getattr(args, "account_id", None),
                include_hidden=getattr(args, "include_hidden", False),
                offset=getattr(args, "offset", 0),
                limit=getattr(args, "limit", 100),
            )
        else:
            params = {k: v for k, v in vars(args).items() if k in PaperAction.model_fields and v is not None}
            if action in ("create", "order", "attach", "detach", "fx"):
                params.setdefault("request_id", uuid4().hex)
            if action == "hide":
                params["hidden"] = not args.unhide
            result = write(PaperAction(action=action, **params), timeout=None)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(isinstance(result, dict) and ("code" in result or result.get("status") in ("rejected", "error")))
    except (ValueError, KeyError, SubprocessError, OSError) as exc:
        print(json.dumps({"error": str(exc) if not isinstance(exc, SubprocessError) else "Strategy failed"}))
        return 1
