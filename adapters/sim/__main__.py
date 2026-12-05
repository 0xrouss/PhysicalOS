"""Run the real Physical OS server with interactive, simulated hardware."""

import argparse
import asyncio
from contextlib import nullcontext
import json
import os
from pathlib import Path
import secrets
import signal
import sys
import tempfile
from time import monotonic
from uuid import uuid4
import webbrowser

import httpx
import uvicorn

from physical_os.app import create_app
from physical_os.device_api import SIMULATORS
from physical_os.markers import render_view_image
from physical_os.missions import fixture_for
from physical_os.models import DETECT, INFERENCE, OCR, PREVIEW, Registration
from physical_os.storage import CAMERA, SCREEN, Settings, port_in_use


ARM_ID = "rebot-arm-01"


def sdk_paths():
    """REBOT_SDK_* when set, otherwise the location `python -m adapters.seeed_arm.sdk_setup` installs to."""
    from adapters.seeed_arm.sdk_setup import HOME

    root = os.environ.get("REBOT_SDK_ROOT") or str(HOME / "reBotArm_control_py")
    python = os.environ.get("REBOT_SDK_PYTHON") or str(HOME / "rebot-sdk-venv" / "bin" / "python")
    if not Path(root).is_dir() or not Path(python).is_file():
        return None
    return root, python


def arm_actuator():
    """The seeed_arm kinematic follower (Pinocchio + official DM URDF), or None with the reason."""
    paths = sdk_paths()
    if paths is None:
        return None, "Seeed SDK not found; run `uv run python -m adapters.seeed_arm.sdk_setup`"
    try:
        from adapters.seeed_arm.simulation import SimulatedMotion
        return SimulatedMotion(*paths), None
    except (ImportError, OSError, ValueError) as error:
        return None, f"Seeed DM simulator unavailable: {error}"


DEVICES = {"pinecone-01": (CAMERA, PREVIEW, *INFERENCE), "pinecone-02": (CAMERA, PREVIEW, *INFERENCE), "stick-01": tuple(SCREEN)}
HARDWARE = {"pinecone": ("PineaCam", "network", "359f", "2200"), "stick": ("M5Stack StickS3", "serial", "303a", "1001"),
            "rebot": ("Seeed reBot Arm B601-DM", "usb", "0c72", "000c")}
EXAMPLES = {
    "detect": {"model": "yolov5s", "boxes": [{"label": "person", "score": 0.92, "x": 40, "y": 30, "w": 210, "h": 400}]},
    "ocr": {"model": "pp_ocr_en", "lines": [{"text": "TEST 2026", "score": 0.925,
                                           "box": [[20, 20], [220, 20], [220, 50], [20, 50]]}]},
}
INFERENCE_EXAMPLES = {DETECT: "detect", OCR: "ocr"}
BOTTLE = {"label": "bottle", "score": 0.95, "x": 450, "y": 170, "w": 52, "h": 175}
OBJECTS = {"person": EXAMPLES["detect"]["boxes"][0], "bottle": BOTTLE}


def sample_inference(tool, objects=None):
    example = EXAMPLES[tool]
    if tool == "detect" and objects is not None:
        example = {**example, "boxes": [box for label, box in OBJECTS.items() if label in objects]}
    return {"width": 640, "height": 480, "inference_ms": 0, "truncated": False, **example}


def simulation_settings(directory: Path, port: int) -> Settings:
    for name, view in SIMULATORS.items():
        (directory / f"{name}.json").write_text(json.dumps({"online": False, "view": view}))
    capabilities = {**{name: (CAMERA,) for name in SIMULATORS}, **DEVICES}
    devices = {
        name: {"token": secrets.token_urlsafe(32), "simulated": True, "virtual": False, "capabilities": caps}
        for name, caps in capabilities.items()
    }
    return Settings(
        data_dir=directory, profile="simulation", host="127.0.0.1", port=port,
        mcp_token=secrets.token_urlsafe(32), operator_token=secrets.token_urlsafe(32), devices=devices,
        heartbeat_ms=500, offline_ms=2500, poll_ms=150, capture_ms=20_000, display_ms=5000,
        interaction_ms=120_000, max_image_bytes=2 * 1024 * 1024,
    )


def fixture_images():
    fixture = fixture_for("three_faces_v1")
    return {view: render_view_image(fixture, view) for view in fixture.views}


