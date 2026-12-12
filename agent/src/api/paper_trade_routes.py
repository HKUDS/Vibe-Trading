"""Account reads and authenticated, simulation-only paper mutations."""

import json
from subprocess import SubprocessError

from fastapi import Depends, FastAPI, HTTPException

from src.api.security import require_auth, require_settings_write_auth
from src.personal.service import PersonalAction, execute, strategies
from src.paper.service import PaperAction, read, write


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except KeyError as exc:
        raise HTTPException(404, "Unknown paper account or strategy version. Refresh the list.") from exc
    except (SubprocessError, OSError) as exc:
        raise HTTPException(422, "Strategy or market input unavailable") from exc
    except ValueError as exc:
        code = 409 if str(exc) in {"request_id_conflict", "retry_later"} else 422
        raise HTTPException(code, str(exc)) from exc


def register_paper_trade_routes(app: FastAPI):
    """Register account routes with separate read and write permissions.

    Args:
        app: API application.
    """

    @app.get("/api/personal-strategies", dependencies=[Depends(require_auth)])
    def personal_versions():
        return _call(strategies, preview=True)

    @app.post("/api/personal-strategies", dependencies=[Depends(require_settings_write_auth)])
    def personal_action(body: PersonalAction):
        return _call(execute, body)

    @app.get("/api/paper-strategy", dependencies=[Depends(require_auth)])
    def preview_strategy(run_id: str):
        from src.paper.strategy import load_run

        strategy = _call(load_run, run_id)
        return {
            "version": strategy.digest,
            "symbols": list(strategy.symbols.values()),
            "differences": strategy.differences,
        }

    @app.get("/api/paper-accounts", dependencies=[Depends(require_auth)])
    def list_accounts(include_hidden: bool = False, offset: int = 0, limit: int = 100):
        return _call(read, "list", include_hidden=include_hidden, offset=offset, limit=limit)

    @app.post("/api/paper-accounts", dependencies=[Depends(require_settings_write_auth)])
    def apply_action(body: PaperAction):
        return _call(write, body)

    @app.get("/api/paper-accounts/{account_id}", dependencies=[Depends(require_auth)])
    def get_account(account_id: str):
        return _call(read, "show", account_id)

    @app.get("/api/paper-accounts/{account_id}/history", dependencies=[Depends(require_auth)])
    def account_history(account_id: str, offset: int = 0, limit: int = 100):
        return _call(read, "history", account_id, offset=offset, limit=limit)

    @app.post("/api/paper-trade/step", dependencies=[Depends(require_settings_write_auth)])
    def pure_step(body: dict):
        from src.tools.paper_trade.tool import run_paper_trade_step

        return json.loads(run_paper_trade_step(body))
