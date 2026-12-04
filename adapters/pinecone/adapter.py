#!/usr/bin/env python3
"""PineaCam device client for Physical OS §10."""

import argparse
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from io import BytesIO
import json
import logging
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from threading import Event
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from capture import HEIGHT, MAX_JPEG_BYTES, WIDTH, check_jpeg
from config import read_config
from local_vision import DETECT, OCR, VisionError, VisionWorker
from manifest import LOCAL_TOOLS

CAPABILITY = "vision.capture.v1"
CAPTURE_SCRIPT = Path(__file__).resolve().with_name("capture.py")
LOG = logging.getLogger("pinecone")


class RequestFailed(Exception):
    def __init__(self, status, code="", transient=False):
        super().__init__(f"{status} {code}".strip())
        self.code = code
        self.transient = transient


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def error_code(data):
    error = data.get("error", {}) if isinstance(data, dict) else {}
    return error.get("code", "") if isinstance(error, dict) else ""


class DeviceAPI:
    def __init__(self, url, token):
        self.url = url.rstrip("/")
        self.token = token
        # Device traffic goes directly to the Mac. Keep credentials on this origin.
        self.opener = build_opener(ProxyHandler({}), NoRedirects())

    def post(self, path, payload):
        if isinstance(payload, tuple):
            body, content_type = payload
        else:
            body, content_type = json.dumps(payload).encode(), "application/json"
        request = Request(self.url + path, body, headers={"Content-Type": content_type}, method="POST")
        raw = self.request(request, 65536)
        try:
            result = json.loads(raw) if raw else {}
            if not isinstance(result, dict):
                raise ValueError("Expected a JSON object")
            return result
        except ValueError as exc:
            raise RequestFailed(type(exc).__name__, transient=True) from None

    def input_image(self, path, session, timeout):
        request = Request(self.url + path + "/input-image", headers={
            "X-Boot-Id": session["boot_id"], "X-Connection-Epoch": str(session["connection_epoch"]),
        })
        return self.request(request, MAX_JPEG_BYTES + 1, timeout=min(timeout, 3))

    def request(self, request, limit, timeout=3):
        request.add_header("Authorization", f"Bearer {self.token}")
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return response.read(limit)
        except HTTPError as exc:
            with exc:
                try:
                    code = error_code(json.loads(exc.read(65536)))
                except (OSError, ValueError):
                    code = ""
            raise RequestFailed(f"HTTP {exc.code}", code or ("UNAUTHORIZED" if exc.code == 401 else ""),
                                exc.code in (408, 429) or exc.code >= 500) from None
        except (OSError, HTTPException, ValueError) as exc:
            raise RequestFailed(type(exc).__name__, transient=True) from None


def multipart(metadata, jpeg):
    boundary = uuid4().hex
    metadata_part = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="metadata"\r\n'
        "Content-Type: application/json\r\n\r\n"
    ).encode() + json.dumps(metadata).encode()
    image_part = (
        f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="image"; '
        'filename="capture.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'
    ).encode() + jpeg
    return (metadata_part + image_part + f"\r\n--{boundary}--\r\n".encode(),
            f"multipart/form-data; boundary={boundary}")


def capture_jpeg(fixture, timeout):
    if fixture:
        from PIL import Image

        jpeg = fixture.read_bytes()
        check_jpeg(jpeg)
        with Image.open(BytesIO(jpeg)) as picture:
            if picture.format != "JPEG" or picture.size != (WIDTH, HEIGHT):
                raise ValueError("The simulated fixture must be a 640x480 JPEG")
            picture.load()
        return jpeg

    with tempfile.TemporaryDirectory(prefix="pinecone-frame-") as directory:
        output = Path(directory) / "capture.jpg"
        subprocess.run([sys.executable, str(CAPTURE_SCRIPT), str(output)],
                       check=True, timeout=timeout)
        return output.read_bytes()


