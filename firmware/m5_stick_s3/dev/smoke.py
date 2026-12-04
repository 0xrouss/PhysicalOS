"""Exercise the actual device client over HTTP using a simulated screen."""

import asyncio
import os
from pathlib import Path
import sys
from threading import Thread
import uuid

from mock_server import Demo, Handler, HTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from stick_protocol import ApiError, Device, Http


class Screen:
    def __init__(self):
        self.events = []
        self.selected = None

    def status(self, text):
        self.events.append(text)
        self.selected = None

    def show(self, text, choices):
        self.events.append(text)
        self.choices = choices

    def enable(self):
        self.events.append("enabled")
        if self.choices[0]["id"] == "approve":
            self.selected = "approve"

    def take_choice(self):
        selected, self.selected = self.selected, None
        return selected


async def exercise(server):
    demo = server.demo
    http = Http("http://127.0.0.1:%d" % server.server_port, demo.token)
    screen = Screen()
    client = Device(http, screen, str(uuid.uuid4()), demo.device_id, "Host smoke")
    async def run_until_done():
        while demo.finished is None:
            await client.tick()
            await asyncio.sleep(0.02)
    await asyncio.wait_for(run_until_done(), 10)
    assert demo.heartbeat and demo.finished == "approve"
    assert set(demo.results) == {"display", "guidance", "clear", "approval"}
    assert screen.events.count("enabled") == 2
    assert screen.events[-1] == "Ready"
    payload = {**client.session, "display_operation_id": "approval", "interaction_id": "review",
               "choice_id": "reject", "result_revision": 2}
    try:
        await http.post(client.root + "/interactions/review/response", payload)
    except ApiError as error:
        assert error.code == "STALE_INTERACTION"
    else:
        raise AssertionError("Accepted an old approval revision")
    demo.last_seen -= 10
    await asyncio.sleep(2.1)
    await client.tick()
    assert client.session is None
    await client.tick()
    assert client.session["connection_epoch"] == 2
    print("StickS3 HTTP smoke passed: physical capabilities, prompt cancellation, approval and new epoch")


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.demo = Demo({"device_id": "stick-01", "device_token": os.urandom(16).hex()})
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            asyncio.run(exercise(server))
        finally:
            server.shutdown()
            thread.join()
