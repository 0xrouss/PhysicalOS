"""StickS3 voice demo over USB, Wi-Fi or Bluetooth LE, with Mac input and speaker."""

import argparse
import asyncio
import base64
import binascii
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from functools import partial
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from dotenv import load_dotenv
import httpx
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from . import agent, audio
from .memory import BRIEF_TURNS, Conversation, summary
from .openclaw_acp import connect as connect_openclaw
from .stick_ble import BleConfig, connect_ble, decode_pcmu, load_bleak
from .stick_network import IDLE_TIMEOUT, WifiConfig, wifi_listener


MODEL = Path.home() / ".cache/whisper/ggml-small.bin"
LOCK = Path("/tmp/sticks3-usb.lock")
EVENT_PATH = "/api/operator/voice-events"
INPUT_PATH = "/api/operator/voice-input"


class McpLink:
    """Own the MCP session in one task and reopen it when PhysicalOS restarts.

    The streamable HTTP client must be entered and exited in the same task, so turns
    ask this task for a fresh session instead of reconnecting themselves.
    """

    def __init__(self, url, client):
        self.url, self.client = url, client
        self.session = None
        self.ready, self.broken = asyncio.Event(), asyncio.Event()

    async def run(self):
        while True:
            try:
                async with (streamable_http_client(self.url, http_client=self.client) as streams,
                            ClientSession(*streams) as session):
                    await session.initialize()
                    self.session = session
                    self.ready.set()
                    await self.broken.wait()
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - the server may be down or restarting
                if self.session is not None:
                    print(f"PhysicalOS MCP reconnecting ({type(error).__name__})", file=sys.stderr, flush=True)
            self.ready.clear()
            self.broken.clear()
            self.session = None
            await asyncio.sleep(0.5)

    async def get(self, timeout=15):
        await asyncio.wait_for(self.ready.wait(), timeout)
        return self.session

    def reset(self, session):
        if self.session is session:
            self.ready.clear()
            self.broken.set()


