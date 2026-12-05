"""Drive the interactive hardware simulator through the real MCP and device APIs."""

import asyncio
from collections import deque
from pathlib import Path
import socket
import sys

import httpx
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def test_three_views_with_camera_swap_and_terminal_approval():
    async def exercise(port):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "adapters.sim", "--port", str(port),
            cwd=Path(__file__).resolve().parents[1], stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        output = deque(maxlen=30)

        async def read_until(prefix):
            while line := await process.stdout.readline():
                decoded = line.decode().strip()
                output.append(decoded)
                if decoded.startswith(prefix):
                    return decoded.removeprefix(prefix)
            raise AssertionError(f"Simulator exited before printing {prefix!r}")

        async def type_command(command):
            process.stdin.write((command + "\n").encode())
            await process.stdin.drain()

        try:
            async with asyncio.timeout(40):
                has_arm = not (await read_until("SIMULATED rebot-arm-01: ")).startswith("not started")
                token_path = await read_until("Bearer token file: ")
                auth = {"Authorization": f"Bearer {Path(token_path).read_text().strip()}"}
                async with (
                    httpx2.AsyncClient(headers=auth, trust_env=False) as client,
                    streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=client) as streams,
                    ClientSession(*streams) as session,
                ):
                    await session.initialize()

                    async def call(tool, **payload):
                        result = await session.call_tool(tool, payload)
                        assert not result.is_error, result.structured_content
                        return result.structured_content

                    async def wait_for(query, predicate):
                        while True:
                            result = await query()
                            if predicate(result):
                                return result
                            await asyncio.sleep(0.05)

                    async def inventory():
                        result = await call("physical_list")
                        return {device["device_id"]: device for device in result["devices"]}

                    # rebot-arm-01 is the seeed_arm DM follower; it needs the pinned Seeed SDK (sdk_setup).
                    expected = {"pinecone-01", "stick-01"} | ({"rebot-arm-01"} if has_arm else set())
                    def ready(result):
                        arm = result.get("rebot-arm-01", {"capabilities": []})["capabilities"]
                        return expected <= result.keys() and all(cap["health"] == "ready" for cap in arm)
                    devices = await wait_for(inventory, ready)
                    assert set(devices) == expected
                    assert all(device["simulated"] for device in devices.values())
                    operator = {"Authorization": "Bearer " + Path(token_path).with_name("operator-token").read_text().strip()}
                    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers=operator, trust_env=False) as console:
                        if "rebot-arm-01" in devices:
                            arm = {cap["name"]: cap for cap in devices["rebot-arm-01"]["capabilities"]}
                            assert len(arm) == 17 and all(cap["declared_by_device"] for cap in arm.values())
                            assert "wave" in arm["arm.gesture.v1"]["input_schema"]["properties"]["name"]["enum"]
                            assert arm["arm.nudge.v1"]["input_schema"]["properties"]["direction"]["enum"]
                            manual = (await console.post("/api/operator/invoke", json=dict(
                                device_id="rebot-arm-01", capability="arm.nudge.v1", arguments={"direction": "up", "cm": 1},
                                idempotency_key="console-nudge"))).json()
                            assert manual.get("mission_created"), manual
                        else:
                            manual = (await console.post("/api/operator/invoke", json=dict(
                                device_id="stick-01", capability="ui.display.v1", arguments={"text": "Console"},
                                idempotency_key="console-display"))).json()
                            assert manual.get("mission_created"), manual
                    # The agent's mission replaces the console session instead of failing with MISSION_BUSY.
                    mission = await call("physical_execute", action="mission.create", idempotency_key="create",
                                         mode="simulation", template_id="document_three_views",
                                         fixture_id="three_faces_v1", goal_text="Verify hardware-free rehearsal")
                    mission_id = mission["mission_id"]

                    async def capture(name, view):
                        action = await call("physical_execute", action="capability.invoke", idempotency_key=view,
                                            mission_id=mission_id, device_id=name,
                                            connection_epoch=devices[name]["connection_epoch"],
                                            capability="vision.capture.v1", arguments={"target_view": view, "verify_view": True})

                        async def status():
                            result = await call("physical_status", operation_id=action["operation_id"])
                            return result["snapshot"]

                        terminal = await wait_for(status, lambda snapshot: snapshot["state"] not in {"accepted", "running"})
                        assert terminal["state"] == "succeeded", terminal
                        assert terminal["result"]["validation"]["accepted"], terminal

                    await capture("pinecone-01", "front")
                    await type_command("plug pinecone-02")
                    devices = await wait_for(inventory, lambda result: "pinecone-02" in result)
                    assert devices["pinecone-02"]["simulated"]
                    await capture("pinecone-02", "side")
                    await type_command("unplug pinecone-01")
                    await wait_for(inventory, lambda result: "pinecone-01" not in result)
                    await type_command("view pinecone-02 back")
                    await type_command("status")
                    await read_until("pinecone-02 plugged back")
                    await capture("pinecone-02", "back")

                    approval = await call("physical_execute", action="mission.request_approval",
                                          idempotency_key="approve", mission_id=mission_id, device_id="stick-01")

                    async def approval_status():
                        return (await call("physical_status", operation_id=approval["operation_id"]))["snapshot"]

                    await wait_for(approval_status, lambda result: result["state"] == "succeeded")
                    await read_until("SIMULATED stick-01: Approve")
                    await type_command("approve")

                    async def mission_status():
                        return (await call("physical_status", mission_id=mission_id))["snapshot"]

                    completed = await wait_for(mission_status, lambda result: result["status"] == "completed")
                    assert set(completed["accepted_views"]) == {"front", "side", "back"}
                    assert all(evidence["simulated"] for evidence in completed["evidences"])
                    assert {item["target_view"]: item["device_id"] for item in completed["evidences"]} == {
                        "front": "pinecone-01", "side": "pinecone-02", "back": "pinecone-02",
                    }

                    await type_command("plug pinecone-01")
                    reconnected = await wait_for(inventory, lambda result: "pinecone-01" in result)
                    assert (
                        reconnected["pinecone-01"]["connection_epoch"]
                        > devices["pinecone-01"]["connection_epoch"]
                    )
                    watch = await call("physical_when", action="create", when={
                        "device_id": "pinecone-01", "capability": "vision.detect.v1",
                        "predicate": {"type": "object_disappears", "label": "bottle"},
                    }, then=[{"device_id": "pinecone-01", "capability": "vision.capture.v1"}], every_s=1)

                    async def rule():
                        listed = await call("physical_when", action="list", rule_id=watch["rule"]["rule_id"])
                        return listed["rules"][0]

                    await wait_for(rule, lambda item: item["ready"])
                    await type_command("object pinecone-01 bottle absent")
                    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers=operator, trust_env=False) as console:
                        async def alerts():
                            return (await console.get("/api/operator/state")).json()["rule_alerts"]

                        alerts = await wait_for(alerts, lambda items: items and items[0]["payload"]["evidence_id"])
                        event = alerts[0]["payload"]
                        assert event["rule_id"] == watch["rule"]["rule_id"]
                        photo = await console.get(f"/api/operator/evidence/{event['evidence_id']}")
                        assert photo.status_code == 200 and photo.content.startswith(b"\xff\xd8")
        except (AssertionError, TimeoutError) as error:
            raise AssertionError(f"Simulator output:\n" + "\n".join(output)) from error
        finally:
            if process.returncode is None:
                try:
                    await type_command("quit")
                    await asyncio.wait_for(process.wait(), 5)
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    if process.returncode is None:
                        process.kill()
                    await process.wait()

    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
    asyncio.run(exercise(port))
