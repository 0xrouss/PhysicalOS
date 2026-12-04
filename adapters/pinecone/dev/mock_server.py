#!/usr/bin/env python3
"""Development-only §10 server and reproducible simulation exercise."""

import argparse
from collections import Counter
from email import policy
from email.parser import BytesParser
from hashlib import sha256
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
from threading import Event, Thread
from time import monotonic
from uuid import UUID

from PIL import Image

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "fixture-simulated.jpg"
DEVICE_ID = "pinecone-sim-test"
CAPABILITY = "vision.capture.v1"
BASE = f"/v1/devices/{DEVICE_ID}"
MAX_JPEG_BYTES = 2 * 1024 * 1024


def check(condition, message):
    if not condition:
        raise ValueError(message)


def say(message):
    print(f"[SIMULATED mock] {message}", flush=True)


class Scenario:
    def __init__(self, fixture):
        self.fixture = fixture
        self.token = secrets.token_urlsafe()
        self.boot_id = None
        self.epoch = 1
        self.health = None
        self.commands = {}
        self.acks = Counter()
        self.images = {}
        self.results = {}
        self.replayed = False
        self.sent_old = False
        self.bad_fixture = False
        self.saw_unavailable_after_failure = False
        self.uploading = Event()
        self.heartbeat_during_upload = Event()
        self.done = Event()
        self.errors = []

    def update_health(self, body):
        expected = {"max_width": 640, "max_height": 480, "output_mime_types": ["image/jpeg"]}
        capabilities = body["capabilities"]
        check(len(capabilities) == 1 and capabilities[0]["name"] == CAPABILITY
              and capabilities[0]["properties"] == expected, "incorrect capabilities")
        health = capabilities[0]["health"]
        check(health in ("ready", "unavailable"), "incorrect health")
        if health != self.health:
            say(f"{CAPABILITY} {health}")
        self.health = health
        if self.bad_fixture and health == "unavailable":
            self.saw_unavailable_after_failure = True

    def command(self, key):
        command = {
            "schema_version": 1, "operation_id": key, "mission_id": "mission-simulated",
            "device_id": DEVICE_ID, "boot_id": self.boot_id,
            "connection_epoch": self.epoch, "capability": CAPABILITY,
            "arguments": {"target_view": "front"}, "execution_timeout_ms": 20000,
        }
        self.commands[key] = command
        say(f"poll dispatched {key} epoch={self.epoch}")
        return command

    def poll(self):
        if self.epoch == 2:
            if not self.sent_old:
                self.sent_old = True
                say("injecting old epoch command")
                return self.commands["op-upload-retry"]
            if "op-recovered" not in self.commands:
                return self.command("op-recovered")
            return None

        if "op-upload-retry" not in self.commands and self.health == "ready":
            return self.command("op-upload-retry")
        if not self.images.get("op-upload-retry") or not self.images["op-upload-retry"]["replayed"]:
            return None
        if not self.replayed:
            self.replayed = True
            say("injecting duplicate command")
            return self.commands["op-upload-retry"]
        if "op-capture-error" not in self.commands:
            return self.command("op-capture-error")
        if "op-capture-error" in self.results and self.health == "ready":
            check(self.saw_unavailable_after_failure, "capture failure never published unavailable")
            self.epoch = 2
        return None

    def parse_image(self, content_type, body):
        message = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {content_type}\r\n\r\n".encode() + body)
        check(message.get_content_type() == "multipart/form-data", "expected multipart body")
        parts = {part.get_param("name", header="Content-Disposition"): part
                 for part in message.iter_parts()}
        check(set(parts) == {"metadata", "image"}, "expected metadata and image")
        check(parts["image"].get_content_type() == "image/jpeg", "expected JPEG content type")
        return json.loads(parts["metadata"].get_payload(decode=True)), parts["image"].get_payload(decode=True)

    def image(self, op, metadata, jpeg):
        frame_seq = 1 if op == "op-upload-retry" else 2
        check(metadata == {
            "schema_version": 1, "boot_id": self.boot_id, "connection_epoch": self.epoch,
            "frame_seq": frame_seq, "captured_at_device": None, "width": 640, "height": 480,
            "mime_type": "image/jpeg",
        }, "incorrect image metadata")
        check(len(jpeg) <= MAX_JPEG_BYTES, "oversized JPEG")
        with Image.open(BytesIO(jpeg)) as image:
            check(image.format == "JPEG" and image.size == (640, 480), "incorrect fixture JPEG")
            image.load()
        check(jpeg == FIXTURE.read_bytes(), "image bytes differ from simulated fixture")
        digest = sha256(jpeg).hexdigest()
        if op in self.images:
            previous = self.images[op]
            check(previous["jpeg"] == jpeg and previous["metadata"] == metadata,
                  "client changed data during retransmission")
            previous["replayed"] = True
            say(f"identical retry {op} frame_seq={frame_seq} sha256={digest}")
            return previous["result"]

        result = {"evidence_id": f"evidence-{frame_seq}", "state": "succeeded",
                  "validation": {"accepted": False}}
        self.images[op] = {"jpeg": jpeg, "metadata": metadata, "result": result, "replayed": False}
        say(f"stored {op}: JPEG 640x480, {len(jpeg)} bytes, frame_seq={frame_seq}")
        if op == "op-upload-retry":
            self.uploading.set()
            check(self.heartbeat_during_upload.wait(2), "no heartbeat during first upload")
            say("heartbeat received during upload; dropping committed response")
            return None
        return result


