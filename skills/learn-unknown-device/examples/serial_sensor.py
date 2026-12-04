"""Register a fixture-only serial sensor and send §10 heartbeats."""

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
    return manifest


async def run(client, report_path, *, once=False, device_id=DEVICE_ID):
    manifest = self_test(report_path)
    root = "/v1/devices"
    boot_id = str(uuid4())
    registration = {
        "schema_version": manifest["schema_version"],
        "device_id": device_id,
        "boot_id": boot_id,
        "label": "SIMULATED serial temperature sensor",
        "adapter_kind": manifest["adapter_kind"],
        "capabilities": [],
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

        response = await client.post(
            f"{root}/{device_id}/heartbeat",
            json={**session, "capabilities": []},
        )
        if response.status_code == 409 and response.json().get("error", {}).get("code") == "STALE_SESSION":
            session = None
        else:
            response.raise_for_status()
            if once:
                return registered
        await asyncio.sleep(registered.heartbeat_interval_ms / 1000)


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
