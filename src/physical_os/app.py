"""Single-worker ASGI composition for the agent, operator and devices."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import console, dashboard, device_api, operator_api, voice_api
from .console import ConsoleState
from .mcp_server import build_mcp
from .missions import Missions
from .operations import Operations
from .preview import Previews
from .registry import Registry
from .rules import Rules
from .storage import Problem, Settings, Storage
from .voice_api import VoiceInbox


@dataclass
class Runtime:
    settings: Settings
    store: Storage
    registry: Registry
    operations: Operations
    missions: Missions
    rules: Rules
    console: ConsoleState = field(default_factory=ConsoleState)
    voice_inbox: VoiceInbox = field(default_factory=VoiceInbox)
    previews: Previews = field(default_factory=Previews)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.load()
    mcp = build_mcp(lambda: app.state.runtime)
    transport = mcp.streamable_http_app(json_response=True)

    @asynccontextmanager
    async def lifespan(app):
        store = Storage(settings.data_dir)
        registry = Registry(store, settings)
        operations = Operations(store, registry, settings)
        missions = Missions(store, registry, operations, settings)
        rules = Rules(missions)
        app.state.runtime = Runtime(settings, store, registry, operations, missions, rules)
        missions.recover()
        async def maintain():
            while True:
                registry.expire()
                operations.expire()
                missions.expire()
                rules.tick()
                await asyncio.sleep(min(0.25, settings.offline_ms / 1000))
        tasks = []
        try:
            async with mcp.session_manager.run():
                tasks.append(asyncio.create_task(maintain()))
                if settings.profile == "simulation":
                    tasks.extend(asyncio.create_task(device_api.serve_simulator(app, key)) for key in device_api.SIMULATORS)
                try:
                    yield
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            await rules.shutdown()
            await operations.describer.shutdown()
            store.db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(Problem)
    async def domain_error(request, exc):
        return JSONResponse(exc.response(), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return JSONResponse(Problem("INVALID_ARGUMENT", "Invalid request fields").response(), status_code=422)

    @app.middleware("http")
    async def access(request: Request, call_next):
        path = request.url.path
        if path == "/healthz" or path.startswith("/v1/devices/"):
            return await call_next(request)
        if not device_api.loopback(request):
            return JSONResponse(Problem("UNAUTHORIZED", "Local connection required").response(), status_code=403)
        token = settings.mcp_token if path.rstrip("/") == "/mcp" else settings.operator_token if path.startswith("/api/operator/") else None
        if token and not device_api.authorized(request, token):
            return JSONResponse(Problem("UNAUTHORIZED", "Role credential required").response(), status_code=401)
        return await call_next(request)

    @app.get("/healthz")
    async def health():
        return {"ok": True, "schema_version": 1}

    app.include_router(device_api.router)
    app.include_router(console.router)
    app.include_router(operator_api.router)
    app.include_router(dashboard.router)
    app.include_router(voice_api.router)
    app.include_router(voice_api.inputs)
    app.mount("/", transport)
    return app
