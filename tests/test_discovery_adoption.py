"""Discovery adopts a PineaCam adapter that outlived its restart, and replaces one that stopped heartbeating."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from time import monotonic, sleep

import pytest


ROOT = Path(__file__).resolve().parents[1]
DEVICE_ID = "pinecone-01"


@pytest.fixture
def harness(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from discovery import __main__ as daemon
    from discovery.adapters import Adapters, Probe
    from discovery.macos import Interface

    launches = tmp_path / "launches.jsonl"
    deploy = tmp_path / "adapters/pinecone/deploy.py"
    deploy.parent.mkdir(parents=True)
    # Like the real deploy.py: without --replace a held run.lock exits 73; with it, the new adapter runs.
    deploy.write_text(
        "import json, signal, sys\n"
        f"open({str(launches)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if '--replace' not in sys.argv:\n"
        "    print('PineaCam already has a running adapter. Stop that deployment and retry.', flush=True)\n"
        "    sys.exit(73)\n"
        "print('registered device=pinecone-01 epoch=2 mode=PHYSICAL', flush=True)\n"
        "signal.pause()\n"
    )
    reports, online = [], {"value": True}
    monkeypatch.setattr(daemon, "RETRY_SECONDS", 0.2)
    monkeypatch.setattr(daemon, "stage", lambda interface, name, probe=None, detail="", capabilities=(): reports.append(
        (name, detail)))
    monkeypatch.setattr(daemon, "device_online", lambda port, device_id: online["value"])
    adapters = Adapters({
        "DISCOVERY_DEVICE_IDS": DEVICE_ID,
        "DISCOVERY_DEVICE_PINECONE_01_ETH0_MAC": "02:00:00:00:03:04",
        "DISCOVERY_DEVICE_PINECONE_01_WLAN0_MAC": "02:00:00:00:0a:0b",
        "DISCOVERY_DEVICE_PINECONE_01_WIFI_HOST": "team-camera.local",
        "DISCOVERY_DEVICE_PINECONE_01_TOKEN": "adoption-token",
        "DISCOVERY_PINECONE_REPO": str(tmp_path),
    })
    manifest = json.loads((ROOT / "discovery/manifests/pinecone.json").read_text())
    interface = Interface(f"wifi:{DEVICE_ID}", "wifi", DEVICE_ID, product="PineaCam")
    attachment = daemon.Attachment(interface)
    attachment.probe = Probe(manifest, {"local_ipv4": "192.0.2.1", "peer_ipv4": "192.0.2.32",
                                        "hostname": "team-camera", "eth0_mac": "02:00:00:00:03:04"}, DEVICE_ID)
    active = {interface.connection: attachment}

    class Harness:
        def __init__(self):
            self.daemon, self.attachment, self.reports, self.online = daemon, attachment, reports, online

        def launches(self):
            return [json.loads(line) for line in launches.read_text().splitlines()] if launches.exists() else []

        def run_until(self, condition, executor, seconds=5):
            deadline = monotonic() + seconds
            while monotonic() < deadline:
                daemon.advance(attachment, adapters, executor, tmp_path, active, False)
                if condition():
                    return
                sleep(0.02)
            pytest.fail(f"condition not met; stages={reports} launches={self.launches()}")

    try:
        yield Harness()
    finally:
        attachment.stop()


def test_running_adapter_with_heartbeat_is_adopted_without_retrying(harness):
    with ThreadPoolExecutor(max_workers=1) as executor:
        harness.run_until(lambda: harness.attachment.adopted, executor)
        # Several retry windows pass; discovery keeps the adopted adapter and never redeploys it.
        for _ in range(20):
            harness.run_until(lambda: True, executor)
            sleep(0.05)
    assert len(harness.launches()) == 1 and "--replace" not in harness.launches()[0]
    stages = [name for name, _ in harness.reports]
    assert "error" not in stages
    assert stages[-2:] == ["deployed", "capabilities"]
    assert harness.attachment.adopted and harness.attachment.process is None


def test_hung_adapter_without_heartbeat_is_stopped_and_redeployed(harness):
    harness.online["value"] = False
    with ThreadPoolExecutor(max_workers=1) as executor:
        harness.run_until(lambda: harness.attachment.deployed and harness.attachment.process, executor)
    first, second = harness.launches()
    assert "--replace" not in first and "--replace" in second
    assert "error" not in [name for name, _ in harness.reports]
    assert not harness.attachment.adopted


def test_adopted_adapter_that_goes_quiet_is_replaced(harness):
    with ThreadPoolExecutor(max_workers=1) as executor:
        harness.run_until(lambda: harness.attachment.adopted, executor)
        harness.online["value"] = False
        harness.run_until(lambda: harness.attachment.deployed and harness.attachment.process, executor)
    assert [("--replace" in argv) for argv in harness.launches()] == [False, True]
    assert "error" not in [name for name, _ in harness.reports]


def test_device_online_reads_the_local_liveness_endpoint(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from discovery import __main__ as daemon
    import io
    import urllib.request

    seen = []

    def fake_open(url, timeout):
        seen.append(url)
        if "missing" in url:
            raise OSError("connection refused")
        return io.BytesIO(json.dumps({"ok": True, "online": "cam" in url}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    assert daemon.device_online(8123, "cam-01") is True
    assert daemon.device_online(8123, "arm-01") is False
    assert daemon.device_online(8123, "missing") is None
    assert seen[0] == "http://127.0.0.1:8123/api/discovery/devices/cam-01"