class Bridge:
    def __init__(self, args, http, session, warm=None, link=None):
        self.args = args
        self.http = http
        self.session = session
        self.warm = warm
        self.link = link
        self.devices = []
        # The StickS3 and the console share one body: run their turns one after another, never as two missions.
        self.lock = asyncio.Lock()
        # ...and one conversation, so «otra vez» or «esa foto» work whichever of the two heard the last turn.
        self.memory = Conversation()
        self.turn_actions = []

    async def publish(self, turn_id, language, stage, text, **details):
        event = dict(turn_id=turn_id, language=language, type="voice." + stage,
                     text=text[:700], details=details)
        (await self.http.post(EVENT_PATH, json=event)).raise_for_status()
        print(json.dumps(event, ensure_ascii=False), flush=True)

    async def call(self, name, **arguments):
        if self.link is None:
            return await agent.call(self.session, name, **arguments)
        session = await self.link.get()
        try:
            return await agent.call(session, name, **arguments)
        except agent.PhysicalError:
            raise
        except Exception as error:  # noqa: BLE001 - "Session not found" after a restart, or a dropped transport
            print(f"PhysicalOS MCP call failed ({type(error).__name__}); reconnecting", file=sys.stderr, flush=True)
            self.link.reset(session)
            # Idempotency keys make repeating the same call safe.
            return await agent.call(await self.link.get(), name, **arguments)

    async def operations(self, mission_id, since, publish, turn_prefix=None):
        status = await self.call("physical_status", mission_id=mission_id, after_event_id=since)
        states = []
        for event in status["events"]:
            if event["type"] == "operation.accepted":
                operation = (await self.call("physical_status", operation_id=event["operation_id"]))["snapshot"]
                key = operation.get("idempotency_key", "")
                if key.startswith("rule_") or turn_prefix and not key.startswith(turn_prefix):
                    continue
                await publish("decision", operation["capability"], backend="openclaw",
                              device_id=operation["device_id"], arguments=operation["arguments"])
                await publish("action", operation["capability"], **{
                    field: operation[field] for field in
                    ("device_id", "operation_id", "capability", "arguments", "state")
                })
                states.append(operation)
        return states, status["next_event_id"]

    async def openclaw_turn(self, text, language, mission, turn_id, publish, metrics=None, on_confirmed=None,
                            resolved=None, history=None):
        mission_id = mission["mission_id"]
        cursor = mission["next_event_id"]
        history = self.memory.prompt() if history is None else history
        if self.warm:
            devices = self.devices
            if resolved and not any(d["device_id"] == resolved["device_id"] for d in devices):
                devices = await self.inventory()
            prompt = agent.warm_prompt(text, language, devices, turn_id, mission_id, history, resolved,
                                       self.args.profile)
            running = asyncio.create_task(self.warm.turn(prompt, metrics))
        else:
            if resolved:
                history += (f"This phrase refers to the conversation ({resolved['reason']}): invoke "
                            f"{resolved['capability']} on {resolved['device_id']} with arguments "
                            f"{json.dumps(resolved['arguments'], separators=(',', ':'))}.\n")
            running = asyncio.create_task(agent.openclaw(
                text, language, mission_id, turn_id, self.args.openclaw_agent,
                self.args.profile, self.args.openclaw_local, history,
            ))
        operations = []
        snapshots = {}
        deadline = monotonic() + self.openclaw_timeout()
        try:
            while True:
                await asyncio.wait({running}, timeout=0.25)
                if not operations and not running.done() and monotonic() > deadline:
                    # The finally below cancels the agent; the caller cancels this mission before any fallback.
                    raise TimeoutError("OpenClaw did not act in time")
                prefix = f"voice:{turn_id}:" if mission.get("borrowed") else None
                latest, cursor = await self.operations(mission_id, cursor, publish, prefix)
                operations.extend(latest)
                if latest and self.warm and not snapshots:
                    first = await self.wait_operation(latest[0]["operation_id"])
                    snapshots[first["operation_id"]] = first
                    if first["state"] == "succeeded":
                        # One action per order: the bridge reports this result itself, so stop the model before it
                        # repeats the call (MiniCPM5 ran a second, empty detection and reported that one).
                        if on_confirmed:
                            on_confirmed(agent.result_reply(first, language, self.args.profile))
                        break
                if running.done():
                    break
            said = None
            if running.done():
                try:
                    said = await running
                except (agent.ToolError, TimeoutError):
                    if not operations:
                        raise
            if operations:
                for operation in operations:
                    if operation["operation_id"] not in snapshots:
                        snapshots[operation["operation_id"]] = await self.wait_operation(operation["operation_id"])
                # A retry never hides a result that found something.
                snapshot = agent.best_snapshot(list(snapshots.values()))
                if metrics is not None and snapshot["finished_at"]:
                    metrics["action_ms"] = round((
                        datetime.fromisoformat(snapshot["finished_at"]) -
                        datetime.fromisoformat(snapshot["created_at"])
                    ).total_seconds() * 1000)
                return agent.result_reply(snapshot, language, self.args.profile)
            reply = said[0] if isinstance(said, tuple) else said
            await publish("decision", "No device action", backend="openclaw", agent_reply=str(reply or "")[:300])
            raise agent.NoAction(str(reply or ""))
        finally:
            if not running.done():
                running.cancel()
                with suppress(asyncio.CancelledError):
                    await running

    def fallback_backend(self):
        """The plan B agent when OpenClaw or its model provider cannot answer."""
        choice = getattr(self.args, "fallback", "none")
        if choice == "auto":
            return "llm" if agent.llm_configured() else "offline"
        return None if choice == "none" else choice

    async def choose(self, text, language, turn_id, publish, metrics=None, on_text=None, on_confirmed=None):
        backend = self.args.agent
        discovery = agent.discovery(text)
        if not discovery and agent.is_stop(text):
            # Safety: stop the arm at once, without waiting for (or depending on) a language model.
            cancelled = {}
            with suppress(agent.ToolError, TimeoutError, OSError):
                cancelled = await asyncio.wait_for(
                    self.call("physical_when", action="cancel", idempotency_key=f"voice:{turn_id}:stop"), 0.75,
                )
            if cancelled.get("cancelled") and not any(
                agent.supports(device, "arm.stop.v1", {}) for device in await self.inventory()
            ):
                return agent.localized(language, "He parado la vigilancia.", "I stopped watching.", "已停止监视。")
            return await self.decide(text, language, turn_id, publish, metrics, backend="safety")
        if not discovery and agent.stops_live(text):
            await publish("decision", "Stop live", live="stop")
            return agent.localized(language, "He cerrado la vista en directo.", "I closed the live view.", "已关闭实时画面。")
        if not discovery and (action := agent.rule_intent(text)):
            return await self.rule_turn(text, language, turn_id, publish, metrics, action)
        if backend == "openclaw" and not discovery and agent.camera_shortcut(text):
            return await self.decide(text, language, turn_id, publish, metrics, backend="catalog")
        fallback = self.fallback_backend() if backend == "openclaw" else None
        if fallback and (getattr(self, "gateway_down", False) or not await agent.model_reachable()):
            # Without the model provider (no Internet at the venue) a turn would hang until the timeout.
            if metrics is not None:
                metrics["fallback"] = "gateway_down" if getattr(self, "gateway_down", False) else "model_unreachable"
            reply = await self.decide(text, language, turn_id, publish, metrics, backend=fallback, key=f"voice:{turn_id}:fallback")
            return agent.localized(language, "Modo local. ", "Local mode. ") + reply

        try:
            return await self.decide(text, language, turn_id, publish, metrics, on_text, on_confirmed)
        except agent.NoAction as no_action:
            if discovery:
                return await self.decide(text, language, turn_id, publish, metrics, backend="inventory")
            # MiniCPM5 sometimes answers a clear command without calling the tool (for example with NO_REPLY).
            command = agent.clear_command(text)
            said = agent.usable_reply(str(no_action))
            if command or (agent.refers(text) and not agent.question(text)):
                devices = await self.inventory()
                if ((command and agent.offline_choice(text, devices))
                        or agent.referenced_choice(text, self.memory, devices)):
                    if metrics is not None:
                        metrics["fallback"] = "openclaw_no_action"
                    return await self.decide(text, language, turn_id, publish, metrics, backend="catalog",
                                             key=f"voice:{turn_id}:catalog")
                if said and said.endswith(("?", "？")):
                    return said
                if gap := agent.reference_gap(text, self.memory, devices, language):
                    return gap[0]
            if said and not command:
                return said
            if command:
                return agent.localized(
                    language, "No pude confirmar una acción del dispositivo: no se ejecutó ninguna operación.",
                    "I could not confirm a device action: no operation ran.", "未能确认设备操作，设备没有执行任何操作。")
            return agent.localized(language, "No te he entendido bien. ¿Qué quieres que haga?",
                                   "I didn't quite get that. What would you like me to do?",
                                   "我没听清楚。你想让我做什么？")
        except (agent.ToolError, TimeoutError, OSError) as error:
            if discovery:
                return await self.decide(text, language, turn_id, publish, metrics, backend="inventory")
            if not fallback or isinstance(error, agent.PhysicalError):
                raise
            agent.model_failed()
            print(f"OpenClaw failed ({type(error).__name__}: {error}); falling back to {fallback}", file=sys.stderr, flush=True)
            if metrics is not None:
                metrics["fallback"] = type(error).__name__
            reply = await self.decide(text, language, turn_id, publish, metrics, backend=fallback, key=f"voice:{turn_id}:fallback")
            return agent.localized(language, "Modo local. ", "Local mode. ") + reply

    async def rule_turn(self, text, language, turn_id, publish, metrics, action):
        key = f"voice:{turn_id}:rule"
        if action == "list":
            state = await self.call("physical_when", action="list")
            await publish("decision", "physical_when", active_rules=len(state["rules"]))
            return agent.rules_reply(state["rules"], language)
        if action == "cancel":
            words = agent.normalized(text).strip(" .!?¿¡")
            words = re.sub(r"^(?:por favor|please)[, ]+|[, ]+(?:por favor|please)$", "", words)
            arguments = {}
            if not agent.stops_watching(text) and not re.search(r"\b(?:todas|all)\b", words):
                state = await self.call("physical_when", action="list")
                rules = state["rules"]
                if not rules:
                    return agent.rules_reply(rules, language)
                if len(rules) == 1 and re.fullmatch(r"(?:cancela|desactiva) (?:la )?regla|cancel (?:the )?rule", words):
                    arguments["rule_id"] = rules[0]["rule_id"]
                else:
                    return agent.localized(language, "Pulsa Cancel en la regla que quieras parar.",
                                           "Press Cancel on the rule you want to stop.", "请点击目标规则旁的取消按钮。")
            receipt = await self.call("physical_when", action="cancel", idempotency_key=key, **arguments)
            await publish("decision", "physical_when", cancelled=receipt["cancelled"])
            if receipt["cancelled"]:
                return agent.localized(language, "He parado la vigilancia.", "I stopped watching.", "已停止监视。")
            return agent.localized(language, "No había reglas activas.", "There were no active rules.", "没有活动规则。")

        reply = None
        if self.args.agent == "openclaw":
            prompt = agent.rule_prompt(text, language, await self.inventory(), key, self.args.profile)
            try:
                if self.warm:
                    reply = await asyncio.wait_for(self.warm.turn(prompt, metrics if metrics is not None else {}),
                                                   self.openclaw_timeout())
                else:
                    reply, _ = await asyncio.wait_for(agent.openclaw(
                        text, language, None, turn_id, self.args.openclaw_agent,
                        self.args.profile, self.args.openclaw_local, prompt=prompt,
                    ), self.openclaw_timeout())
            except (agent.ToolError, TimeoutError, OSError):
                # A tool may have succeeded even if the model failed while composing its acknowledgement.
                pass
        state = await self.call("physical_when", action="list", idempotency_key=key)
        if rule := (state.get("receipt") or {}).get("rule"):
            has_alert = any("say" in item for item in rule["then"])
            if agent.requests_rule_alert(text) and not has_alert:
                await self.call("physical_when", action="cancel", rule_id=rule["rule_id"], idempotency_key=f"{key}:cancel")
                return agent.localized(language, "No pude configurar el aviso y cancelé la regla.",
                                       "I couldn't set up the alert, so I cancelled the rule.", "未能设置语音提醒，已取消该规则。")
            if agent.open_vocabulary_rule(text) and rule["when"]["capability"] != agent.DESCRIBE:
                await self.call("physical_when", action="cancel", rule_id=rule["rule_id"], idempotency_key=f"{key}:cancel")
                return agent.localized(language, "No pude configurar esa condición visual y cancelé la regla.",
                                       "I couldn't set up that visual condition, so I cancelled the rule.",
                                       "未能设置该视觉条件，已取消规则。")
            when = rule["when"]
            direction = agent.visual_transition(text) if when["capability"] == agent.DESCRIBE else None
            if direction and when["predicate"]["transition"] != direction:
                await self.call("physical_when", action="cancel", rule_id=rule["rule_id"], idempotency_key=f"{key}:cancel")
                options = {field: rule[field] for field in ("then", "every_s", "cooldown_s", "once", "language", "expires_in_s")}
                corrected = {**when, "predicate": {**when["predicate"], "transition": direction}}
                replacement = await self.call("physical_when", action="create", when=corrected,
                                              idempotency_key=f"{key}:correct", **options)
                rule = replacement["rule"]
            await publish("decision", "physical_when", backend="openclaw", rule_id=rule["rule_id"], arguments=rule)
            if has_alert:
                return agent.localized(language, "Regla creada. Te avisaré cuando se cumpla.",
                                       "Rule created. I'll let you know when it triggers.", "规则已创建，触发时我会提醒你。")
            return agent.localized(language, "Regla creada.", "Rule created.", "规则已创建。")
        if reply and reply.rstrip().endswith(("?", "？")):
            return reply
        return agent.localized(language, "No pude confirmar que se creara la regla.",
                               "I could not confirm that the rule was created.", "无法确认规则已创建。")

    async def decide(self, text, language, turn_id, publish, metrics=None, on_text=None, on_confirmed=None,
                     backend=None, key=None):
        profile = self.args.profile
        backend = backend or self.args.agent
        key = key or f"voice:{turn_id}"
        history = self.memory.prompt()
        if metrics is not None:
            metrics["memory_turns"] = len(self.memory.turns)
        discovery = agent.discovery(text)
        remembered = agent.recall(text) and self.memory.turns and not agent.action_request(text)
        if not discovery and (remembered or agent.small_talk(text)):
            # Greetings, thanks, "can you hear me?", "what did you see before?": a short answer, no mission.
            await publish("decision", "conversation", backend=backend)
            if backend == "openclaw" and self.warm:
                reply = await asyncio.wait_for(
                    self.warm.turn(agent.chat_prompt(text, language, history), metrics, on_text),
                    self.openclaw_timeout())
                if reply := agent.usable_reply(reply):
                    return reply
            return agent.recall_reply(self.memory, language) if remembered else agent.chat_reply(text, language)
        if discovery:
            if backend == "openclaw":
                if self.warm:
                    prompt = agent.warm_prompt(text, language, [], turn_id, mode=profile)
                    receipt = metrics if metrics is not None else {}
                    # Wait for the tool result before speaking any of the model's reply.
                    reply = await asyncio.wait_for(self.warm.turn(prompt, receipt), self.openclaw_timeout())
                    tools = receipt.get("successful_tool_names", [])
                else:
                    reply, tools = await asyncio.wait_for(agent.openclaw(
                        text, language, None, turn_id, self.args.openclaw_agent, profile, self.args.openclaw_local,
                    ), self.openclaw_timeout())
                if "physical_os__physical_list" not in tools or not (reply := agent.usable_reply(reply)):
                    raise agent.NoAction("OpenClaw did not confirm a live inventory read with an answer")
                await publish("decision", "physical_list", backend=backend)
                return reply
            devices = await self.inventory()
            await publish("decision", "physical_list", backend="inventory")
            return agent.inventory_reply(devices, language, text)

        resolved = None
        refers = bool(self.memory.turns) and not agent.wants_live(text) and agent.refers(text)
        if refers:
            # «Otra vez», «la última que has dicho», «esa foto»: the call it means, from the conversation.
            resolved = agent.referenced_choice(text, self.memory, self.devices or await self.inventory())
            if resolved is None and self.devices:
                resolved = agent.referenced_choice(text, self.memory, await self.inventory())
        if metrics is not None and resolved:
            metrics["reference"] = resolved["reason"]
        if resolved or (self.devices and agent.offline_choice(text, self.devices)):
            # The call is known already: the whole history would only add model time (about 70 ms a turn).
            history = self.memory.prompt(BRIEF_TURNS)
        if refers and not resolved and (
                gap := agent.reference_gap(text, self.memory, await self.inventory(), language)):
            reply, note = gap
            if note is None or backend != "openclaw":
                # «Con la otra cámara» with one camera: say so instead of guessing another action.
                await publish("decision", "No device action", backend="memory")
                return reply
            history += note

        if not resolved and agent.wants_photo_and_detect(text) and (pair := agent.photo_and_detect(text, await self.inventory())):
            # «Haz una foto y dime qué ves»: the photo, then a detection, both direct catalog calls.
            await publish("decision", "vision.capture.v1 + vision.detect.v1", backend="catalog")
            mission = await self.open_mission(key, profile, text)
            try:
                devices = {device["device_id"]: device for device in await self.inventory()}
                replies = []
                for index, choice in enumerate(pair):
                    snapshot = await self.run_invoke(mission["mission_id"], f"{key}:invoke{index or ''}",
                                                     choice["capability"], devices[choice["device_id"]],
                                                     choice["arguments"], publish)
                    replies.append(agent.result_reply(snapshot, language, profile))
                    if snapshot["state"] != "succeeded":
                        break
                return " ".join([replies[0], *(r.removeprefix(agent.localized(language, "Simulación: ", "Simulation: "))
                                              for r in replies[1:])])
            finally:
                if not mission.get("borrowed"):
                    await self.call("physical_execute", action="mission.cancel", idempotency_key=f"{key}:close",
                                    mission_id=mission["mission_id"], reason="Voice turn ended")

        if backend != "openclaw":
            if not resolved and backend == "llm" and not agent.wants_live(text):
                choice = await agent.llm_choice(text, self.inventory)
                devices = await self.inventory(capability=choice["capability"]) if choice and choice.get("capability") else []
            else:
                devices = await self.inventory()
                choice = resolved or agent.offline_choice(text, devices)
            if not choice or not choice.get("capability"):
                await publish("decision", "No device action", backend=backend)
                return agent.localized(
                    language, "La acción solicitada no está disponible.", "The requested action is unavailable."
                )
            name, arguments = choice["capability"], choice["arguments"]
            requested_id = choice.get("device_id")
            device = next((d for d in devices if (
                requested_id is None or requested_id == d["device_id"]
            ) and agent.supports(d, name, arguments)), None)
            if device is None:
                raise agent.ToolError("Selected provider is unavailable")
            await publish("decision", name, backend=backend, device_id=device["device_id"], arguments=arguments)

        mission = await self.open_mission(key, profile, text)
        mission_id = mission["mission_id"]
        try:
            if backend == "openclaw":
                return await self.openclaw_turn(text, language, mission, turn_id, publish, metrics, on_confirmed,
                                                resolved, history)
            return await self.invoke(mission_id, key, name, device, arguments, publish, language)
        finally:
            if not mission.get("borrowed"):
                await self.call("physical_execute", action="mission.cancel", idempotency_key=f"{key}:close",
                                mission_id=mission_id, reason="Voice turn ended")

    async def open_mission(self, key, profile, text):
        create = dict(action="mission.create", idempotency_key=f"{key}:mission", template_id="document_three_views",
                      fixture_id="three_faces_v1", mode=profile, goal_text=agent.VOICE_GOAL + text)
        try:
            return await self.call("physical_execute", **create)
        except agent.PhysicalError as error:
            stale = error.detail.get("mission_id")
            if error.code != "MISSION_BUSY" or not stale:
                raise
            # A bridge stopped mid-turn leaves its mission open; close only another voice turn's mission.
            status = await self.call("physical_status", mission_id=stale)
            mission = status["snapshot"]
            if mission.get("shared_with_rules") and mission["status"] == "active":
                return {"mission_id": stale, "next_event_id": status["next_event_id"], "borrowed": True}
            if not mission["goal_text"].startswith(agent.VOICE_GOAL):
                raise
            print(f"Closing the unfinished voice mission {stale}", file=sys.stderr, flush=True)
            await self.call("physical_execute", action="mission.cancel", idempotency_key=f"{key}:stale",
                            mission_id=stale, reason="Unfinished voice turn")
            return await self.call("physical_execute", **create)

    def openclaw_timeout(self):
        return getattr(self.args, "openclaw_timeout", None) or (15 if self.warm else 35)

    async def inventory(self, **filters):
        return [
            device for device in (await self.call("physical_list", online_only=True, **filters))["devices"]
            if device["simulated"] == (self.args.profile == "simulation")
        ]

    async def refresh_inventory(self):
        while True:
            await asyncio.sleep(10)
            try:
                self.devices = await self.inventory()
            except Exception:  # noqa: BLE001 - keep refreshing while PhysicalOS restarts
                self.devices = []

    async def invoke(self, mission_id, key, name, device, arguments, publish, language):
        snapshot = await self.run_invoke(mission_id, f"{key}:invoke", name, device, arguments, publish)
        return agent.result_reply(snapshot, language, self.args.profile)

    async def run_invoke(self, mission_id, idempotency_key, name, device, arguments, publish):
        device_id = device["device_id"]
        operation = await self.call(
            "physical_execute", action="capability.invoke", idempotency_key=idempotency_key,
            mission_id=mission_id, device_id=device_id, connection_epoch=device["connection_epoch"],
            capability=name, arguments=arguments,
        )
        operation_id = operation["operation_id"]
        await publish("action", name, capability=name, device_id=device_id, arguments=arguments,
                      operation_id=operation_id, state=operation["state"])
        return await self.wait_operation(operation_id)

    async def wait_operation(self, operation_id):
        cursor = 0
        async with asyncio.timeout(28):
            while True:
                status = await self.call("physical_status", operation_id=operation_id, after_event_id=cursor, wait_ms=800)
                cursor = status["next_event_id"]
                snapshot = status["snapshot"]
                if snapshot["state"] in agent.TERMINAL:
                    if not any(a.get("operation_id") == operation_id for a in self.turn_actions):
                        self.turn_actions.append(dict(summary(snapshot), operation_id=operation_id))
                    return snapshot

    async def turn(self, *, text=None, pcm=None, send=None, reply_path=None, origin=None, speak=True,
                   mac_speaker=False):
        async with self.lock:
            await self._turn(text=text, pcm=pcm, send=send, reply_path=reply_path,
                             origin=origin or ("stick" if send else "mac"), speak=speak, mac_speaker=mac_speaker)

    async def _turn(self, *, text, pcm, send, reply_path, origin, speak, mac_speaker=False):
        turn_id = str(uuid4())
        language = "en" if self.args.language == "auto" else self.args.language
        stick_audio = send is not None and not (mac_speaker or getattr(self.args, "mac_speaker", False))
        if self.memory.expire():
            print("Voice conversation expired after ten quiet minutes", flush=True)
        self.turn_actions = []
        started = monotonic()
        metrics = {}

        async def publish(stage, message, **details):
            await self.publish(turn_id, language, stage, message, **details)

        with tempfile.TemporaryDirectory(prefix="physicalos-voice-") as tmp:
            directory = Path(tmp)
            speech = []
            saved = []
            first_sentence = ""

            def queue_speech(message):
                if self.args.no_speech or not speak or not message:
                    return
                previous = speech[-1] if speech else None

                async def play():
                    start = monotonic()
                    wav = await asyncio.to_thread(audio.speak, message, language)
                    metrics["tts_ms"] = round((monotonic() - start) * 1000)
                    metrics.setdefault("first_tts_ms", metrics["tts_ms"])
                    metrics["ready_ms"] = round((monotonic() - started) * 1000)
                    if previous:
                        await previous
                    if stick_audio:
                        await send("audio_begin", length=len(wav))
                        for offset in range(0, len(wav), 768):
                            await send("audio", data=base64.b64encode(wav[offset:offset + 768]).decode())
                        await send("audio_end")
                        metrics.setdefault("first_voice_ms", round((monotonic() - started) * 1000))
                        # The firmware finishes playing this WAV before reading the next one.
                        await asyncio.sleep(audio.duration(wav))
                    elif reply_path:
                        saved.append(wav)
                    else:
                        path = directory / "reply.wav"
                        path.write_bytes(wav)
                        process = await asyncio.create_subprocess_exec("afplay", path)
                        metrics.setdefault("first_voice_ms", round((monotonic() - started) * 1000))
                        try:
                            if await process.wait() != 0:
                                raise OSError("afplay failed")
                        finally:
                            if process.returncode is None:
                                process.terminate()
                                await process.wait()
                    metrics.setdefault("first_voice_ms", round((monotonic() - started) * 1000))

                speech.append(asyncio.create_task(play()))

            def stream_text(value):
                nonlocal first_sentence
                if first_sentence or value.startswith(agent.INTERRUPTION):
                    return
                end = re.search(r"[.!?](?=\s|$)", value)
                if end and len(value[:end.end()].split()) >= 3:
                    first_sentence = " ".join(value[:end.end()].split())
                    queue_speech(first_sentence)

            def speak_confirmed(value):
                nonlocal first_sentence
                first_sentence = value
                queue_speech(value)

            try:
                if pcm is not None:
                    if not audio.MIN_BYTES <= len(pcm) <= audio.MAX_BYTES or len(pcm) % 2:
                        raise ValueError("Invalid audio length")
                    if send:
                        await send("transcribing")
                    text, detected = await asyncio.to_thread(audio.transcribe, pcm, self.args.model, self.args.language)
                    language = agent.spoken_language(detected)
                    metrics["whisper_ms"] = round((monotonic() - started) * 1000)
                if self.args.language == "auto":
                    # Answer in the speaker's language: Whisper's guess for audio, the words themselves for text.
                    guess = agent.text_language(text, self.memory.language or language)
                    if pcm is None or guess == "zh" or (language == "en" and guess == "es"):
                        language = guess
                text = " ".join((text or "").split())[:500]
                if not text:
                    raise ValueError("No speech recognized")
                await publish("transcription", text, source="audio" if pcm is not None else "text", origin=origin,
                              **metrics)
                if send:
                    await send("thinking")
                if (self.warm and agent.rule_intent(text) not in {"list", "cancel"} and not agent.is_stop(text)
                        and not agent.stops_live(text)
                        and not agent.small_talk(text) and not agent.discovery(text) and not agent.recall(text)):
                    queue_speech(agent.localized(language, "Vale, un momento.", "Okay, one moment.", "好的，请稍等。"))
                recognized = monotonic()
                reply = await self.choose(text, language, turn_id, publish, metrics, stream_text, speak_confirmed)
                metrics["agent_ms"] = round((monotonic() - recognized) * 1000)
                reply = " ".join(reply.split())[:280]
            except asyncio.CancelledError:
                for task in speech:
                    task.cancel()
                await asyncio.gather(*speech, return_exceptions=True)
                await publish("response", agent.localized(language, "Cancelado.", "Canceled."), canceled=True,
                              origin=origin)
                raise
            except Exception as error:  # noqa: BLE001 - one failed turn must not stop the USB bridge
                print(f"{type(error).__name__}: {error}" if isinstance(error, agent.ToolError)
                      else type(error).__name__, file=sys.stderr)
                if isinstance(error, agent.PhysicalError) and error.code == "MISSION_BUSY":
                    reply = agent.localized(language, "Hay otra misión abierta. Ciérrala en la consola.",
                                            "Another mission is open. Close it in the console.")
                else:
                    reply = agent.localized(language, "No pude completar la solicitud.", "I could not complete the request.")
                metrics["error"] = True
            if text:
                self.memory.language = language
                self.memory.add(text, reply, [{k: v for k, v in a.items() if k != "operation_id"}
                                              for a in self.turn_actions])

            try:
                if send:
                    await send("reply", text=reply)
                remaining = reply.removeprefix(first_sentence).strip()
                queue_speech(remaining)
                if speech:
                    await asyncio.gather(*speech)
                if saved:
                    reply_path.write_bytes(audio.join_wavs(saved))
                metrics.setdefault("ready_ms", round((monotonic() - started) * 1000))
                await publish("response", reply, origin=origin, **metrics)
                if speech and not stick_audio and not reply_path:
                    print(f"playback_complete_ms={round((monotonic()-started)*1000)}", flush=True)
                if send:
                    await send("done")
            except asyncio.CancelledError:
                for task in speech:
                    task.cancel()
                await asyncio.gather(*speech, return_exceptions=True)
                raise
            except (OSError, subprocess.SubprocessError):
                metrics["tts_error"] = True
                await publish("response", reply, origin=origin, **metrics)
                if send:
                    await send("audio_error" if stick_audio else "done")


