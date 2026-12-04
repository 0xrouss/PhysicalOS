"""Serve a fixture-only serial temperature reading over the §10 device protocol."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
from uuid import uuid4

import httpx

from physical_os.models import Registration


EXAMPLE_DIR = Path(__file__).parent
DEVICE_ID = "fixture-sensor-01"
TEMPERATURE = "env.temperature.v1"


def self_test(report_path):
    report = json.loads(report_path.read_text())
    manifest = json.loads((EXAMPLE_DIR / "manifest.json").read_text())
    if report.get("simulated") is not True or any(
        report.get(key) != value for key, value in manifest["match"].items()
    ):
        raise ValueError("Expected the simulated serial sensor report")
    # Equivalent to one complete ASCII frame read from a passive serial stream.
    frame = (EXAMPLE_DIR / "temperature.txt").read_bytes()
    match = re.fullmatch(rb"TEMP_C=(-?[0-9]{1,3}\.[0-9])\n", frame)
    if not match or not -40 <= float(match[1]) <= 125:
        raise ValueError("Invalid fixture temperature frame")
    return manifest, float(match[1])


async def poll(client, path, session, celsius):
    response = await client.post(path + "/poll", json=session)
    response.raise_for_status()
    command = response.json()["command"]
    if command is not None:
        if command["capability"] != TEMPERATURE or command["arguments"]:
            raise ValueError("Unexpected temperature command")
        operation = f"{path}/operations/{command['operation_id']}"
        (await client.post(operation + "/ack", json=session)).raise_for_status()
        response = await client.post(operation + "/result", json={**session, "result": {"celsius": celsius}})
        response.raise_for_status()


async def run(client, report_path, *, once=False, device_id=DEVICE_ID):
    manifest, celsius = self_test(report_path)
    root = "/v1/devices"
    path = f"{root}/{device_id}"
    capabilities = [{key: value for key, value in entry.items() if key != "self_test"} | {"health": "ready"}
                    for entry in manifest["capabilities"]]
    boot_id = str(uuid4())
    registration = {
        "schema_version": manifest["schema_version"],
        "device_id": device_id,
        "boot_id": boot_id,
        "label": "SIMULATED serial temperature sensor",
        "adapter_kind": manifest["adapter_kind"],
        "capabilities": capabilities,
    }

    session = None
    while True:
        if session is None:
            response = await client.post(f"{root}/register", json=registration)
            response.raise_for_status()
            registered = Registration.model_validate(response.json())
            if not registered.simulated or registered.virtual:
                raise ValueError("Provision this ID as simulated and non-virtual")
            session = registered.model_dump(include={"boot_id", "connection_epoch"})
            print(f"Registered {device_id} epoch {registered.connection_epoch}", flush=True)

        try:
            response = await client.post(path + "/heartbeat", json={
                **session, "capabilities": [{"name": TEMPERATURE, "health": "ready"}],
            })
            response.raise_for_status()
            if once:
                return registered
            await poll(client, path, session, celsius)
        except httpx.HTTPStatusError as error:
            if error.response.json().get("error", {}).get("code") != "STALE_SESSION":
                raise
            session = None
        await asyncio.sleep(min(registered.poll_interval_ms, registered.heartbeat_interval_ms) / 1000)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=EXAMPLE_DIR / "unknown-sensor.json")
    parser.add_argument("--once", action="store_true", help="Exit after register and heartbeat")
    args = parser.parse_args()
    device_id = os.environ.get("PHYSICAL_OS_DEVICE_ID", DEVICE_ID)
    async with httpx.AsyncClient(
        base_url=os.environ["PHYSICAL_OS_DEVICE_URL"],
        headers={"Authorization": "Bearer " + os.environ["PHYSICAL_OS_DEVICE_TOKEN"]},
        trust_env=False,
    ) as client:
        await run(client, args.report, once=args.once, device_id=device_id)
        print(f"SIMULATED {device_id}: registration and heartbeat verified")


if __name__ == "__main__":
    asyncio.run(main())