class Device:
    def __init__(self, settings, name, images):
        self.name = name
        self.path = f"/v1/devices/{name}"
        self.client = httpx.AsyncClient(
            base_url=f"http://{settings.host}:{settings.port}", trust_env=False,
            headers={"Authorization": "Bearer " + settings.devices[name]["token"]},
        )
        self.capabilities = [{"name": cap, "health": "ready"} for cap in settings.devices[name]["capabilities"]]
        self.announcing = None
        self.images = images
        self.view = "side" if name == "pinecone-02" else "front"
        self.boot = str(uuid4())
        self.plugged = name != "pinecone-02"
        self.session = None
        self.prompt = None
        self.frame = 0
        self.objects = set(OBJECTS)
        self.preview_until = 0.0

    def output(self, message):
        print(f"SIMULATED {self.name}: {message}", flush=True)

    async def report(self, stage, detail=""):
        hardware, transport, vid, pid = HARDWARE[self.name.split("-")[0]]
        body = {"connection": f"sim:{self.name}", "stage": stage, "transport": transport,
                "interface": f"SIMULATED {transport}", "device_id": self.name, "hardware": f"SIMULATED {hardware}",
                "product": hardware, "vid": vid, "pid": pid, "detail": detail}
        if stage == "capabilities":
            body["capabilities"] = [cap["name"] for cap in self.capabilities]
        try:
            await self.client.post("/api/discovery/report", json=body)
        except httpx.RequestError:
            pass

    async def announce(self):
        """Replay discovery's plug-and-play stages, then let the adapter register."""
        for stage in ("connected", "identified", "deploying"):
            await self.report(stage)
            await asyncio.sleep(0.8)
        self.plug(True)
        await self.report("deployed")
        for _ in range(40):
            if self.session:
                break
            await asyncio.sleep(0.05)
        await self.report("registered", f"epoch {self.session['connection_epoch']}" if self.session else "")
        await asyncio.sleep(0.4)
        await self.report("capabilities")

    def hotplug(self, plugged):
        if self.announcing:
            self.announcing.cancel()
            self.announcing = None
        if plugged and not self.plugged:
            self.announcing = asyncio.create_task(self.announce())
            return
        if not plugged and self.plugged:
            asyncio.create_task(self.report("disconnected"))
        self.plug(plugged)

    def plug(self, plugged):
        if plugged != self.plugged:
            self.session = self.prompt = None
            self.plugged = plugged
            if plugged:
                self.boot = str(uuid4())
        self.output("plugged" if plugged else "unplugged")

    async def post(self, endpoint, **kwargs):
        response = await self.client.post(endpoint, **kwargs)
        if not response.is_success and response.json().get("error", {}).get("code") == "STALE_SESSION":
            self.session = self.prompt = None
        response.raise_for_status()
        return response.json()

    async def register(self):
        boot = self.boot
        reply = await self.post("/v1/devices/register", json={
            "schema_version": 1, "device_id": self.name, "boot_id": boot,
            "label": f"SIMULATED {self.name}", "adapter_kind": "fixture", "capabilities": self.capabilities,
        })
        registration = Registration.model_validate(reply)
        if not registration.simulated or registration.virtual:
            raise ValueError("The server must provision this identity as simulated")
        if self.plugged and boot == self.boot:
            self.session = {"boot_id": boot, "connection_epoch": registration.connection_epoch}
        return registration

    async def initial(self):
        await asyncio.sleep(0.3)
        for stage in ("connected", "identified", "deployed", "registered", "capabilities"):
            await self.report(stage)

    async def run(self):
        if self.plugged:
            asyncio.create_task(self.initial())
        async with self.client:
            heartbeat_interval = poll_interval = 0.15
            next_heartbeat = 0
            while True:
                try:
                    if self.plugged:
                        if self.session is None:
                            registration = await self.register()
                            heartbeat_interval = registration.heartbeat_interval_ms / 1000
                            poll_interval = registration.poll_interval_ms / 1000
                            next_heartbeat = 0
                        session = self.session
                        if session and monotonic() >= next_heartbeat:
                            await self.post(self.path + "/heartbeat", json={**session, "capabilities": self.capabilities})
                            next_heartbeat = monotonic() + heartbeat_interval
                        if session and self.session is session:
                            reply = await self.post(self.path + "/poll", json=session)
                            if reply["command"] and self.session is session:
                                await self.execute(reply["command"], session)
                except (httpx.RequestError, httpx.HTTPStatusError) as error:
                    self.output(error)
                await asyncio.sleep(poll_interval)

    async def stream(self, session):
        """Push the fixture photo at 5 fps until the window ends or the console stops watching."""
        headers = {"X-Boot-Id": session["boot_id"], "X-Connection-Epoch": str(session["connection_epoch"]),
                   "Content-Type": "image/jpeg"}
        started = monotonic()
        try:
            while monotonic() < self.preview_until and self.session is session:
                response = await self.client.post(self.path + "/preview", content=self.images[self.view], headers=headers)
                if response.is_error or (not response.json()["watching"] and monotonic() - started > 5):
                    break
                await asyncio.sleep(0.2)
        except httpx.RequestError:
            pass
        self.preview_until = 0.0

    async def execute(self, command, session):
        path = f"{self.path}/operations/{command['operation_id']}"
        await self.post(path + "/ack", json=session)
        if self.session is not session:
            return
        capability, args = command["capability"], command["arguments"]
        if capability == CAMERA:
            self.frame += 1
            metadata = dict(session, schema_version=1, frame_seq=self.frame, width=640, height=480, mime_type="image/jpeg")
            await self.post(path + "/image", files={
                "metadata": (None, json.dumps(metadata), "application/json"),
                "image": ("simulated.jpg", self.images[self.view], "image/jpeg"),
            })
            return
        if capability == PREVIEW:
            already = monotonic() < self.preview_until
            self.preview_until = monotonic() + args.get("seconds", 60)
            await self.post(path + "/result", json={**session, "result": {"streaming": True, "seconds": args.get("seconds", 60), "fps": 5}})
            if not already:
                asyncio.create_task(self.stream(session))
            return
        if capability in INFERENCE_EXAMPLES:
            if args["source"] == "evidence":
                response = await self.client.get(path + "/input-image", headers={
                    "X-Boot-Id": session["boot_id"], "X-Connection-Epoch": str(session["connection_epoch"]),
                })
                response.raise_for_status()
            objects = self.objects if args["source"] == "frame" else None
            await self.post(path + "/result", json={**session, "result": sample_inference(INFERENCE_EXAMPLES[capability], objects)})
            return
        result = {"displayed": True}
        if capability == "ui.prompt.v1":
            result["interaction_id"] = command["interaction"]["interaction_id"]
        elif capability == "ui.clear.v1":
            interaction_id = args["interaction_id"]
            if self.prompt and self.prompt["interaction"]["interaction_id"] == interaction_id:
                self.prompt = None
            self.output("prompt cleared")
            result = {"cleared": True, "interaction_id": interaction_id}
        else:
            self.output(args["text"])
        await self.post(path + "/result", json={**session, "result": result})
        if capability == "ui.prompt.v1" and self.session is session:
            self.prompt = command
            choices = ", ".join(f"{item['id']} ({item['label']})" for item in args["choices"])
            self.output(f"{args['prompt']} [{choices}]")

    async def answer(self, choice):
        command, session = self.prompt, self.session
        if not command or not session:
            raise ValueError("stick-01 has no confirmed prompt")
        if choice not in {item["id"] for item in command["arguments"]["choices"]}:
            raise ValueError("Choose an option displayed by stick-01")
        interaction = command["interaction"]
        identifier = interaction["interaction_id"]
        body = dict(session, interaction_id=identifier, display_operation_id=command["operation_id"],
                    result_revision=interaction["result_revision"], choice_id=choice)
        await self.post(f"{self.path}/interactions/{identifier}/response", json=body)
        if self.prompt is command:
            self.prompt = None


