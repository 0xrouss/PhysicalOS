"""Run via mpremote on an existing StickS3 UIFlow2 installation."""

import asyncio
import json
import network
import os
import sys

if "/flash" not in sys.path:
    sys.path.insert(0, "/flash")

# mpremote resume keeps the interpreter and its import cache alive.
sys.modules.pop("stick_ui", None)
sys.modules.pop("stick_protocol", None)

from stick_protocol import Device, Http, due, sleep_ms, ticks_add, ticks_ms
from stick_ui import View


def boot_id():
    raw = bytearray(os.urandom(16))
    raw[6] = raw[6] & 15 | 64
    raw[8] = raw[8] & 63 | 128
    value = "".join("%02x" % byte for byte in raw)
    return "%s-%s-%s-%s-%s" % (value[:8], value[8:12], value[12:16], value[16:20], value[20:])


async def run():
    view = View()
    try:
        with open("/flash/physicalos_stick.json") as source:
            config = json.load(source)
        if not config["wifi_ssid"] or not config["device_id"]:
            raise ValueError("Set wifi_ssid and device_id")
        wifi_password = config["wifi_password"]
        http = Http(config["device_url"], config["device_token"])
        device = Device(http, view, boot_id(), config["device_id"], config["device_label"])
    except (OSError, KeyError, ValueError, TypeError) as error:
        view.status("Set the Wi-Fi and device config over USB")
        print("Invalid Physical OS configuration:", type(error).__name__)
        return

    station = network.WLAN(network.STA_IF)
    station.active(True)
    view.status("Connecting to Wi-Fi")
    update = asyncio.create_task(view.update())
    connect_at = ticks_ms()
    connected = False
    try:
        while True:
            if station.isconnected():
                if not connected:
                    print("Wi-Fi connected")
                    connected = True
                await device.tick()
            elif due(connect_at):
                if connected:
                    print("Wi-Fi disconnected")
                    connected = False
                try:
                    station.disconnect()
                    if wifi_password:
                        station.connect(config["wifi_ssid"], wifi_password)
                    else:
                        station.connect(config["wifi_ssid"])
                except OSError:
                    print("Wi-Fi connection attempt failed")
                connect_at = ticks_add(ticks_ms(), 12000)
            await sleep_ms(25)
    finally:
        update.cancel()


asyncio.run(run())
