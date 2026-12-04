"""Run the reBot MCP simulation or a supervised physical checklist."""

import argparse
import asyncio
from contextlib import suppress
from dataclasses import replace
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import socket
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

import httpx
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import uvicorn

from adapters.sim.__main__ import simulation_settings
from physical_os.app import create_app
from physical_os.storage import Settings

from . import discovered, motion
from .sdk_motion import (CONTRACTS, DIRECTIONS, GESTURE, MOVE_JOINT, MOVE_POSE, MOVE_TO, NAMED_POSE,
                         NUDGE, PICK, STOP, TOOL_STATE, WRIST)
from .simulation import SimulatedMotion


async def exercise(url, token, device_id, *, simulated, wait_s=90):
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, trust_env=False) as client,
        streamable_http_client(url + "/mcp", http_client=client) as streams,
        ClientSession(*streams) as session,
    ):
        async def call(tool, values):
            reply = await session.call_tool(tool, values)
            result = reply.structured_content
            if reply.is_error or not result or not result.get("ok"):
                raise ValueError(str(result or reply.content))
            return result

        async def dispatch(capability, values):
            result = await call("physical_execute", {"action": "capability.invoke", "idempotency_key": uuid4().hex,
                "mission_id": mission, "device_id": device_id, "connection_epoch": device["connection_epoch"],
                "capability": capability, "arguments": values})
            return result["operation_id"]

        async def finish(operation_id, *, expected="succeeded"):
            async with asyncio.timeout(wait_s):
                while True:
                    snapshot = (await call("physical_status", {"operation_id": operation_id, "wait_ms": 500}))["snapshot"]
                    if snapshot["state"] in {"accepted", "running"}:
                        continue
                    if snapshot["state"] != expected:
                        raise ValueError(f"MCP operation {operation_id}: {snapshot}")
                    if expected == "succeeded":
                        envelope = snapshot["result"]
                        if envelope["simulated"] != simulated:
                            raise ValueError("The result has an unexpected simulation flag")
                        return envelope["result"]
                    return snapshot

        async def run(phrase, capability, values):
            if capability not in ready:
                print(f"OMITIDA {phrase} · {capability} no disponible", flush=True)
                return None
            if not simulated and capability not in {discovered.STATE, TOOL_STATE}:
                if input(f"{phrase} · {capability} {values}. Escribe ejecutar u omitir: ").strip() != "ejecutar":
                    return None
            result = await finish(await dispatch(capability, values))
            print(f"{phrase} → {capability} · {json.dumps(result, ensure_ascii=False)}", flush=True)
            return result

        await session.initialize()
        tools = {tool.name for tool in (await session.list_tools()).tools}
        if not {"physical_list", "physical_execute", "physical_status"} <= tools:
            raise ValueError("PhysicalOS MCP tools are missing")
        async with asyncio.timeout(15):
            while True:
                inventory = (await call("physical_list", {"online_only": True}))["devices"]
                device = next((item for item in inventory if item["device_id"] == device_id), None)
                if device and device["simulated"] != simulated:
                    raise ValueError("The requested device mode does not match the server identity")
                if device and any(item["name"] == TOOL_STATE and item["health"] == "ready"
                                  for item in device["capabilities"]):
                    break
                await asyncio.sleep(0.1)
        ready = {item["name"]: item for item in device["capabilities"] if item["health"] == "ready"}
        if simulated and not set(CONTRACTS) <= ready.keys():
            raise ValueError(f"Missing simulated capabilities: {set(CONTRACTS) - ready.keys()}")
        print(f"MCP conectado · {device_id} · simulated={str(simulated).lower()} · {len(ready)} capacidades", flush=True)
        mission = (await call("physical_execute", {"action": "mission.create", "idempotency_key": uuid4().hex,
            "mode": "simulation" if simulated else "physical", "template_id": "document_three_views",
            "fixture_id": "three_faces_v1", "goal_text": "Checklist del reBot B601-DM"}))["mission_id"]
        await run("Lee los siete encoders", discovered.STATE, {})
        initial = await run("¿Dónde está la pinza?", TOOL_STATE, {})
        await run("Abre la pinza", motion.GRIPPER, {"action": "open"})
        await run("Abre la pinza al 35 por ciento", motion.GRIPPER, {"action": "percent", "percent": 35})
        if simulated:
            partial = await run("Mide la apertura de la pinza", TOOL_STATE, {})
            if abs(partial["gripper_percent"] - 35) > 0.01:
                raise ValueError("Simulated jaw opening does not match the setpoint")
        await run("Cierra la pinza", motion.GRIPPER, {"action": "close"})
        for joint in range(1, 7):
            await run(f"Gira el motor {joint} un grado", MOVE_JOINT, {"joint": joint, "delta_deg": 1})
            await run(f"Deshaz el giro del motor {joint}", MOVE_JOINT, {"joint": joint, "delta_deg": -1})
        await run("Gira la muñeca dos grados", WRIST, {"delta_deg": 2})
        await run("Restaura la muñeca", WRIST, {"delta_deg": -2})
        phrases = ("Avanza", "Retrocede", "Mueve el brazo a la izquierda", "Mueve el brazo a la derecha",
                   "Sube el brazo", "Baja el brazo")
        for direction, phrase in zip(DIRECTIONS, phrases):
            await run(phrase, NUDGE, {"direction": direction, "cm": 1})
            if simulated and direction == "left":
                left = await run("Mide la posición tras mover a la izquierda", TOOL_STATE, {})
                if left["position_m"][1] - initial["position_m"][1] < 0.007:
                    raise ValueError("Simulated left movement did not increase base Y")
        await run("Lleva la pinza a estas coordenadas", MOVE_TO, dict(zip("xyz", initial["position_m"])))
        await run("Recupera los ángulos iniciales", motion.MOVE, {"joints_rad": initial["joints_rad"]})
        await run("Vuelve a la posición y orientación iniciales", MOVE_POSE,
                  {key: initial[key] for key in ("position_m", "rpy_rad")})
        if NAMED_POSE in ready:
            for name in ready[NAMED_POSE]["input_schema"]["properties"]["name"]["enum"]:
                await run(f"Ve a la postura {name}", NAMED_POSE, {"name": name})
        await run("Vuelve a la posición de inicio", motion.HOME, {})
        if PICK in ready:
            target = ready[PICK]["properties"]["target"]
            await run("Recoge la pieza verificada, levántala y devuélvela", PICK, target)
        if simulated:
            rejected = await dispatch(MOVE_TO, {"x": 3, "y": 0, "z": 0.5})
            await finish(rejected, expected="failed")
            print("XYZ fuera del alcance → arm.move_to.v1 · objetivo rechazado", flush=True)
            moving = await dispatch(MOVE_JOINT, {"joint": 1, "delta_deg": 15})
            while (await call("physical_status", {"operation_id": moving}))["snapshot"]["state"] == "accepted":
                await asyncio.sleep(0.03)
            await asyncio.sleep(0.5)
            stop = await run("Detén el brazo", STOP, {})
            if not stop["interrupt_requested"]:
                raise ValueError("Stop failed to interrupt the simulated move")
            await finish(moving, expected="failed")
        else:
            await run("Detén el brazo", STOP, {})
        await run("Lee la postura final", TOOL_STATE, {})