class ArmDevice(Device):
    """rebot-arm-01 runs the real seeed_arm follower loop against the simulated DM model."""

    def __init__(self, settings, actuator):
        self.actuator = actuator
        self.adapter = None
        super().__init__(settings, ARM_ID, {})
        self.client.event_hooks["response"].append(self.registered)

    async def registered(self, response):
        if response.request.url.path == "/v1/devices/register" and response.is_success:
            await response.aread()
            self.session = {"boot_id": response.json()["boot_id"],
                            "connection_epoch": response.json()["connection_epoch"]}

    async def run(self):
        from adapters.seeed_arm import discovered

        asyncio.create_task(self.initial())
        async with self.client:
            while True:
                if self.plugged and self.adapter is None:
                    reader = lambda _: discovered.joint_state(self.actuator.positions())
                    self.adapter = asyncio.create_task(discovered.run(
                        self.client, reader, "follower", self.name, "SIMULATED reBot Arm B601-DM",
                        simulated=True, actuator=self.actuator))
                elif not self.plugged and self.adapter is not None:
                    self.adapter.cancel()
                    await asyncio.gather(self.adapter, return_exceptions=True)
                    self.adapter = None
                if self.adapter is not None and self.adapter.done():
                    error = self.adapter.exception()
                    self.output(f"follower stopped: {error!r}; restarting")
                    self.adapter = None
                await asyncio.sleep(0.1)


