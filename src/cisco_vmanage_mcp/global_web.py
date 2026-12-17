"""Global dashboard routes. A profile has no access to unscoped Canvas endpoints."""

from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import __version__
from .services.fabrics import Client, Deployment, EvidenceError, FabricConfig, Fleet
from .services.global_view import inspect_site, overview

ASSETS = Path(__file__).with_name("web_assets")


def borrowed_fleet(client: Client) -> Fleet:
    # The Canvas owns the client's lifetime, including replacement during setup.
    config = FabricConfig(id="default", host="single.invalid")
    profile = Deployment(tenant="local", operator="canvas", fabrics=(config,))
    return Fleet(profile, Path("."), lambda _: client)


async def dashboard(request: Request) -> FileResponse:
    return FileResponse(ASSETS / "global.html")


def global_routes(fleet: Fleet | None = None, demo: bool = False) -> list[Route]:
    def current(request: Request) -> Fleet | None:
        if fleet is not None:
            return fleet
        state = request.app.state
        client = state.active_client
        if client is None:
            return None
        if getattr(state, "dashboard_client", None) is not client:
            state.dashboard_fleet = borrowed_fleet(client)
            state.dashboard_client = client
        return state.dashboard_fleet

    async def inventory(request: Request) -> JSONResponse:
        active = current(request)
        if active is None:
            return JSONResponse({"error": "Complete Manager setup in Operations Canvas."}, 503)
        managers = await overview(active, request.query_params.get("refresh") == "1")
        return JSONResponse(
            {"version": __version__, "demo": demo, "canvas": fleet is None, "managers": managers}
        )

    async def detail(request: Request) -> JSONResponse:
        active = current(request)
        if active is None:
            return JSONResponse({"error": "Manager setup required."}, 503)
        params = request.query_params
        try:
            offset = int(params.get("offset", "0"))
        except ValueError:
            return JSONResponse({"error": "Invalid page."}, 400)
        try:
            return JSONResponse(
                await inspect_site(
                    active, params.get("manager", ""), params.get("site", ""), offset
                )
            )
        except EvidenceError:
            return JSONResponse({"error": "Site unavailable for this profile."}, 404)
        except Exception:
            return JSONResponse(
                {"error": "Cannot verify complete inventory. Refresh to retry."}, 503
            )

    return [
        Route("/global", dashboard),
        Route("/api/v1/global", inventory),
        Route("/api/v1/global/site", detail),
    ]


def profile_app(fleet: Fleet, demo: bool, middleware: list[Middleware]) -> Starlette:
    @asynccontextmanager
    async def lifespan(app: Starlette):
        try:
            yield
        finally:
            await fleet.close()

    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": request.url.path.rsplit("/", 1)[-1]})

    return Starlette(
        routes=[
            Route("/health/live", health),
            Route("/health/ready", health),
            Route("/", dashboard),
            *global_routes(fleet, demo),
            Mount("/assets", StaticFiles(directory=ASSETS), name="assets"),
        ],
        middleware=middleware,
        lifespan=lifespan,
    )
