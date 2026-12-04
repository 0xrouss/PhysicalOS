"""Run a validated line protocol as a §10 PhysicalOS device adapter.

Learned adapters call `main(PROTOCOL)`. Discovery supplies the port and credentials through
PHYSICAL_OS_DEVICE_* variables; the token never appears in argv or output.
"""

import asyncio
import os
import re
import sys
from uuid import uuid4

import httpx

from physical_os.models import Registration

from .protocol import ProtocolError, SerialLine, check, contract, parse, render, self_test


def outcome(spec, capability, reply):
    value = parse(capability, reply)
    if value is not None:
        return {"result": value}
    code = "DEVICE_ERROR" if re.search(spec["error"], reply) else "UNEXPECTED_REPLY"
    return {"error": {"code": code, "message": f"{capability['name']} replied {reply[:200]!r}", "retryable": False}}


class Adapter:
    def __init__(self, spec, client, link, device_id, label, adapter_kind):
        self.spec = spec
        self.client = client
        self.link = link
        self.device_id = device_id
        self.label = label
        self.adapter_kind = adapter_kind
        self.path = f"/v1/devices/{device_id}"
        self.commands = {capability["name"]: capability for capability in spec["capabilities"]}
        self.capabilities = [contract(capability) for capability in spec["capabilities"]]
        self.session = None
        self.registered = None

    async def register(self):
        response = await self.client.post("/v1/devices/register", json={
            "schema_version": 1, "device_id": self.device_id, "boot_id": str(uuid4()), "label": self.label,
            "adapter_kind": self.adapter_kind, "capabilities": self.capabilities,
            "metadata": {"hardware": self.spec["hardware"], "learned": True},
        })
        response.raise_for_status()
        self.registered = Registration.model_validate(response.json())
        self.session = self.registered.model_dump(include={"boot_id", "connection_epoch"})
        print(f"Registered {self.device_id} epoch {self.registered.connection_epoch}", flush=True)

    async def execute(self, command):
        operation = f"{self.path}/operations/{command['operation_id']}"
        (await self.client.post(operation + "/ack", json=self.session)).raise_for_status()
        capability = self.commands.get(command["capability"])
        if capability is None:
            body = {"error": {"code": "UNSUPPORTED_CAPABILITY", "message": "Not in this protocol", "retryable": False}}
        else:
            try:
                line = render(capability, command["arguments"])
                reply = await asyncio.to_thread(self.link.exchange, line)
                body = outcome(self.spec, capability, reply)
                print(f"{capability['name']}: {line!r} -> {reply!r}", flush=True)
            except (ProtocolError, OSError) as error:
                body = {"error": {"code": "DEVICE_IO", "message": str(error)[:400], "retryable": True}}
        (await self.client.post(operation + "/result", json={**self.session, **body})).raise_for_status()

    async def run(self):
        while True:
            if self.session is None:
                await self.register()
            try:
                (await self.client.post(self.path + "/heartbeat", json={
                    **self.session, "capabilities": [{"name": c["name"], "health": "ready"} for c in self.capabilities],
                })).raise_for_status()
                reply = await self.client.post(self.path + "/poll", json=self.session)
                reply.raise_for_status()
                if command := reply.json()["command"]:
                    await self.execute(command)
            except httpx.HTTPStatusError as error:
                if error.response.json().get("error", {}).get("code") != "STALE_SESSION":
                    raise
                self.session = None
            interval = min(self.registered.poll_interval_ms, self.registered.heartbeat_interval_ms) / 1000
            await asyncio.sleep(interval)


async def serve(spec, adapter_kind):
    problems = check(spec)
    if problems:
        raise SystemExit("Invalid protocol: " + "; ".join(problems))
    port = os.environ["PHYSICAL_OS_DEVICE_PORT"]
    device_id = os.environ["PHYSICAL_OS_DEVICE_ID"]
    label = os.environ.get("PHYSICAL_OS_DEVICE_LABEL") or spec["hardware"]
    with SerialLine(port, spec["baudrate"]) as link:
        results = await asyncio.to_thread(self_test, spec, link)
        print(f"self-test passed: {', '.join(results)}", flush=True)
        async with httpx.AsyncClient(
            base_url=os.environ["PHYSICAL_OS_DEVICE_URL"], trust_env=False, timeout=10,
            headers={"Authorization": "Bearer " + os.environ["PHYSICAL_OS_DEVICE_TOKEN"]},
        ) as client:
            await Adapter(spec, client, link, device_id, label, adapter_kind).run()


def main(spec, adapter_kind="serial_line"):
    try:
        asyncio.run(serve(spec, adapter_kind))
    except KeyboardInterrupt:
        pass
    except (ProtocolError, OSError) as error:
        print(f"self-test unavailable: {error}", file=sys.stderr, flush=True)
        raise SystemExit(1)
