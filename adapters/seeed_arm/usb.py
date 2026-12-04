"""Read the attached XCAN-USB bridge from the macOS inventory."""

from discovery.macos import usb_tree


BRIDGE = {"idVendor": 0x0C72, "idProduct": 0x000C, "USB Product Name": "XCAN-USB"}
BRIDGE_STATES = ("connected", "disconnected", "ambiguous")


def bridge_status(location: int | None = None) -> str:
    pending = list(usb_tree())
    locations = set()
    while pending:
        device = pending.pop()
        pending.extend(device.get("IORegistryEntryChildren", []))
        if (device.get("IOObjectClass") == "IOUSBHostDevice"
                and all(device.get(key) == value for key, value in BRIDGE.items())):
            current = device.get("locationID")
            if isinstance(current, int) and (location is None or location == current):
                locations.add(current)
    if not locations:
        return "disconnected"
    return "connected" if len(locations) == 1 else "ambiguous"