@asynccontextmanager
async def connections(args):
    headers = {"Authorization": "Bearer " + args.mcp_token}
    operator = {"Authorization": "Bearer " + args.operator_token}
    async with (
        httpx.AsyncClient(base_url=args.url, headers=operator, trust_env=False) as http,
        httpx2.AsyncClient(headers=headers, trust_env=False) as mcp,
        connect_openclaw(args.openclaw_warm, required=args.fallback == "none") as warm,
    ):
        link = McpLink(args.url + "/mcp", mcp)
        keeper = asyncio.create_task(link.run())
        tasks = [keeper]
        try:
            try:
                await link.get()
            except TimeoutError:
                raise RuntimeError(f"PhysicalOS MCP is not reachable at {args.url}/mcp") from None
            bridge = Bridge(args, http, None, warm, link)
            bridge.gateway_down = args.openclaw_warm and warm is None
            if warm:
                bridge.devices = await bridge.inventory()
                tasks.append(asyncio.create_task(bridge.refresh_inventory()))
                await warm_up(warm)
            yield bridge
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def warm_up(warm):
    """One throwaway model turn before the first order: the Gateway's first turn is ~5 s slower than the rest."""
    started = monotonic()
    try:
        metrics = {}
        await asyncio.wait_for(warm.turn("Reply with the single word OK. Do not call any tool.", metrics), 40)
    except (agent.ToolError, TimeoutError, OSError, ValueError) as error:
        print(f"OpenClaw warm-up failed ({type(error).__name__}); the first turn may be slower", file=sys.stderr, flush=True)
        return
    print(json.dumps({"openclaw_first_turn_ms": round((monotonic() - started) * 1000),
                      "tools": metrics.get("tool_names", [])}), flush=True)


