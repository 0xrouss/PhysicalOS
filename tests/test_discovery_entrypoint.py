"""Exercise the generic USB launcher with the learned simulated sensor."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import secrets
import socket

import uvicorn

from physical_os.app import create_app
from physical_os.models import ListInput
from physical_os.storage import Settings, init_config


def test_learned_sensor_is_launched_and_stopped_on_usb_changes(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root))
    from discovery import __main__ as daemon
    from discovery.adapters import Adapters
    from discovery.macos import Interface

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(daemon, "SERIAL_LOCK", tmp_path / "serial.lock")
    monkeypatch.setenv("PHYSICAL_OS_OFFLINE_MS", "750")
    monkeypatch.setenv("PHYSICAL_OS_HEARTBEAT_MS", "75")
    init_config()
    token = secrets.token_urlsafe(32)
    device_id = "staged-sensor-01"
    example = root / "skills/learn-unknown-device/examples"
    manifest = json.loads((example / "manifest.json").read_text())
    report = json.loads((example / "unknown-sensor.json").read_text())
    interface = Interface(**{key: report[key] for key in (
        "connection", "transport", "name", "vid", "pid", "product", "serial",
    )})

    async def exercise(listener):
        port = listener.getsockname()[1]
        settings = Settings.load(profile="simulation", port=port)
        settings = replace(settings, devices={
            **settings.devices, device_id: {"token": token, "simulated": True, "virtual": False,
                                            "capabilities": [cap["name"] for cap in manifest["capabilities"]]},
        })
        app = create_app(settings)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", proxy_headers=False))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        attached = {}
        adapters = Adapters({
            "DISCOVERY_DEVICE_IDS": device_id,
            "DISCOVERY_DEVICE_STAGED_SENSOR_01_USB_SERIAL": interface.serial,
            "DISCOVERY_DEVICE_STAGED_SENSOR_01_USB_LOCATION": "02100000",
            "DISCOVERY_DEVICE_STAGED_SENSOR_01_TOKEN": token,
            "DISCOVERY_SERVER_PORT": str(port),
        })
        adapters.manifests.append(manifest)
        assert not adapters.identify(replace(interface, serial="unpaired")).device_id
        assert adapters.identify(interface).device_id == device_id
        network = dict(manifest, identity="usb_location", match={**manifest["match"], "transport": "network"})
        adapters.manifests.append(network)
        assert adapters.identify(replace(interface, transport="network", name="en9",
                                         location="02100000")).device_id == device_id

        async def wait_for(predicate):
            async with asyncio.timeout(8):
                while not predicate():
                    await asyncio.sleep(0.025)

        def find_device():
            runtime = app.state.runtime
            devices = runtime.registry.inventory(ListInput())["devices"]
            return next((device for device in devices if device["device_id"] == device_id), None)

        async def connect(executor):
            attachment = daemon.Attachment(interface)
            attached[interface.connection] = attachment

            def advance():
                daemon.advance(attachment, adapters, executor, tmp_path, attached, False)
                return attachment.process is not None and (attachment.process.poll() is not None or find_device())

            await wait_for(advance)
            assert attachment.process.poll() is None
            return attachment

        try:
            await wait_for(lambda: server.started)
            with ThreadPoolExecutor(max_workers=1) as executor:
                first = await connect(executor)
                registered = find_device()
                assert registered["simulated"]
                assert [cap["name"] for cap in registered["capabilities"]] == ["env.temperature.v1"]
                assert registered["adapter_kind"] == manifest["adapter_kind"]
                child = first.process
                attached.pop(interface.connection).stop()
                assert child.poll() is not None
                await wait_for(lambda: find_device() is None)

                manifest["entrypoint"] = ["{python}", "{deployment}", "--report", str(example / "unknown-sensor.json")]
                manifest["environment"] = {"TEST_TOKEN": "{token}"}
                argv, env = adapters.launch(interface, adapters.identify(interface), tmp_path)
                assert token not in " ".join(argv)
                assert env["TEST_TOKEN"] == env["PHYSICAL_OS_DEVICE_TOKEN"] == token
                assert env["PHYSICAL_OS_DEVICE_PORT"] == interface.name
                await connect(executor)
                assert find_device()["connection_epoch"] > registered["connection_epoch"]
        finally:
            for attachment in attached.values():
                attachment.stop()
            server.should_exit = True
            await asyncio.wait_for(task, 5)

    with socket.create_server(("127.0.0.1", 0)) as listener:
        asyncio.run(exercise(listener))
