"""Validate the macOS inventory when the last USB device is removed."""

from dataclasses import replace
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


def test_paired_stick_waits_for_the_bridge_and_for_an_open_port(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from discovery import adapters as discovery
    from discovery.macos import Interface

    lock = tmp_path / "serial.lock"
    lock.mkdir()
    monkeypatch.setattr(discovery, "SERIAL_LOCK", lock)
    adapters = discovery.Adapters({"DISCOVERY_DEVICE_IDS": "stick-01",
                                   "DISCOVERY_DEVICE_STICK_01_USB_SERIAL": "stick"})
    interface = Interface("1:stick", "serial", "/dev/cu.usbmodem-test", "303a", "832b",
                          "StickS3_UiFlow2_", serial="stick")
    checked = []
    probed = []
    monkeypatch.setattr(discovery, "serial_in_use", lambda port: checked.append(port) or True)

    def probe(interface, manifest, device_id):
        probed.append(interface.name)
        return discovery.Probe(manifest, {}, device_id)

    monkeypatch.setattr(adapters, "stick_probe", probe)
    for variant in (replace(interface, serial="unpaired"),
                    replace(interface, transport="usb", vid="1234", product="StickS3_Variant")):
        assert adapters.identify(variant).voice_usb
    result = adapters.identify(interface)
    assert result.voice_usb and result.retry
    assert lock.is_dir() and not checked and not probed

    lock.rmdir()
    assert adapters.identify(replace(interface, serial="unpaired")).voice_usb
    assert not checked and not probed and not lock.exists()

    result = adapters.identify(interface)
    assert result.voice_usb and result.retry
    assert checked == [interface.name] and not probed and not lock.exists()

    monkeypatch.setattr(discovery, "serial_in_use", lambda port: False)
    result = adapters.identify(interface)
    assert result.device_id == "stick-01"
    assert probed == [interface.name] and not lock.exists()
