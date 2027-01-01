"""Build numerical API routes outside the desktop chat startup path."""

import asyncio
import re
from collections.abc import Callable

from fastapi import FastAPI
from starlette.types import ASGIApp, Receive, Scope, Send

# Only already registered paths may skip loading. Unknown paths and the
# authenticated OpenAPI endpoint always see the complete router.
_CHAT_PATHS = frozenset({
    "/_desktop/ready", "/_desktop/prepare-chat", "/system/exit-status", "/system/shutdown", "/api/system/llm-readiness", "/live", "/live/status",
    "/sessions", "/api/sessions/search", "/auth/sse-ticket", "/data/bars",
    "/api/system/update",
    "/live/halt", "/live/runner/stop",
})


_SETTINGS = frozenset({"/api/setup/status", "/settings/llm", "/settings/llm/models", "/settings/data-sources"})
_GOAL = re.compile(r"/sessions/[^/]+/goal(?:/|$)")
_WORKSPACE = ("/api/projects", "/api/desk", "/api/connections", "/api/portfolio")


class _Group:
    """Publish one complete route group before dispatch, after host validation."""

    def __init__(self, host: FastAPI, register: Callable[[FastAPI], None]):
        self.host = host
        self.register = register
        self.ready = False
        self.lock = asyncio.Lock()

    def _build(self):
        # Never mutate the serving router from a worker, even if an import fails.
        staged = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        staged.dependency_overrides = self.host.dependency_overrides
        self.register(staged)
        return staged.routes

    async def ensure(self) -> None:
        if self.ready:
            return
        async with self.lock:
            if not self.ready:
                routes = await asyncio.to_thread(self._build)
                # A static SPA mount may already be last. Insert before it.
                self.host.router.routes[0:0] = routes
                self.host.openapi_schema = None
                self.ready = True


class DeferredRoutes:
    """Route workspace and market requests independently of chat startup."""

    def __init__(self, app: ASGIApp, host: FastAPI, register: Callable[[FastAPI], None],
                 settings: Callable[[FastAPI], None], history: Callable[[FastAPI], None],
                 goals: Callable[[FastAPI], None], workspace: Callable[[FastAPI], None], market: Callable[[FastAPI], None]):
        self.app = app
        self.settings = _Group(host, settings)
        self.history = _Group(host, history)
        self.goals = _Group(host, goals)
        self.analysis = _Group(host, register)
        self.market = _Group(host, market)
        self.workspace = _Group(host, workspace)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in {"http", "websocket"}:
            path = scope["path"]
            if path.rstrip("/") in _SETTINGS:
                await self.settings.ensure()
            elif path.startswith("/data/history/"):
                await self.history.ensure()
            elif _GOAL.match(path):
                await self.goals.ensure()
            elif path not in _CHAT_PATHS and not path.startswith("/sessions/"):
                if any(path == prefix or path.startswith(prefix + "/") for prefix in _WORKSPACE):
                    await self.workspace.ensure()
                elif path.startswith("/api/market/"):
                    await self.market.ensure()
                else:
                    await asyncio.gather(self.analysis.ensure(), self.workspace.ensure(), self.market.ensure(),
                                         self.settings.ensure(), self.history.ensure(), self.goals.ensure())
        await self.app(scope, receive, send)