class Handler(BaseHTTPRequestHandler):
    def log_message(self, _format, *_args):
        pass

    def reply(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        scenario = self.server.scenario
        if not compare_digest(self.headers.get("Authorization", ""), f"Bearer {scenario.token}"):
            self.reply(401, {"error": {"code": "UNAUTHORIZED"}})
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            check(0 < length <= MAX_JPEG_BYTES + 4096, "invalid body size")
            raw = self.rfile.read(length)
            if self.path.endswith("/image"):
                body, jpeg = scenario.parse_image(self.headers["Content-Type"], raw)
            else:
                body, jpeg = json.loads(raw), None
            self.dispatch(scenario, body, jpeg)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            scenario.errors.append(str(exc))
            say(f"ERROR {exc}")
            self.reply(400, {"error": {"code": "INVALID_ARGUMENT"}})
            scenario.done.set()

    def dispatch(self, scenario, body, jpeg):
        path = self.path
        if path == "/v1/devices/register":
            check(body["device_id"] == DEVICE_ID and body["schema_version"] == 1
                  and body["adapter_kind"] == "pinecone" and "[SIMULATED]" in body["label"],
                  "incorrect simulated registration")
            check("simulated" not in body and "virtual" not in body, "client set its classification")
            check(UUID(body["boot_id"]).version == 4, "invalid boot_id")
            check(scenario.boot_id in (None, body["boot_id"]), "boot changed on reconnect")
            scenario.boot_id = body["boot_id"]
            scenario.update_health(body)
            if scenario.epoch == 1:
                check(scenario.health == "unavailable", "first registration skipped unavailable")
            self.reply(200, {
                "schema_version": 1, "device_id": DEVICE_ID, "boot_id": scenario.boot_id,
                "connection_epoch": scenario.epoch, "heartbeat_interval_ms": 200,
                "poll_interval_ms": 100, "offline_after_ms": 8000,
                "registry_revision": scenario.epoch, "simulated": True, "virtual": False,
            })
        elif (body["boot_id"], body["connection_epoch"]) != (scenario.boot_id, scenario.epoch):
            self.reply(409, {"error": {"code": "STALE_SESSION"}})
        elif path == BASE + "/heartbeat":
            scenario.update_health(body)
            if scenario.uploading.is_set():
                scenario.heartbeat_during_upload.set()
            self.reply(200, {})
        elif path == BASE + "/poll":
            self.reply(200, {"command": scenario.poll()})
        else:
            prefix, _, tail = path.partition("/operations/")
            check(prefix == BASE, "incorrect device path")
            op, _, action = tail.partition("/")
            check(op in scenario.commands and
                  scenario.commands[op]["connection_epoch"] == scenario.epoch,
                  "operation not dispatched for this session")
            if action == "ack":
                scenario.acks[op] += 1
                check(scenario.acks[op] == 1, "duplicate physical dispatch received an ACK")
                if op == "op-capture-error":
                    scenario.bad_fixture = True
                    scenario.fixture.write_bytes(b"simulated invalid JPEG")
                say(f"ACK {op}")
                self.reply(200, {})
                return
            check(scenario.acks[op] == 1, "missing ACK")
            if action == "result":
                check(op == "op-capture-error", "unexpected capture result")
                check(body["error"]["code"] == "CAPTURE_FAILED", "missing explicit camera error")
                scenario.results[op] = body
                scenario.fixture.write_bytes(FIXTURE.read_bytes())
                say("received explicit CAPTURE_FAILED")
                self.reply(200, {})
            elif action == "image":
                result = scenario.image(op, body, jpeg)
                if result is None:
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.close_connection = True
                else:
                    self.reply(200, result)
                    if op == "op-recovered":
                        scenario.done.set()
            else:
                raise ValueError("unexpected operation endpoint")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=25, help="total exercise budget in seconds")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="pinecone-sim-") as directory:
        fixture = Path(directory) / FIXTURE.name
        fixture.write_bytes(FIXTURE.read_bytes())
        scenario = Scenario(fixture)
        with ThreadingHTTPServer(("localhost", 0), Handler) as server:
            server.scenario = scenario
            server_thread = Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            url = f"http://localhost:{server.server_port}"
            say(f"listening at {url}")
            command = [sys.executable, str(HERE.parent / "adapter.py"), "--fixture", str(fixture)]
            env = {**os.environ, "PHYSICAL_OS_DEVICE_URL": url, "PHYSICAL_OS_DEVICE_ID": DEVICE_ID,
                   "PHYSICAL_OS_DEVICE_TOKEN": scenario.token, "PHYSICAL_OS_DEVICE_LABEL": "PineaCam dev"}
            adapter = subprocess.Popen(command, env=env)
            try:
                deadline = monotonic() + args.timeout
                while not scenario.done.wait(0.1):
                    check(adapter.poll() is None, "adapter exited early")
                    check(monotonic() < deadline, "exercise timed out")
                check(not scenario.errors, "; ".join(scenario.errors))
                check(scenario.acks == Counter(
                    {"op-upload-retry": 1, "op-capture-error": 1, "op-recovered": 1}),
                    "expected exactly one ACK per command")
                check(len(scenario.images) == 2 and scenario.images["op-upload-retry"]["replayed"],
                      "expected two operations with evidence and one idempotent retransmission")
                say("PASS: 3 ACKs, 2 JPEGs, 1 identical retry, 1 capture failure, epochs 1→2")
            finally:
                if adapter.poll() is None:
                    adapter.terminate()
                    try:
                        adapter.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        adapter.kill()
                        adapter.wait()
                server.shutdown()
                server_thread.join()


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        sys.exit(f"[SIMULATED mock] FAIL: {exc}")
