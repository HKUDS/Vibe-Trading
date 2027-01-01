"""Independent route factories for immediate or on-demand registration."""

from fastapi import FastAPI

from src.api.security import require_auth, require_settings_write_auth


def _register_settings_routes(app: FastAPI) -> None:
    from src.api.settings_routes import register_settings_routes

    register_settings_routes(app)


def _register_history_routes(app: FastAPI) -> None:
    from src.data_gateway.history_api import register_history_routes

    register_history_routes(app, require_auth)


def _register_goal_routes(app: FastAPI) -> None:
    from src.api._compat import _api_host
    from src.api.goal_routes import register_goal_routes

    register_goal_routes(app, _api_host())


def _register_workspace_routes(app: FastAPI) -> None:
    """Attach authoring, project and account APIs without loading analysis engines."""
    from src.api.project_routes import register_project_routes
    register_project_routes(app, require_auth, require_settings_write_auth)
    from src.api.desk_routes import register_desk_routes
    register_desk_routes(app)
    from src.api.connection_routes import register_connection_routes
    register_connection_routes(app)
    from src.api.portfolio_routes import register_portfolio_routes
    register_portfolio_routes(app)


def _register_market_routes(app: FastAPI) -> None:
    """Keep homepage market reads independent of the research and order APIs."""
    from src.api.market_routes import router as market_router
    app.include_router(market_router)


def _register_auxiliary_routes(app: FastAPI) -> None:
    """Build HTTP endpoints only. Scheduler and channel lifecycle stays eager."""
    from src.api.attribution_routes import register_attribution_routes
    from src.api.channels_config_routes import register_channels_config_routes
    from src.api.channels_routes import register_channels_routes
    from src.api.runs_routes import register_runs_routes
    from src.api.scheduled_routes import register_scheduled_routes
    from src.api.uploads_routes import register_uploads_routes

    register_runs_routes(app)
    register_attribution_routes(app)
    register_uploads_routes(app)
    register_channels_routes(app)
    register_channels_config_routes(app)
    register_scheduled_routes(app)
