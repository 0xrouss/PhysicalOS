"""Validate the macOS inventory when the last USB device is removed."""

from pathlib import Path


def test_no_ioreg_matches_yields_an_empty_usb_tree(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from discovery import macos

    monkeypatch.setattr(macos, "output", lambda argv: b"")
    assert macos.usb_tree() == []


def test_usbs_without_network_and_tty_are_reported_passively(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from discovery import macos
    from discovery.adapters import Adapters

    def usb(entry, vid, pid, product, location, children=(), device_class=0):
        return {"IOObjectClass": "IOUSBHostDevice", "IORegistryEntryID": entry,
                "idVendor": vid, "idProduct": pid, "USB Product Name": product,
                "locationID": location, "bDeviceClass": device_class,
                "IORegistryEntryChildren": children}

    camera = usb(1, 0x1e45, 0x8022, "USB HD Camera", 0x02130000)
    bridge = usb(2, 0x0c72, 0x000c, "XCAN-USB", 0x02120000)
    serial = usb(3, 0x1a86, 0x7523, "USB Serial", 0x02113000,
                 [{"IOCalloutDevice": "/dev/cu.usbserial-test"}])
    hub = usb(4, 0x1234, 0x1000, "USB2.0 Hub", 0x02110000, [camera, bridge, serial], device_class=9)
    monkeypatch.setattr(macos, "usb_tree", lambda: [hub, camera, bridge, serial])
    monkeypatch.setattr(Path, "glob", lambda *_: [])
    inventory = macos.usb_snapshot()
    assert set(inventory) == {"1:usb-02130000", "2:usb-02120000", "3:/dev/cu.usbserial-test"}
    adapters = Adapters({})
    adapters.manifests = []
    for interface in inventory.values():
        probe = adapters.identify(interface)
        assert not probe.device_id
        assert probe.evidence == {"status": "descriptores USB; sin sondeo activo"}
