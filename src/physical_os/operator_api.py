"""Serve the loopback operator console. Data comes later through authorized fetches."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse


router = APIRouter()
ASSETS = Path(__file__).with_name("operator_assets")
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' blob:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
}
FILES = {"operator.js": "text/javascript", "console.js": "text/javascript", "arm.js": "text/javascript",
         "console.css": "text/css", "fonts/inter.woff2": "font/woff2", "fonts/jetbrains-mono.woff2": "font/woff2"}


@router.get("/")
async def display():
    return FileResponse(ASSETS / "index.html", media_type="text/html", headers=HEADERS)


def _asset(name: str):
    async def serve():
        return FileResponse(ASSETS / name, media_type=FILES[name], headers=HEADERS)
    return serve


for _name in FILES:
    router.add_api_route(f"/{_name}", _asset(_name), methods=["GET"])
