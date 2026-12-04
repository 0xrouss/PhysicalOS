"""Serve the loopback operator display using the existing device protocol."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse


router = APIRouter()
ASSETS = Path(__file__).with_name("operator_assets")
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
                               "connect-src 'self'; frame-ancestors 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
}


@router.get("/")
async def display():
    return FileResponse(ASSETS / "index.html", media_type="text/html", headers=HEADERS)


@router.get("/operator.js")
async def script():
    return FileResponse(ASSETS / "operator.js", media_type="text/javascript", headers=HEADERS)