HELP = ("plug/unplug <device> | view <camera> <front|side|back> | object <camera> <bottle|person> <present|absent>"
        " | approve | reject | answer <choice> | detect/ocr <camera> | status | quit")
UNKNOWN_HELP = "plug/unplug an2 | learn yes|no|retry | forget | say <phrase>"


async def console(devices, unknown=None):
    reader = asyncio.StreamReader()
    loop = asyncio.get_running_loop()
    transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    print(HELP + (f" | {UNKNOWN_HELP}" if unknown else ""), flush=True)
    try:
        while line := await reader.readline():
            match line.decode(errors="replace").split():
                case ["quit"]:
                    return
                case ["plug" | "unplug" as action, "an2"] if unknown:
                    unknown.plug() if action == "plug" else unknown.unplug()
                case ["learn", "yes" | "no" as choice] if unknown:
                    unknown.answer(choice == "yes")
                case ["learn", "retry"] if unknown:
                    unknown.retry()
                case ["forget"] if unknown:
                    unknown.unplug()
                    unknown.forget()
                case ["say", *words] if unknown and words:
                    asyncio.create_task(unknown.say(" ".join(words)))
                case [action, name] if action in {"plug", "unplug"} and name in devices:
                    devices[name].hotplug(action == "plug")
                case ["view", name, view] if name.startswith("pinecone-") and name in devices and view in devices[name].images:
                    devices[name].view = view
                case ["object", name, label, "present" | "absent" as visibility] if name in DEVICES and name.startswith("pinecone-") and label in OBJECTS:
                    device = devices[name]
                    if visibility == "present":
                        device.objects.add(label)
                    else:
                        device.objects.discard(label)
                    device.output(f"{label} {visibility}")
                case ["status"]:
                    for name, device in devices.items():
                        print(name, "plugged" if device.plugged else "unplugged",
                              device.view if name.startswith("pinecone-") else "", flush=True)
                case [action, name] if action in EXAMPLES and name.startswith("pinecone-") and name in devices:
                    if devices[name].plugged:
                        print(json.dumps({"simulated": True, "device_id": name,
                                          **sample_inference(action, devices[name].objects)}), flush=True)
                    else:
                        print(f"SIMULATED {name}: unplugged", flush=True)
                case ["approve" | "reject" as choice] | ["answer", choice]:
                    try:
                        await devices["stick-01"].answer(choice)
                    except (ValueError, httpx.RequestError, httpx.HTTPStatusError) as error:
                        print(error, flush=True)
                case []:
                    pass
                case _:
                    print(HELP, flush=True)
    finally:
        transport.close()


