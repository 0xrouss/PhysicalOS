"""Physical OS device transport, shared by UIFlow2 and the host smoke test."""

import asyncio
import json
import time


if hasattr(time, "ticks_ms"):
    ticks_ms = time.ticks_ms
    ticks_add = time.ticks_add
    ticks_diff = time.ticks_diff
else:
    def ticks_ms():
        return int(time.monotonic() * 1000)

    def ticks_add(now, delay):
        return now + delay

    def ticks_diff(left, right):
        return left - right


async def sleep_ms(ms):
    await asyncio.sleep(ms / 1000)


def due(deadline):
    return ticks_diff(ticks_ms(), deadline) >= 0


def segment(value):
    safe = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.~"
    return "".join(chr(byte) if byte in safe else "%%%02X" % byte for byte in value.encode())


def origin(url):
    if not isinstance(url, str) or not url.startswith("http://"):
        raise ValueError("Set device_url to the HTTP address of Physical OS")
    host_port = url[7:].rstrip("/")
    host, colon, port = host_port.partition(":")
    digits = "0123456789"
    host_chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.-" + digits
    if (not host or any(c not in host_chars for c in host)
            or (colon and (not port or any(c not in digits for c in port)
                           or not 0 < int(port) < 65536))):
        raise ValueError("Use a LAN hostname or IPv4 address and optional port")
    return host, int(port) if colon else 80


class ApiError(Exception):
    def __init__(self, status=0, code=""):
        super().__init__(code or "HTTP %s" % status)
        self.status = status
        self.code = code

    def retryable(self):
        return self.status in (0, 408, 429) or self.status >= 500


def error_code(payload):
    while isinstance(payload, dict):
        if isinstance(payload.get("code"), str):
            return payload["code"]
        payload = payload.get("error", payload.get("detail"))
    return ""


class Http:
    def __init__(self, url, token):
        self.host, self.port = origin(url)
        if not token or any(ord(c) <= 32 or ord(c) >= 127 for c in token):
            raise ValueError("Set device_token to the device's bearer token")
        self.token = token

    async def post(self, path, payload):
        try:
            status, response = await asyncio.wait_for(self.exchange(path, payload), 2.0)
        except (OSError, ValueError, EOFError, asyncio.TimeoutError):
            raise ApiError()
        status = status if status >= 200 else 0
        if not 200 <= status < 300 or response.get("ok") is False:
            raise ApiError(status, error_code(response))
        return response

    async def exchange(self, path, payload):
        reader, writer = await asyncio.open_connection(self.host, self.port)
        try:
            data = json.dumps(payload).encode()
            headers = ("POST %s HTTP/1.1\r\nHost: %s:%d\r\n"
                       "Authorization: Bearer %s\r\nContent-Type: application/json\r\n"
                       "Connection: close\r\nContent-Length: %d\r\n\r\n"
                       % (path, self.host, self.port, self.token, len(data)))
            writer.write(headers.encode() + data)
            await writer.drain()
            status = int((await reader.readline()).split(b" ", 2)[1])
            length = 0
            for _ in range(32):
                line = await reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                name, _, value = line.partition(b":")
                if name.lower() == b"content-length":
                    length = int(value)
                if name.lower() == b"transfer-encoding":
                    raise ValueError("Expected a fixed-length API response")
            if not 0 <= length <= 16384:
                raise ValueError("API response too large")
            data = await reader.readexactly(length) if length else b"{}"
            response = json.loads(data)
            if not isinstance(response, dict):
                raise ValueError("Expected an API object")
            return status, response
        except IndexError:
            raise ValueError("Malformed HTTP response")
        finally:
            writer.close()
            await writer.wait_closed()


CAPABILITIES = ("ui.display.v1", "ui.prompt.v1", "ui.clear.v1")


