"""Exercise the StickS3 HTTP client against the real server with a simulated screen."""

import asyncio
import json
from pathlib import Path
import secrets
import socket
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

import uvicorn

from physical_os.app import create_app
from physical_os.models import execute_input
from physical_os.storage import CAMERA, SCREEN, Settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from stick_protocol import ApiError, Device, Http


class Screen:
    def status(self, text):
        self.text, self.selected = text, None

    def show(self, text, choices):
        self.text, self.choices = text, choices

    def enable(self):
        if self.choices[0]["id"] == "approve":
            self.selected = "approve"

    def take_choice(self):
        selected, self.selected = self.selected, None
        return selected


async def wait_for(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.025)


async def exercise(listener, directory):
    token = secrets.token_urlsafe(32)
    devices = {
        name: {"token": secret, "simulated": True, "virtual": False, "capabilities": caps}
        for name, secret, caps in [("stick-01", token, SCREEN), ("sim-camera-01", secrets.token_urlsafe(32), [CAMERA]),
                                   ("sim-m5-01", secrets.token_urlsafe(32), [CAMERA])]
    }
    port = listener.getsockname()[1]
    settings = Settings(directory, "simulation", "127.0.0.1", port, secrets.token_urlsafe(32),
                        secrets.token_urlsafe(32), devices, 100, 750, 40, 20_000, 5000, 120_000, 2 * 1024 * 1024)
    app = create_app(settings)
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", proxy_headers=False))
    serving = asyncio.create_task(server.serve(sockets=[listener]))
    working = None
    try:
        await wait_for(lambda: server.started)
        runtime = app.state.runtime
        screen = Screen()
        http = Http(f"http://127.0.0.1:{port}", token)
        device = Device(http, screen, str(uuid4()), "stick-01", "SIMULATED StickS3 smoke test", simulated=True)

        async def drive_stick():
            while True:
                await device.tick()
                await asyncio.sleep(0.025)

        working = asyncio.create_task(drive_stick())
        await wait_for(lambda: device.session is not None)
        epoch = device.session["connection_epoch"]

        def execute(action, key, **arguments):
            return runtime.missions.execute(execute_input.validate_python(
                dict(action=action, idempotency_key=key, **arguments)
            ))

        mission = execute("mission.create", "create", mode="simulation", template_id="document_three_views",
                          fixture_id="three_faces_v1", goal_text="StickS3 host test")["mission_id"]

        def invoke(name, epoch, capability, key, arguments):
            return execute("capability.invoke", key, mission_id=mission, device_id=name,
                           connection_epoch=epoch, capability=capability, arguments=arguments)

        display = invoke("stick-01", epoch, "ui.display.v1", "notice", {"text": "Connect the camera"})
        await wait_for(lambda: runtime.operations.get(display["operation_id"])["state"] == "succeeded")
        assert screen.text == "Connect the camera"

        guidance = invoke("stick-01", epoch, "ui.prompt.v1", "guide", {
            "prompt": "Rotate the object", "choices": [{"id": "ok", "label": "OK"}],
        })
        await wait_for(lambda: runtime.operations.get(guidance["operation_id"])["state"] == "succeeded")
        assert screen.text == "Rotate the object"
        execute("interaction.cancel", "clear", mission_id=mission, interaction_id=guidance["interaction_id"],
                reason="Test clearing a prompt")
        await wait_for(lambda: screen.text == "Ready")
        clear, = runtime.store.rows("SELECT operation_id FROM operations WHERE capability='ui.clear.v1'")
        await wait_for(lambda: runtime.operations.get(clear["operation_id"])["state"] == "succeeded")
        assert runtime.operations.get(clear["operation_id"])["result"]["cleared"] is True

        camera = "sim-camera-01"
        camera_epoch = runtime.registry.device(camera)["connection_epoch"]
        for view in ("front", "side", "back"):
            (directory / f"{camera}.json").write_text(json.dumps({"online": True, "view": view}))
            operation = invoke(camera, camera_epoch, CAMERA, view, {"target_view": view})
            await wait_for(lambda: runtime.operations.get(operation["operation_id"])["state"] == "succeeded")
            assert runtime.operations.get(operation["operation_id"])["result"]["validation"]["accepted"]

        approval = execute("mission.request_approval", "approval", mission_id=mission, device_id="stick-01")
        await wait_for(lambda: runtime.missions.get(mission)["status"] == "completed")
        identifier = approval["interaction_id"]
        old_response = dict(device.session, interaction_id=identifier, display_operation_id=approval["operation_id"],
                            result_revision=2, choice_id="approve")
        try:
            await http.post(device.root + f"/interactions/{identifier}/response", old_response)
        except ApiError as error:
            assert error.code == "STALE_INTERACTION"
        else:
            raise AssertionError("The device submitted an obsolete result revision")

        working.cancel()
        await asyncio.gather(working, return_exceptions=True)
        working = None
        await wait_for(lambda: runtime.registry.device("stick-01")["status"] == "offline")
        working = asyncio.create_task(drive_stick())
        await wait_for(lambda: device.session is not None and device.session["connection_epoch"] == epoch + 1)
        print("StickS3 HTTP smoke passed with the real server")
    finally:
        if working:
            working.cancel()
            await asyncio.gather(working, return_exceptions=True)
        server.should_exit = True
        await asyncio.wait_for(serving, 5)


if __name__ == "__main__":
    with socket.create_server(("127.0.0.1", 0)) as listener, TemporaryDirectory(prefix="stick-smoke-") as directory:
        asyncio.run(exercise(listener, Path(directory)))
