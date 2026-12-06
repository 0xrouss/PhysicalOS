"""Operator dashboards at /dashboard/1 and /dashboard/2.

They read and act through the console's operator API. The one thing the console has no route for
is creating a `physical_when` rule by hand, so that lives here and runs the same rules service MCP uses.
"""

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from pydantic import ValidationError

from .operator_api import HEADERS
from .rules import WhenRequest
from .storage import Problem


router = APIRouter()
ASSETS = Path(__file__).with_name("operator_assets") / "dash"
VIEWS = ("1", "2")
FILES = {"core.js": "text/javascript", "dash.js": "text/javascript", "models.js": "text/javascript", "dash.css": "text/css",
         **{f"d{view}.css": "text/css" for view in VIEWS}}


@router.post("/api/operator/rules")
async def create_rule(body: dict, request: Request):
    """Create a rule from the dashboard form, as the operator; validation is the same as physical_when."""
    try:
        rule = WhenRequest.model_validate({**body, "action": "create"})
    except ValidationError as error:
        raise Problem("INVALID_ARGUMENT", "Choose a device, a condition and what to do", status=422) from error
    return request.app.state.runtime.rules.execute(rule, client="operator")


def _file(path: Path, media_type: str):
    async def serve():
        return FileResponse(path, media_type=media_type, headers=HEADERS)
    return serve


for _view in VIEWS:
    router.add_api_route(f"/dashboard/{_view}", _file(ASSETS / f"{_view}.html", "text/html"), methods=["GET"])
for _name, _type in FILES.items():
    router.add_api_route(f"/dash/{_name}", _file(ASSETS / _name, _type), methods=["GET"])
