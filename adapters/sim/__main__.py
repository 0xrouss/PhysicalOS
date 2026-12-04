"""Run the real Physical OS server with interactive, simulated hardware."""

import argparse
import asyncio
import json
from pathlib import Path
import secrets
import sys
import tempfile
from time import monotonic
from uuid import uuid4

import httpx
import uvicorn

from physical_os.app import create_app
from physical_os.device_api import SIMULATORS
from physical_os.markers import render_view_image
from physical_os.missions import fixture_for
from physical_os.models import DETECT, INFERENCE, OCR, Registration
from physical_os.storage import CAMERA, SCREEN, Settings


# SIMULATED reBot Arm B601-DM joints using the follower manifest's declared contracts.
ARM_MANIFEST = Path(__file__).resolve().parents[2] / "discovery" / "manifests" / "rebot-follower.json"
ARM = ("arm.state.v1", "arm.move_joints.v1", "arm.home.v1", "arm.gripper.v1")
# Joint 7 is the gripper. Values are nominal URDF radians for a readable resting pose.
ARM_HOME = {1: 0.0, 2: -0.9, 3: -1.9, 4: 0.35, 5: 0.0, 6: 0.0, 7: 0.0}
ARM_LIMITS = {1: (-2.8, 2.8), 2: (-3.14, 0.0), 3: (-3.14, 0.0), 4: (-1.87, 1.57), 5: (-1.57, 1.57),
          6: (-3.14, 3.14), 7: (-0.6, 0.6)}


def arm_contracts():
    declared = {item["name"]: item for item in json.loads(ARM_MANIFEST.read_text())["capabilities"]}
    return [{"name": name, "health": "ready", "input_schema": declared[name]["input_schema"],
             "output_schema": declared[name]["output_schema"]} for name in ARM]


class Joints:
    def __init__(self):
        self.position = dict(ARM_HOME)

    def state(self):
        return {"joints": [{"joint_id": key, "position_rad": round(value, 5)} for key, value in self.position.items()],
                "missing_joints": []}

    async def move(self, joint_id, target):
        low, high = ARM_LIMITS[joint_id]
        target = min(high, max(low, target))
        await asyncio.sleep(0.6)
        self.position[joint_id] = target
        return {"joint_id": joint_id, "position_rad": round(target, 5), "target_rad": round(target, 5)}

    async def execute(self, capability, args):
        if capability == "arm.state.v1":
            return self.state()
        if capability == "arm.move_joints.v1":
            joint = args.get("joint_id", 1)
            return await self.move(joint, self.position[joint] + args["delta_rad"])
        if capability == "arm.home.v1":
            joint = args.get("joint_id", 1)
            return await self.move(joint, ARM_HOME[joint])
        if capability == "arm.gripper.v1":
            return await self.move(7, self.position[7] + args["delta_rad"])
        raise ValueError(capability)


DEVICES = {"pinecone-01": (CAMERA, *INFERENCE), "pinecone-02": (CAMERA, *INFERENCE), "stick-01": tuple(SCREEN),
           "rebot-arm-01": ARM}
HARDWARE = {"pinecone": ("PineaCam", "network", "359f", "2200"), "stick": ("M5Stack StickS3", "serial", "303a", "1001"),
            "rebot": ("Seeed reBot Arm B601-DM", "usb", "0c72", "000c")}
EXAMPLES = {
    "detect": {"model": "yolov5s", "boxes": [{"label": "person", "score": 0.92, "x": 40, "y": 30, "w": 210, "h": 400}]},
    "ocr": {"model": "pp_ocr_en", "lines": [{"text": "TEST 2026", "score": 0.925,
                                           "box": [[20, 20], [220, 20], [220, 50], [20, 50]]}]},
}
INFERENCE_EXAMPLES = {DETECT: "detect", OCR: "ocr"}


def sample_inference(tool):
    return {"width": 640, "height": 480, "inference_ms": 0, "truncated": False, **EXAMPLES[tool]}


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
        self.capabilities = (arm_contracts() if name.startswith("rebot-") else
                             [{"name": cap, "health": "ready"} for cap in DEVICES[name]])
        self.arm = Joints() if name.startswith("rebot-") else None
        self.announcing = None
        self.images = images
        self.view = "side" if name == "pinecone-02" else "front"
        self.boot = str(uuid4())
        self.plugged = name != "pinecone-02"
        self.session = None
        self.prompt = None
        self.frame = 0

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
        if self.arm is not None:
            try:
                result = await self.arm.execute(capability, args)
            except (KeyError, ValueError):
                await self.post(path + "/result", json={**session, "error": {
                    "code": "UNSUPPORTED_ARGUMENT", "message": "SIMULATED arm cannot run this request", "retryable": False}})
                return
            await self.post(path + "/result", json={**session, "result": result})
            return
        if capability in INFERENCE_EXAMPLES:
            if args["source"] == "evidence":
                response = await self.client.get(path + "/input-image", headers={
                    "X-Boot-Id": session["boot_id"], "X-Connection-Epoch": str(session["connection_epoch"]),
                })
                response.raise_for_status()
            await self.post(path + "/result", json={**session, "result": sample_inference(INFERENCE_EXAMPLES[capability])})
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


HELP = "plug/unplug <device> | view <camera> <front|side|back> | approve | reject | answer <choice> | detect/ocr <camera> | status | quit"


async def console(devices):
    reader = asyncio.StreamReader()
    loop = asyncio.get_running_loop()
    transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    print(HELP, flush=True)
    try:
        while line := await reader.readline():
            match line.decode(errors="replace").split():
                case ["quit"]:
                    return
                case [action, name] if action in {"plug", "unplug"} and name in devices:
                    devices[name].hotplug(action == "plug")
                case ["view", name, view] if name.startswith("pinecone-") and name in devices and view in devices[name].images:
                    devices[name].view = view
                case ["status"]:
                    for name, device in devices.items():
                        print(name, "plugged" if device.plugged else "unplugged",
                              device.view if name.startswith("pinecone-") else "", flush=True)
                case [action, name] if action in EXAMPLES and name.startswith("pinecone-") and name in devices:
                    if devices[name].plugged:
                        print(json.dumps({"simulated": True, "device_id": name, **sample_inference(action)}), flush=True)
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


async def run(settings):
    images = fixture_images()
    server = uvicorn.Server(uvicorn.Config(create_app(settings), host=settings.host, port=settings.port,
                                          log_level="warning", proxy_headers=False))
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
        workers = [asyncio.create_task(device.run()) for device in devices.values()]
        terminal = asyncio.create_task(console(devices))
        workers.append(terminal)
        done, _ = await asyncio.wait([serving, *workers], return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        server.should_exit = True
        await serving


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    with tempfile.TemporaryDirectory(prefix="physical-os-sim-") as directory:
        asyncio.run(run(simulation_settings(Path(directory), args.port)))


if __name__ == "__main__":
    main()