async def run(settings, actuator=None, open_console=False, unknown_options=None, console_voice=True):
    images = fixture_images()
    app = create_app(settings)
    # The console voice bridge and its Gateway keep MCP streams open: do not wait for them to close on Ctrl+C.
    server = uvicorn.Server(uvicorn.Config(app, host=settings.host, port=settings.port,
                                          log_level="warning", proxy_headers=False, timeout_graceful_shutdown=2))
    serving = asyncio.create_task(server.serve())
    workers = []
    try:
        while not server.started:
            if serving.done():
                await serving
                return
            await asyncio.sleep(0.05)
        for role in ("mcp", "operator"):
            token_file = settings.data_dir / f"{role}-token"
            token_file.write_text(getattr(settings, f"{role}_token") + "\n")
            token_file.chmod(0o600)
        print(f"SIMULATED MCP at http://{settings.host}:{settings.port}/mcp\n"
              f"Bearer token file: {settings.data_dir / 'mcp-token'}\n"
              f"Voice --token-dir: {settings.data_dir}\n"
              f"Console at http://{settings.host}:{settings.port}/ "
              f"(operator token file: {settings.data_dir / 'operator-token'})", flush=True)
        devices = {name: Device(settings, name, images) for name in DEVICES}
        if actuator is not None:
            devices[ARM_ID] = ArmDevice(settings, actuator)
        if open_console:
            code = app.state.runtime.console.issue_login(settings.operator_token)
            url = f"http://{settings.host}:{settings.port}/#login={code}"
            print(f"Opening the console: http://{settings.host}:{settings.port}/", flush=True)
            if not webbrowser.open(url):
                print(f"Open {url} within two minutes to sign in", flush=True)
        workers = [asyncio.create_task(device.run()) for device in devices.values()]
        unknown = None
        if unknown_options is not None:
            from .unknown_device import UnknownDeviceDemo
            unknown = UnknownDeviceDemo(settings, app.state.runtime, **unknown_options)
            workers.append(asyncio.create_task(unknown.run()))
        terminal = asyncio.create_task(console(devices, unknown))
        workers.append(terminal)
        if console_voice:
            from .console_voice import run_bridge
            workers.append(asyncio.create_task(run_bridge(settings)))
        done, _ = await asyncio.wait([serving, *workers], return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        server.should_exit = True
        await serving


def add_arm(settings, actuator):
    from adapters.seeed_arm.discovered import STATE

    settings.devices[ARM_ID] = {"token": secrets.token_urlsafe(32), "simulated": True, "virtual": False,
                                "capabilities": [STATE, *actuator.contract()]}


def stop_on_sigterm(*_):
    # Run the same cleanup as Ctrl+C so child processes (discovery, adapters) stop too.
    raise KeyboardInterrupt


def main(argv=None):
    signal.signal(signal.SIGTERM, stop_on_sigterm)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--open", action="store_true", help="Open the live console, already signed in")
    parser.add_argument("--meshcat", action="store_true", help="Also show the simulated arm in MeshCat")
    parser.add_argument("--no-arm", action="store_true", help="Skip the Seeed DM arm simulator")
    parser.add_argument("--unknown-device", action="store_true",
                        help="Run discovery and let OpenClaw learn hardware PhysicalOS has no code for")
    parser.add_argument("--real-usb", action="store_true",
                        help="With --unknown-device, also learn real USB serial devices (asks before probing)")
    parser.add_argument("--datasheet", type=Path, help="Manufacturer protocol document for a real device")
    parser.add_argument("--plug-after", type=float, help="Plug the SIMULATED AN-2 automatically after N seconds")
    parser.add_argument("--learn-backend", choices=("openclaw", "modelbest"), default="openclaw",
                        help="openclaw (default) or the direct ModelBest fallback")
    parser.add_argument("--rehearse", type=int, default=0, metavar="N",
                        help="With --unknown-device, run N timed plug-learn-voice passes and print a summary")
    parser.add_argument("--no-console-voice", action="store_true",
                        help="Do not start the voice bridge for the console's Talk box (run your own, e.g. with --usb)")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if port_in_use(args.port):
        parser.error(f"Port {args.port} is already in use; stop the other PhysicalOS server "
                     "(`uv run physical-os preflight` shows it) or choose --port")
    actuator, reason = (None, "disabled with --no-arm") if args.no_arm else arm_actuator()
    print(f"SIMULATED {ARM_ID}: " + ("Seeed DM kinematic follower (adapters.seeed_arm)" if actuator
                                     else f"not started ({reason})"), flush=True)
    view = nullcontext()
    if actuator is not None and args.meshcat:
        from adapters.seeed_arm.meshcat_view import preview
        view = preview(actuator.root, actuator.python)
    with tempfile.TemporaryDirectory(prefix="physical-os-sim-") as directory, view as publish:
        if publish:
            actuator.preview = publish
            actuator.show()
        settings = simulation_settings(Path(directory), args.port)
        if actuator is not None:
            add_arm(settings, actuator)
        try:
            unknown = None
            if args.unknown_device:
                unknown = {"real_usb": args.real_usb, "datasheet": args.datasheet, "backend": args.learn_backend,
                           "plug_after": args.plug_after, "rehearse": args.rehearse}
            asyncio.run(run(settings, actuator, args.open, unknown, not args.no_console_voice))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