async def serial_turns(bridge, port):
    import serial

    try:
        LOCK.mkdir()
    except FileExistsError:
        raise SystemExit(f"USB is in use ({LOCK}).")
    try:
        with serial.Serial(port, 115200, timeout=0.1, write_timeout=1, exclusive=True) as device:
            # App runs in the friendly REPL on the same open port used for its protocol.
            device.write(b"\x03\x03")
            await asyncio.sleep(0.2)
            device.reset_input_buffer()
            device.write(b"exec(open('/flash/physicalos_voice.py').read())\r\n")
            async def read():
                return await asyncio.to_thread(device.read, device.in_waiting or 1)

            async def write(frame):
                device.write(frame)
                await asyncio.sleep(0)

            try:
                await stick_turns(bridge, read, write, port)
            finally:
                device.write(b"\x03")
    finally:
        LOCK.rmdir()


async def stick_turns(bridge, read, write, address, *, wifi=False, ble=False):
    """Run Stick framing and voice turns on the selected byte stream."""
    reading, data, expected = None, bytearray(), 0
    upload_started = None
    max_bytes = audio.MAX_BYTES // 4 if ble else audio.MAX_BYTES
    active = None
    task = None
    buffer = b""
    deadline = monotonic() + 5
    ready = ble  # The BLE handshake already waited for VREADY.

    if ready:
        print(f"StickS3 ready on {address}", flush=True)

    def send_for(turn):
        async def send(phase, **fields):
            packet = json.dumps(dict(phase=phase, **fields), ensure_ascii=False).encode()
            await write(b"VOICE " + turn + b" " + base64.b64encode(packet) + b"\n")
        return send

    try:
        while True:
            if not ready and monotonic() > deadline:
                if wifi:
                    return
                raise RuntimeError("Stick voice script did not start. Upload it with mpremote.")
            chunk = await read()
            if (wifi or ble) and not chunk:
                return
            if task and task.done():
                await task
                task = None
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                line = line.strip()
                if line == b"VREADY":
                    ready = True
                    print(f"StickS3 ready on {address}", flush=True)
                elif ready and wifi and line == b"VPING":
                    await write(b"VPONG\n")
                elif ready and line.startswith(b"VBEGIN ") and not task:
                    parts = line.split()
                    if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
                        _, reading, size = parts
                        data.clear()
                        expected = int(size)
                        if ble:
                            upload_started = monotonic()
                elif reading and line.startswith(b"VA "):
                    try:
                        data.extend(base64.b64decode(line[3:], validate=True))
                        if len(data) > min(expected, max_bytes):
                            reading = None
                        elif ble:
                            await write(b"VACK " + reading + b" %d\n" % len(data))
                    except binascii.Error:
                        reading = None
                elif reading and line == b"VEND":
                    if len(data) == expected:
                        active = reading
                        if ble:
                            elapsed = round((monotonic() - upload_started) * 1000)
                            print(f"ble_upload_ms={elapsed} pcmu_bytes={len(data)}", flush=True)
                            task = asyncio.create_task(bridge.turn(pcm=decode_pcmu(data), send=send_for(active),
                                                                   mac_speaker=True))
                        else:
                            task = asyncio.create_task(bridge.turn(pcm=bytes(data), send=send_for(active)))
                    reading = None
                elif line.startswith(b"VCANCEL "):
                    canceled = line.split()[-1]
                    if canceled == reading:
                        reading = None
                    if task and canceled == active:
                        task.cancel()
                        with suppress(asyncio.CancelledError):
                            await task
                        task = None
            if len(buffer) > 4096:
                buffer = b""
    finally:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


