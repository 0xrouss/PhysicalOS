"""Check the staged example against the actual §10 API without a USB device."""

import asyncio
from dataclasses import replace
from pathlib import Path
import runpy
import secrets

import httpx

from physical_os.app import create_app
from physical_os.models import ListInput
from physical_os.storage import Settings, init_config


def test_learned_sensor_registers_as_simulated(tmp_path, monkeypatch):
    example = Path(__file__).resolve().parents[1] / "skills/learn-unknown-device/examples"
    adapter = runpy.run_path(str(example / "serial_sensor.py"))
    manifest, _ = adapter["self_test"](example / "unknown-sensor.json")
    assert manifest["deployment"] == str((example / "serial_sensor.py").relative_to(example.parents[2]))

    monkeypatch.chdir(tmp_path)
    init_config()
    settings = Settings.load(profile="simulation")
    device_id = adapter["DEVICE_ID"]
    token = secrets.token_urlsafe(32)
    settings = replace(settings, devices={
        **settings.devices,
        device_id: {"token": token, "simulated": True, "virtual": False, "capabilities": [adapter["TEMPERATURE"]]},
    })
    app = create_app(settings)

    async def exercise():
        transport = httpx.ASGITransport(app=app)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=transport, base_url="http://localhost",
                              headers={"Authorization": f"Bearer {token}"}) as client,
        ):
            result = await adapter["run"](client, example / "unknown-sensor.json", once=True)
            assert result.simulated and not result.virtual
            inventory = app.state.runtime.registry.inventory(ListInput())
            device = next(device for device in inventory["devices"] if device["device_id"] == device_id)
            assert device["status"] == "online"
            assert device["simulated"] is True
            assert device["adapter_kind"] == manifest["adapter_kind"]
            declared, = device["capabilities"]
            assert declared["name"] == adapter["TEMPERATURE"]
            assert declared["output_schema"] == manifest["capabilities"][0]["output_schema"]

    asyncio.run(exercise())