class Device:
    def __init__(self, http, view, boot_id, device_id, label):
        self.http = http
        self.view = view
        self.boot_id = boot_id
        self.device_id = device_id
        self.label = label
        self.root = "/v1/devices/" + segment(device_id)
        self.reset()

    def reset(self):
        self.session = None
        self.recent = []
        self.operation = None
        self.presentation = None
        self.response = None
        self.register_at = ticks_ms()
        self.heartbeat_at = ticks_ms()
        self.poll_at = ticks_ms()
        self.view.status("Connecting")

    def capabilities(self):
        return [{"name": name, "health": "ready", "properties": {}} for name in CAPABILITIES]

    async def register(self):
        self.register_at = ticks_add(ticks_ms(), 1000)
        reply = await self.http.post("/v1/devices/register", {
            "schema_version": 1, "device_id": self.device_id, "boot_id": self.boot_id,
            "label": self.label, "adapter_kind": "m5_stick_s3", "capabilities": self.capabilities(),
        })
        number_fields = ("connection_epoch", "heartbeat_interval_ms", "poll_interval_ms")
        if (reply.get("schema_version") != 1 or reply.get("device_id") != self.device_id
                or reply.get("boot_id") != self.boot_id or reply.get("virtual") is not False
                or reply.get("simulated") is not False or any(
                    type(reply.get(key)) is not int or not 0 < reply[key] < (1 << 28)
                    for key in number_fields)):
            raise ApiError(400, "INVALID_REGISTRATION")
        self.reset()
        self.session = {"boot_id": self.boot_id, "connection_epoch": reply["connection_epoch"]}
        self.heartbeat_ms = reply["heartbeat_interval_ms"]
        self.poll_ms = reply["poll_interval_ms"]
        self.view.status("Ready")
        print("Registered", self.device_id, "epoch", self.session["connection_epoch"])

    async def tick(self):
        try:
            if self.session is None:
                if due(self.register_at):
                    await self.register()
                return
            if due(self.heartbeat_at):
                self.heartbeat_at = ticks_add(ticks_ms(), self.heartbeat_ms)
                body = self.session.copy()
                body["capabilities"] = self.capabilities()
                await self.http.post(self.root + "/heartbeat", body)
            if self.operation:
                await self.advance()
            else:
                await self.respond()
                if due(self.poll_at):
                    self.poll_at = ticks_add(ticks_ms(), self.poll_ms)
                    reply = await self.http.post(self.root + "/poll", self.session)
                    self.accept(reply.get("command"))
        except ApiError as error:
            if error.code == "STALE_SESSION":
                self.reset()
            else:
                print("Device API", error.status, error.code)

    def accept(self, command):
        if not isinstance(command, dict):
            return
        if (command.get("schema_version") != 1 or command.get("device_id") != self.device_id
                or any(command.get(key) != value for key, value in self.session.items())):
            return
        identifier = command.get("operation_id")
        timeout = command.get("execution_timeout_ms")
        if (not isinstance(identifier, str) or not identifier or identifier in self.recent
                or type(timeout) is not int or not 0 < timeout < (1 << 28)):
            return
        self.recent.append(identifier)
        if len(self.recent) > 16:
            self.recent.pop(0)
        self.operation = {
            "command": command, "path": self.root + "/operations/" + segment(identifier),
            "deadline": ticks_add(ticks_ms(), timeout), "retry_at": ticks_ms(), "result": None,
        }

    async def advance(self):
        op = self.operation
        if not due(op["retry_at"]):
            return
        if op["result"] is None and due(op["deadline"]):
            self.operation = None
            return
        op["retry_at"] = ticks_add(ticks_ms(), 500)
        try:
            if op["result"] is None:
                await self.http.post(op["path"] + "/ack", self.session)
                if due(op["deadline"]):
                    self.operation = None
                    return
                op["result"] = self.present(op["command"])
                op["retry_at"] = ticks_ms()
                return
            body = self.session.copy()
            body.update(op["result"])
            await self.http.post(op["path"] + "/result", body)
        except ApiError as error:
            if error.code == "STALE_SESSION":
                raise
            if error.retryable() and not due(op["deadline"]):
                return
            if self.presentation and self.presentation["display_operation_id"] == op["command"]["operation_id"]:
                self.clear(self.presentation["interaction_id"])
            self.operation = None
            print("Operation delivery failed", error.status, error.code)
            return
        if self.presentation and self.presentation["display_operation_id"] == op["command"]["operation_id"]:
            self.view.enable()
        self.operation = None

    def present(self, command):
        capability = command.get("capability")
        args = command.get("arguments", {})
        if not isinstance(args, dict):
            return self.invalid("Expected an arguments object")
        if capability == "ui.clear.v1":
            identifier = args.get("interaction_id")
            if not isinstance(identifier, str):
                return self.invalid("Expected an interaction ID")
            self.clear(identifier)
            return {"result": {"displayed": True, "interaction_id": identifier}}
        if capability == "ui.display.v1" and isinstance(args.get("text"), str):
            self.presentation = self.response = None
            self.view.show(args["text"], [])
            return {"result": {"displayed": True}}
        if capability != "ui.prompt.v1":
            return self.invalid("Unsupported display command")
        delivery, choices = command.get("interaction"), args.get("choices")
        if (not isinstance(delivery, dict) or not delivery.get("interaction_id")
                or not isinstance(choices, list) or not 1 <= len(choices) <= 3
                or not isinstance(args.get("prompt"), str)
                or any(not isinstance(item, dict) or not all(
                    isinstance(item.get(key), str) and item[key] for key in ("id", "label"))
                    for item in choices)):
            return self.invalid("Expected a prompt, choices and interaction delivery")
        kind, revision = delivery.get("kind"), delivery.get("result_revision")
        if ((kind == "approval" and type(revision) is not int)
                or (kind == "guidance" and revision is not None)
                or kind not in ("approval", "guidance")):
            return self.invalid("Expected the revision for this interaction kind")
        self.presentation = {
            "interaction_id": delivery["interaction_id"], "display_operation_id": command["operation_id"],
        }
        if kind == "approval":
            self.presentation["result_revision"] = revision
        self.response = None
        self.view.show(args["prompt"], choices)
        return {"result": {"displayed": True, "interaction_id": delivery["interaction_id"]}}

    @staticmethod
    def invalid(message):
        return {"error": {"code": "INVALID_ARGUMENT", "message": message, "retryable": False}}

    def clear(self, identifier):
        if self.presentation and self.presentation["interaction_id"] == identifier:
            self.presentation = self.response = None
            self.view.status("Ready")

    async def respond(self):
        if not self.presentation:
            return
        if not self.response:
            choice = self.view.take_choice()
            if choice is None:
                return
            self.response = self.session.copy()
            self.response.update(self.presentation)
            self.response["choice_id"] = choice
            self.response_deadline = ticks_add(ticks_ms(), 120000)
            self.response_at = ticks_ms()
        if not due(self.response_at):
            return
        self.response_at = ticks_add(ticks_ms(), 500)
        identifier = self.response["interaction_id"]
        try:
            await self.http.post(self.root + "/interactions/" + segment(identifier) + "/response",
                                 self.response)
        except ApiError as error:
            if error.code == "STALE_SESSION":
                raise
            if error.retryable() and not due(self.response_deadline):
                return
            print("Human response failed", error.status, error.code)
        else:
            print("Human response recorded", identifier)
        self.clear(identifier)