class Adapter:
    def __init__(self, api, device_id, label, fixture, stop, inference=(DETECT, OCR)):
        self.api = api
        self.device_id = device_id
        self.label = label
        self.fixture = fixture
        self.stop = stop
        self.boot_id = str(uuid4())
        self.path = f"/v1/devices/{quote(device_id, safe='')}"
        self.ready = False
        self.inference = () if fixture else inference
        self.inference_ready = set()
        self.vision = VisionWorker()
        self.frame_seq = 0
        self.recent = OrderedDict()
        self.session = None
        self.session_ended = Event()

    def capabilities(self):
        return [{
            "name": CAPABILITY,
            "health": "ready" if self.ready else "unavailable",
            "properties": {
                "max_width": WIDTH, "max_height": HEIGHT,
                "output_mime_types": ["image/jpeg"],
            },
        }, *(
            {"name": name, "health": "ready" if name in self.inference_ready else "unavailable",
             "properties": LOCAL_TOOLS[name]["properties"]}
            for name in self.inference
        )]

    def register(self):
        payload = {
            "schema_version": 1, "device_id": self.device_id, "boot_id": self.boot_id,
            "label": self.label, "adapter_kind": "pinecone",
            "capabilities": self.capabilities(),
        }
        try:
            response = self.api.post("/v1/devices/register", payload)
        except RequestFailed as exc:
            if exc.code != "UNSUPPORTED_CAPABILITY" or not self.inference:
                raise
            LOG.warning("Server identity does not allow the configured inference capabilities; registering capture only")
            self.inference = ()
            response = self.api.post("/v1/devices/register", {**payload, "capabilities": self.capabilities()})
        if response.get("simulated") is not bool(self.fixture) or response.get("virtual") is not False:
            raise ValueError("Server classification must match this adapter's mode (physical or SIMULATED)")
        if (response.get("schema_version") != 1 or
                response.get("device_id") != self.device_id or
                response.get("boot_id") != self.boot_id):
            raise ValueError("Registration response has the wrong version or identity")
        epoch = response.get("connection_epoch")
        intervals = [response.get(key) for key in ("heartbeat_interval_ms", "poll_interval_ms")]
        if type(epoch) is not int or epoch < 1 or any(
                type(value) is not int or value < 1 for value in intervals):
            raise ValueError("Registration response is missing valid timing or session fields")
        self.session = {"boot_id": self.boot_id, "connection_epoch": epoch}
        self.session_ended = Event()
        LOG.info("registered device=%s epoch=%s mode=%s", self.device_id, epoch,
                 "SIMULATED" if self.fixture else "PHYSICAL")
        return intervals[0] / 1000, intervals[1] / 1000

    def probe(self):
        try:
            jpeg = capture_jpeg(self.fixture, timeout=10)
        except Exception as exc:
            LOG.warning("camera probe failed (%s)", type(exc).__name__)
            return False
        LOG.info("camera probe passed (%sx%s %s)", WIDTH, HEIGHT,
                 "SIMULATED" if self.fixture else "JPEG")
        available = set()
        for capability in self.inference:
            try:
                self.vision.infer(capability, jpeg, timeout=15)
            except (OSError, ValueError, VisionError) as exc:
                LOG.warning("probe %s failed (%s)", capability, type(exc).__name__)
            else:
                available.add(capability)
        self.inference_ready = available
        return True

    def repeat_post(self, path, payload, ended):
        for attempt in range(1, 4):
            if self.stop.is_set() or ended.is_set():
                return None
            try:
                result = self.api.post(path, payload)
                if path.endswith("/image") and not result.get("evidence_id"):
                    raise RequestFailed("image response missing evidence_id", transient=True)
                return result
            except RequestFailed as exc:
                if attempt == 3 or not exc.transient or exc.code == "STALE_SESSION":
                    raise
                LOG.warning("%s attempt %s failed (%s); retransmitting", path.rsplit("/", 1)[1],
                            attempt, exc)
                ended.wait(attempt)
        return None

    def execute(self, command, session, ended, deadline):
        operation_id = command["operation_id"]
        path = f"{self.path}/operations/{quote(operation_id, safe='')}"
        ack = self.repeat_post(path + "/ack", session, ended)
        if ack is None or self.stop.is_set() or ended.is_set():
            return
        remaining = deadline - monotonic()
        if remaining <= 0:
            LOG.warning("command %s expired before execution", operation_id)
            return

        capability = command["capability"]
        if capability != CAPABILITY:
            try:
                if command["arguments"]["source"] == "frame":
                    jpeg = capture_jpeg(self.fixture, timeout=min(10, remaining))
                else:
                    jpeg = self.api.input_image(path, session, remaining)
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("Inference deadline exceeded")
                result = self.vision.infer(capability, jpeg, remaining)
            except (OSError, subprocess.SubprocessError, ValueError, VisionError, RequestFailed) as exc:
                if isinstance(exc, RequestFailed) and exc.code == "STALE_SESSION":
                    raise
                LOG.warning("inference %s failed (%s)", operation_id, type(exc).__name__)
                self.repeat_post(path + "/result", {**session, "error": {
                    "code": "inference_failed", "message": "PineaCam could not complete local inference",
                    "retryable": True,
                }}, ended)
            else:
                self.repeat_post(path + "/result", {**session, "result": result}, ended)
            return

        try:
            jpeg = capture_jpeg(self.fixture, timeout=min(10, remaining))
        except Exception as exc:
            self.ready = False
            LOG.warning("capture %s failed (%s)", operation_id, type(exc).__name__)
            self.repeat_post(path + "/result", {
                **session,
                "error": {"code": "NO_VALID_EVIDENCE", "message": "PineaCam could not capture a JPEG",
                          "retryable": True},
            }, ended)
            return

        self.frame_seq += 1
        body = multipart({
            "schema_version": 1, **session, "frame_seq": self.frame_seq,
            "captured_at_device": None, "width": WIDTH, "height": HEIGHT,
            "mime_type": "image/jpeg",
        }, jpeg)
        result = self.repeat_post(path + "/image", body, ended)
        if result is not None:
            LOG.info("uploaded operation=%s frame_seq=%s evidence=%s", operation_id,
                     self.frame_seq, result.get("evidence_id"))

    def accept(self, command):
        if not isinstance(command, dict):
            return False
        operation_id = command.get("operation_id")
        timeout = command.get("execution_timeout_ms")
        if (not isinstance(operation_id, str) or not operation_id or
                command.get("schema_version") != 1 or
                command.get("device_id") != self.device_id or
                command.get("boot_id") != self.boot_id or
                command.get("connection_epoch") != self.session["connection_epoch"] or
                command.get("capability") not in (CAPABILITY, *self.inference) or type(timeout) is not int or timeout < 1):
            if command is not None:
                LOG.warning("discarding incompatible command")
            return False
        key = (self.session["connection_epoch"], operation_id)
        if key in self.recent:
            self.recent.move_to_end(key)
            LOG.info("ignored duplicate operation=%s", operation_id)
            return False
        self.recent[key] = None
        if len(self.recent) > 128:
            self.recent.popitem(last=False)
        return True

    def handle_failure(self, error):
        if error.code == "STALE_SESSION":
            self.session_ended.set()
            self.session = None
            LOG.info("session expired; registering again")
        elif error.code == "UNAUTHORIZED":
            raise ValueError("Device authentication rejected") from None
        else:
            LOG.warning("device request failed (%s)", error)

    def run(self):
        next_heartbeat = next_poll = next_probe = 0
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = None
            probing = False
            while not self.stop.is_set():
                try:
                    if pending is not None and pending.done():
                        completed, pending = pending, None
                        if not probing and not self.ready:
                            next_probe = monotonic() + 5
                            next_heartbeat = 0
                        result = completed.result()
                        if probing:
                            self.ready = result
                            next_probe = monotonic() + 5
                            next_heartbeat = 0
                            probing = False
                    if self.session is None:
                        heartbeat_interval, poll_interval = self.register()
                        next_heartbeat = next_poll = 0
                    if pending is None and not self.ready and monotonic() >= next_probe:
                        pending = executor.submit(self.probe)
                        probing = True
                    if monotonic() >= next_heartbeat:
                        next_heartbeat = monotonic() + heartbeat_interval
                        self.api.post(self.path + "/heartbeat", {
                            **self.session, "capabilities": self.capabilities(),
                        })
                    if self.ready and pending is None and monotonic() >= next_poll:
                        next_poll = monotonic() + poll_interval
                        command = self.api.post(self.path + "/poll", self.session).get("command")
                        if self.accept(command):
                            deadline = monotonic() + command["execution_timeout_ms"] / 1000
                            pending = executor.submit(self.execute, command, self.session,
                                                      self.session_ended, deadline)
                except RequestFailed as exc:
                    self.handle_failure(exc)
                    if exc.code != "STALE_SESSION":
                        self.stop.wait(0.5)
                self.stop.wait(0.05)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name(".env"))
    parser.add_argument("--fixture", type=Path, help="SIMULATED mode, requires a simulated identity")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    values = read_config(args.config)
    url = values.get("PHYSICAL_OS_DEVICE_URL", "")
    device_id = values.get("PHYSICAL_OS_DEVICE_ID", "")
    token = values.get("PHYSICAL_OS_DEVICE_TOKEN", "")
    address = urlsplit(url)
    if (address.scheme not in ("http", "https") or not address.hostname or
            address.username or address.password or address.query or address.fragment):
        parser.error("Set PHYSICAL_OS_DEVICE_URL to the Mac server URL (HTTP or HTTPS)")
    if not device_id or not token:
        parser.error("Set PHYSICAL_OS_DEVICE_ID and PHYSICAL_OS_DEVICE_TOKEN")
    label = values.get("PHYSICAL_OS_DEVICE_LABEL", "PineaCam")
    if args.fixture:
        label = f"{label} [SIMULATED]"
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda _signal, _frame: stop.set())
    inference = tuple(filter(None, values.get("PINECONE_INFERENCE", f"{DETECT},{OCR}").split(",")))
    if not set(inference) <= {DETECT, OCR} or len(set(inference)) != len(inference):
        parser.error("PINECONE_INFERENCE must list distinct vision.detect.v1 and/or vision.ocr.v1")
    adapter = Adapter(DeviceAPI(url, token), device_id, label, args.fixture, stop, inference)
    try:
        adapter.run()
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    finally:
        adapter.vision.close()


if __name__ == "__main__":
    main()
