"""Development-only §10 server for the StickS3 interaction path."""

import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import time


COMMANDS = (
    ("display", "ui.display.v1", {"text": "Place the object on the table."}, None),
    ("guidance", "ui.prompt.v1",
     {"prompt": "Align the side marker. This prompt will be cleared.",
      "choices": [{"id": "ready", "label": "Ready"}]},
     {"interaction_id": "guide", "kind": "guidance", "result_revision": None}),
    ("clear", "ui.clear.v1", {"interaction_id": "guide"}, None),
    ("approval", "ui.prompt.v1",
     {"prompt": "Approve the current result?",
      "choices": [{"id": "approve", "label": "Approve"}, {"id": "reject", "label": "Reject"}]},
     {"interaction_id": "review", "kind": "approval", "result_revision": 3}),
)


class Demo:
    def __init__(self, config):
        self.device_id, self.token = config["device_id"], config["device_token"]
        if not self.device_id or not self.token:
            raise ValueError("Set device ID and token in config.json")
        self.boot_id = None
        self.epoch = 0
        self.last_seen = 0
        self.reset()

    def reset(self):
        self.next = 0
        self.acked = set()
        self.results = {}
        self.responses = {}
        self.heartbeat = False
        self.finished = None
        self.released_at = time.monotonic()

    @staticmethod
    def health(body):
        return {item["name"]: item["health"] for item in body["capabilities"]} == {
            "ui.display.v1": "ready", "ui.prompt.v1": "ready", "ui.clear.v1": "ready",
        }

    def register(self, body):
        if (body["schema_version"] != 1 or body["adapter_kind"] != "m5_stick_s3"
                or body["device_id"] != self.device_id or not self.health(body)):
            raise ValueError("Unexpected registration")
        if self.boot_id != body["boot_id"] or time.monotonic() - self.last_seen >= 8:
            self.boot_id = body["boot_id"]
            self.epoch += 1
            self.reset()
            print("DEV register epoch", self.epoch, flush=True)
        self.last_seen = time.monotonic()
        return {
            "schema_version": 1, "device_id": self.device_id, "boot_id": self.boot_id,
            "connection_epoch": self.epoch, "simulated": False, "virtual": False,
            "heartbeat_interval_ms": 2000, "poll_interval_ms": 500,
            "offline_after_ms": 8000, "registry_revision": self.epoch,
        }

    def dispatch(self, endpoint, body):
        if (not self.epoch or body.get("boot_id") != self.boot_id
                or body.get("connection_epoch") != self.epoch or time.monotonic() - self.last_seen >= 8):
            return 409, {"error": {"code": "STALE_SESSION"}}
        self.last_seen = time.monotonic()
        if endpoint == "heartbeat":
            if not self.health(body):
                raise ValueError("Unexpected heartbeat health")
            if not self.heartbeat:
                print("DEV heartbeat OK", flush=True)
                self.heartbeat = True
            return 200, {"ok": True}
        if endpoint == "poll":
            return 200, {"command": self.poll()}
        resource, identifier, action = endpoint.split("/")
        if resource == "interactions" and action == "response":
            return self.respond(identifier, body)
        if resource != "operations" or identifier not in {cmd[0] for cmd in COMMANDS[:self.next]}:
            raise ValueError("Unknown operation")
        if action == "ack":
            self.acked.add(identifier)
            return 200, {"ok": True}
        if action != "result" or identifier not in self.acked:
            raise ValueError("Expected ACK before result")
        if identifier in self.results:
            if body == self.results[identifier]:
                return 200, {"state": "succeeded"}
            return 409, {"error": {"code": "IDEMPOTENCY_CONFLICT"}}
        result = body["result"]
        interaction = {"guidance": "guide", "clear": "guide", "approval": "review"}.get(identifier)
        if result["displayed"] is not True or result.get("interaction_id") != interaction:
            raise ValueError("Unexpected display confirmation")
        self.results[identifier] = body
        self.released_at = time.monotonic() + (1.0 if identifier in ("display", "guidance") else 0)
        print("DEV displayed", identifier, flush=True)
        return 200, {"state": "succeeded"}

    def poll(self):
        if (self.next == len(COMMANDS) or time.monotonic() < self.released_at
                or (self.next and COMMANDS[self.next - 1][0] not in self.results)):
            return None
        identifier, capability, arguments, interaction = COMMANDS[self.next]
        self.next += 1
        command = {
            "schema_version": 1, "operation_id": identifier, "mission_id": "stick-smoke",
            "device_id": self.device_id, "boot_id": self.boot_id, "connection_epoch": self.epoch,
            "capability": capability, "arguments": arguments, "execution_timeout_ms": 5000,
        }
        if interaction:
            command["interaction"] = interaction
        return command

    def respond(self, identifier, body):
        if body == self.responses.get(identifier):
            return 200, {"ok": True}
        if identifier == "guide":
            valid = ("guidance" in self.results and "clear" not in self.acked
                     and body.get("display_operation_id") == "guidance"
                     and body.get("choice_id") == "ready" and "result_revision" not in body)
        else:
            valid = (identifier == "review" and "approval" in self.results
                     and body.get("display_operation_id") == "approval"
                     and body.get("result_revision") == 3
                     and body.get("choice_id") in ("approve", "reject"))
        if not valid or identifier in self.responses or body.get("interaction_id") != identifier:
            return 409, {"error": {"code": "STALE_INTERACTION"}}
        self.responses[identifier] = body
        if identifier == "review":
            self.finished = body["choice_id"]
        print("DEV response", identifier, body["choice_id"], flush=True)
        return 200, {"ok": True}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        demo = self.server.demo
        root = "/v1/devices/"
        try:
            auth = self.headers.get("Authorization", "")
            size = int(self.headers.get("Content-Length", 0))
            if not hmac.compare_digest(auth.encode(), ("Bearer " + demo.token).encode()):
                status, result = 401, {"error": {"code": "UNAUTHORIZED"}}
            elif not 0 < size <= 16384:
                raise ValueError("Invalid body size")
            elif self.path == root + "register":
                status, result = 200, demo.register(json.loads(self.rfile.read(size)))
            elif self.path.startswith(root + demo.device_id + "/"):
                endpoint = self.path[len(root + demo.device_id + "/"):]
                status, result = demo.dispatch(endpoint, json.loads(self.rfile.read(size)))
            else:
                status, result = 404, {"error": {"code": "INVALID_ARGUMENT"}}
        except (KeyError, TypeError, ValueError):
            status, result = 400, {"error": {"code": "INVALID_ARGUMENT"}}
        data = json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parents[1] / "config.json")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    with HTTPServer((args.host, args.port), Handler) as server:
        server.demo = Demo(json.loads(args.config.read_text()))
        print("DEV StickS3 mock listening on port", server.server_port, flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