async def wifi_session(bridge, reader, writer):
    async def read():
        return await asyncio.wait_for(reader.read(4096), IDLE_TIMEOUT)

    async def write(frame):
        writer.write(frame)
        await asyncio.wait_for(writer.drain(), IDLE_TIMEOUT)

    await stick_turns(bridge, read, write, "Wi-Fi", wifi=True)


async def wifi_turns(bridge, config):
    async with wifi_listener(config.host, config.port, config.token, partial(wifi_session, bridge)) as server:
        print(f"StickS3 Wi-Fi listening on {config.host}:{config.port}", flush=True)
        await server.serve_forever()


async def ble_turns(bridge, config, bleak):
    print(f"Searching for StickS3 BLE {config.name}", flush=True)
    last_error = None
    while True:
        try:
            async with connect_ble(config, bleak) as (read, write):
                last_error = None
                await stick_turns(bridge, read, write, "BLE", ble=True)
                print("StickS3 BLE disconnected. Reconnecting…", flush=True)
        except (bleak[2], OSError) as error:
            if str(error) != last_error:
                last_error = str(error)
                print(f"StickS3 BLE: {last_error}", file=sys.stderr, flush=True)
        await asyncio.sleep(2)


async def console_turns(bridge):
    """Take typed text and recordings from the PhysicalOS console and run them as turns, like the StickS3.

    Replies play on the Mac speaker (the Stick only plays the reply to its own button press).
    """
    announced = False
    while True:
        try:
            # The first poll returns at once, so the log says "ready" as soon as the console can reach this bridge.
            response = await bridge.http.get(INPUT_PATH + "/next", params={"wait_ms": 20000 if announced else 0},
                                             timeout=30)
            response.raise_for_status()
            item = response.json()["input"]
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - PhysicalOS may be restarting
            print(f"Console input unavailable ({type(error).__name__}); retrying", file=sys.stderr, flush=True)
            announced = False
            await asyncio.sleep(2)
            continue
        if not announced:
            print("Console voice input ready", flush=True)
            announced = True
        if not item:
            continue
        if item.get("reset"):
            # New mission in the console: the next phrase starts a new conversation.
            bridge.memory.reset()
            print("Voice conversation reset by a new mission", flush=True)
            continue
        pcm = None
        if item.get("audio"):
            try:
                pcm = await asyncio.to_thread(audio.decode_recording, base64.b64decode(item["audio"]), item.get("mime", ""))
            except (OSError, ValueError, binascii.Error, subprocess.SubprocessError) as error:
                print(f"Console recording unreadable ({type(error).__name__})", file=sys.stderr, flush=True)
                pcm = b""  # the turn answers that it could not complete the request
        try:
            await bridge.turn(text=item.get("text"), pcm=pcm, origin="console", speak=item.get("speak", True))
        except Exception as error:  # noqa: BLE001 - one bad turn must not stop the console input
            print(f"Console turn failed ({type(error).__name__})", file=sys.stderr, flush=True)