GESTURE_ORDER = ("home", "wave", "nod", "shake", "point_camera", "look_down", "stretch", "pick_front", "place_box",
                 "pick_and_place")


async def exercise_gestures(url, token, device_id, *, simulated, speed_scale=1.0, wait_s=60, names=None):
    """Play every library gesture through MCP and time order → first motion → completion."""
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, trust_env=False) as client,
        streamable_http_client(url + "/mcp", http_client=client) as streams,
        ClientSession(*streams) as session,
    ):
        async def call(tool, values):
            reply = await session.call_tool(tool, values)
            result = reply.structured_content
            if reply.is_error or not result or not result.get("ok"):
                raise ValueError(str(result or reply.content))
            return result

        async def device():
            inventory = (await call("physical_list", {"online_only": True}))["devices"]
            return next((item for item in inventory if item["device_id"] == device_id), None)

        def joints(entry):
            state = next((cap for cap in entry["capabilities"] if cap["name"] == discovered.STATE), {})
            return [item["position_rad"] for item in (state.get("properties") or {}).get("joints", [])]

        await session.initialize()
        async with asyncio.timeout(20):
            while True:
                entry = await device()
                if entry and any(cap["name"] == GESTURE and cap["health"] == "ready" for cap in entry["capabilities"]):
                    break
                await asyncio.sleep(0.1)
        if entry["simulated"] != simulated:
            raise ValueError("The requested device mode does not match the server identity")
        capability = next(cap for cap in entry["capabilities"] if cap["name"] == GESTURE)
        available = capability["input_schema"]["properties"]["name"]["enum"]
        order = [name for name in (names or GESTURE_ORDER) if name in available]
        order += [name for name in available if name not in order and not names]
        mission = (await call("physical_execute", {"action": "mission.create", "idempotency_key": uuid4().hex,
            "mode": "simulation" if simulated else "physical", "template_id": "document_three_views",
            "fixture_id": "three_faces_v1", "goal_text": "Gestos del reBot B601-DM"}))["mission_id"]
        print(f"MCP conectado · {device_id} · {len(available)} gestos · speed_scale={speed_scale}", flush=True)
        measurements = []
        for name in order:
            arguments = {"name": name, "speed_scale": speed_scale}
            if not simulated:
                prompt = f"Gesto {name} a {speed_scale}× · zona despejada y corte a mano. Escribe ejecutar u omitir: "
                if input(prompt).strip() != "ejecutar":
                    continue
            entry = await device()
            before = joints(entry)
            ordered = monotonic()
            operation = (await call("physical_execute", {
                "action": "capability.invoke", "idempotency_key": uuid4().hex, "mission_id": mission,
                "device_id": device_id, "connection_epoch": entry["connection_epoch"], "capability": GESTURE,
                "arguments": arguments}))["operation_id"]
            moved = None
            async with asyncio.timeout(wait_s):
                while True:
                    snapshot = (await call("physical_status", {"operation_id": operation, "wait_ms": 0}))["snapshot"]
                    if moved is None and before:
                        now = joints(await device())
                        if now and max(abs(a - b) for a, b in zip(now, before)) > 0.002:
                            moved = monotonic()
                    if snapshot["state"] not in {"accepted", "running"}:
                        break
                    await asyncio.sleep(0.03)
            done = monotonic()
            if snapshot["state"] != "succeeded":
                raise ValueError(f"Gesture {name}: {snapshot.get('error') or snapshot['state']}")
            result = snapshot["result"]["result"]
            row = {"name": name, "order_to_motion_ms": round((moved - ordered) * 1000) if moved else None,
                   "adapter_start_ms": result.get("start_latency_ms"), "duration_s": result["duration_s"],
                   "order_to_done_s": round(done - ordered, 2), "stages": result["stages"]}
            measurements.append(row)
            seen = f"{row['order_to_motion_ms']} ms" if moved else "—"
            print(f"{name:15} orden→movimiento {seen:>8} · adaptador {row['adapter_start_ms']} ms · "
                  f"gesto {row['duration_s']:.2f} s · orden→fin {row['order_to_done_s']:.2f} s", flush=True)
        return measurements