def capture_microphone(args):
    print(f"Recording {args.seconds:g}s from Mac input {args.mic_device}", flush=True)
    return subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "avfoundation", "-i", ":" + args.mic_device,
         "-t", str(args.seconds), "-ar", str(audio.RATE), "-ac", "1", "-f", "s16le", "-"],
        capture_output=True, check=True, timeout=args.seconds + 12,
    ).stdout


async def run(args):
    async with connections(args) as bridge:
        if args.text is not None:
            await bridge.turn(text=args.text, reply_path=args.reply_wav)
        elif args.wav:
            for source in args.wav:
                target = args.reply_wav
                if target and len(args.wav) > 1:
                    target = target / (source.stem + "-reply.wav")
                await bridge.turn(pcm=audio.wav_input(source), reply_path=target)
        elif args.mic:
            await bridge.turn(pcm=capture_microphone(args), reply_path=args.reply_wav)
        else:
            # The console stays usable next to the Stick: whoever speaks or types first goes first.
            tasks = [asyncio.create_task(console_turns(bridge))]
            if args.usb:
                tasks.append(asyncio.create_task(serial_turns(bridge, args.usb)))
            if args.wifi:
                tasks.append(asyncio.create_task(wifi_turns(bridge, args.wifi_config)))
            if args.ble:
                tasks.append(asyncio.create_task(ble_turns(bridge, args.ble_config, args.bleak)))
            try:
                await asyncio.gather(*tasks)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--text")
    inputs.add_argument("--wav", type=Path, action="append")
    inputs.add_argument("--mic", action="store_true")
    parser.add_argument("--usb", metavar="PORT")
    parser.add_argument("--wifi", action="store_true", help="listen for a StickS3 configured with stick_wifi setup")
    parser.add_argument("--ble", action="store_true", help="connect to a StickS3 configured with stick_ble setup")
    parser.add_argument("--console", action="store_true", help="take text and recordings from the PhysicalOS console")
    parser.add_argument("--mic-device", default="default")
    parser.add_argument("--seconds", default=4, type=float)
    parser.add_argument("--language", default="auto", choices=("auto", "es", "en", "zh"),
                        help="auto (default) answers in the language the speaker uses")
    parser.add_argument("--model", type=Path, default=MODEL)
    parser.add_argument("--profile", default=os.getenv("PHYSICAL_OS_PROFILE", "simulation"),
                        choices=("simulation", "physical"))
    parser.add_argument("--agent", default="openclaw", choices=("openclaw", "llm", "offline"))
    parser.add_argument("--openclaw-agent", default="main")
    parser.add_argument("--openclaw-local", action="store_true")
    parser.add_argument("--openclaw-warm", action="store_true", help="reuse a Gateway and stream over one OpenClaw ACP connection")
    parser.add_argument("--fallback", default="auto", choices=("auto", "llm", "offline", "none"),
                        help="agent used when OpenClaw or its model provider fails; auto picks llm when "
                             "VOICE_LLM_BASE_URL is set, otherwise the fixed demo commands")
    parser.add_argument("--openclaw-timeout", type=float,
                        help="seconds without an action before falling back (default 15 warm, 35 local)")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--token-dir", type=Path, help="directory printed by adapters.sim")
    parser.add_argument("--no-speech", action="store_true")
    parser.add_argument("--mac-speaker", action="store_true",
                        default=os.getenv("PHYSICAL_OS_VOICE_MAC_SPEAKER") == "1",
                        help="play StickS3 replies on the Mac (also PHYSICAL_OS_VOICE_MAC_SPEAKER=1)")
    parser.add_argument("--reply-wav", type=Path, help="save the synthesized reply instead of playing it on the Mac")
    args = parser.parse_args()
    one_shot = args.text is not None or args.wav or args.mic
    live = args.usb or args.wifi or args.ble or args.console
    if not (one_shot or live) or (one_shot and live):
        parser.error("Choose one of --text, --wav, --mic, or any combination of --usb, --wifi, --ble and --console")
    if args.wifi:
        try:
            args.wifi_config = WifiConfig.load()
        except ValueError as error:
            parser.error(str(error))
    if args.ble:
        try:
            args.ble_config = BleConfig.load()
            args.bleak = load_bleak()
        except (ValueError, RuntimeError) as error:
            parser.error(str(error))
    args.url = args.url.rstrip("/")
    if not 0.5 <= args.seconds <= 10:
        parser.error("--seconds must be between 0.5 and 10")
    if args.reply_wav and (args.usb or args.wifi or args.ble or args.no_speech):
        parser.error("--reply-wav requires Mac input and speech synthesis")
    if args.wav and len(args.wav) > 1 and args.reply_wav and not args.reply_wav.is_dir():
        parser.error("Use a reply directory when providing more than one --wav")
    if args.openclaw_warm and (args.agent != "openclaw" or args.openclaw_local or args.openclaw_agent != "main"):
        parser.error("--openclaw-warm uses the Gateway's default OpenClaw agent")
    if args.agent == "offline" and args.profile != "simulation":
        parser.error("The offline demo agent is available in simulation only")
    if args.agent == "openclaw" and not shutil.which("openclaw"):
        parser.error("Configure OpenClaw or select --agent llm or --agent offline")
    if args.fallback == "llm" and not agent.llm_configured():
        parser.error("--fallback llm needs VOICE_LLM_BASE_URL and VOICE_LLM_MODEL")
    if args.agent == "llm":
        base_url = urlsplit(os.getenv("VOICE_LLM_BASE_URL", ""))
        if base_url.scheme not in {"http", "https"} or not base_url.hostname or not os.getenv("VOICE_LLM_MODEL"):
            parser.error("Configure VOICE_LLM_BASE_URL and VOICE_LLM_MODEL")
        if base_url.hostname not in {"127.0.0.1", "::1", "localhost"} and not os.getenv("VOICE_LLM_API_KEY"):
            parser.error("Configure VOICE_LLM_API_KEY for a remote model")
    if args.text is None and not args.model.is_file():
        if not args.console or args.usb or args.wifi or args.ble:
            parser.error(f"Missing Whisper model: {args.model}")
        print(f"Missing Whisper model {args.model}: the console takes typed text only", file=sys.stderr, flush=True)
    try:
        for role in ("mcp", "operator"):
            token = ((args.token_dir / f"{role}-token").read_text().strip() if args.token_dir
                     else os.getenv(f"PHYSICAL_OS_{role.upper()}_TOKEN"))
            if not token:
                parser.error(f"Missing {role} token")
            setattr(args, role + "_token", token)
        asyncio.run(run(args))
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"{type(exc).__name__}: {exc}\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