async def simulate(root, python, gestures_only=False, speed_scale=1.0, names=None):
    actuator = SimulatedMotion(root, python)
    device_id, device_token = "sim-rebot", token_urlsafe(32)
    with TemporaryDirectory(prefix="physicalos-rebot-sim-") as data, socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        settings = replace(simulation_settings(Path(data), port), capture_ms=30_000, poll_ms=100)
        settings.devices[device_id] = {
            "token": device_token, "simulated": True, "virtual": False,
            "capabilities": [discovered.STATE, *actuator.contract()],
        }
        url = f"http://{settings.host}:{port}"
        server = uvicorn.Server(uvicorn.Config(create_app(settings), log_level="warning", proxy_headers=False))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.01)
            async with httpx.AsyncClient(base_url=url, headers={"Authorization": f"Bearer {device_token}"},
                                         trust_env=False, timeout=4) as device:
                adapter = asyncio.create_task(discovered.run(
                    device, lambda _: discovered.joint_state(actuator.positions()), "follower", device_id,
                    "reBot B601-DM simulado", simulated=True, actuator=actuator))
                try:
                    if gestures_only:
                        return await exercise_gestures(url, settings.mcp_token, device_id, simulated=True,
                                                       speed_scale=speed_scale, names=names)
                    await exercise(url, settings.mcp_token, device_id, simulated=True)
                finally:
                    adapter.cancel()
                    with suppress(asyncio.CancelledError):
                        await adapter
        finally:
            server.should_exit = True
            await asyncio.wait_for(serving, 5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--simulate", action="store_true")
    mode.add_argument("--physical", metavar="DEVICE_ID")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--gestures", action="store_true", help="Play the gesture library instead of the checklist")
    parser.add_argument("--speed-scale", type=float, default=1.0, help="Gesture speed, 0.1–1.0 of the factory speed")
    parser.add_argument("--only", nargs="+", metavar="GESTURE", help="Play only these gestures")
    args = parser.parse_args()
    try:
        if args.simulate:
            asyncio.run(simulate(os.environ["REBOT_SDK_ROOT"], os.environ["REBOT_SDK_PYTHON"],
                                 gestures_only=args.gestures, speed_scale=args.speed_scale, names=args.only))
        else:
            settings = Settings.load("physical")
            if args.gestures:
                asyncio.run(exercise_gestures(args.url, settings.mcp_token, args.physical, simulated=False,
                                              speed_scale=args.speed_scale, names=args.only,
                                              wait_s=settings.capture_ms / 1000 + 5))
            else:
                asyncio.run(exercise(args.url, settings.mcp_token, args.physical, simulated=False,
                                     wait_s=settings.capture_ms / 1000 + 5))
    except (ValueError, OSError, KeyError, TimeoutError) as error:
        parser.exit(1, f"Checklist reBot: {error}\n")


if __name__ == "__main__":
    main()
