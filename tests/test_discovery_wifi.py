"""Verify Wi-Fi pairing and deployment without contacting devices on the LAN."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import socket
import subprocess
from time import monotonic, sleep

import pytest


@pytest.mark.parametrize("reported_eth0", ["02:00:00:00:03:04", "02:00:00:ff:ff:ff"])
def test_wifi_requires_the_paired_wireless_and_wired_macs(tmp_path, monkeypatch, reported_eth0):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root))
    from discovery import __main__ as daemon
    from discovery.adapters import Adapters

    host = "team-camera.local"
    foreign, paired, moved = "192.0.2.31", "192.0.2.32", "192.0.2.33"
    addresses = [foreign, paired]
    eth0_mac = "02:00:00:00:03:04"
    wlan0_mac = "02:00:00:00:0a:0b"
    device_id = "pinecone-01"
    token = "wifi-test-token"
    launches = tmp_path / "launches.jsonl"
    deploy = tmp_path / "adapters/pinecone/deploy.py"
    deploy.parent.mkdir(parents=True)
    deploy.write_text(
        "import json, signal, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "config = dict(line.split('=', 1) for line in "
        "Path(args[args.index('--config') + 1]).read_text().splitlines())\n"
        f"with Path({str(launches)!r}).open('a') as log:\n"
        "    log.write(json.dumps({'host': args[args.index('--host') + 1], "
        "'url': config['PHYSICAL_OS_DEVICE_URL'], 'id': config['PHYSICAL_OS_DEVICE_ID'], "
        "'token': config['PHYSICAL_OS_DEVICE_TOKEN']}) + '\\n')\n"
        "signal.pause()\n"
    )

    def resolve(name, *args, **kwargs):
        assert name.rstrip(".") == host
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0)) for ip in addresses]

    ssh_peers = []

    def run(command, **kwargs):
        program = Path(command[0]).name
        if program == "route":
            output = b"  interface: en7\n"
        elif program == "ping":
            return subprocess.CompletedProcess(command, 1)
        elif program == "arp":
            ip = command[-1]
            mac = "2:0:0:0:a:b" if ip in (paired, moved) else "02:00:00:00:aa:bb"
            output = f"? ({ip}) at {mac} on en7 ifscope [ethernet]\n".encode()
        elif program == "ipconfig":
            assert command[-1] == "en7"
            output = b"192.0.2.1\n"
        elif program == "ssh":
            peer = command[command.index("--") + 1]
            ssh_peers.append(peer)
            assert peer in (paired, moved)
            assert f"HostKeyAlias=physical-os-{device_id}" in command
            output = f"team-camera\n{reported_eth0}\n".encode()
        else:
            raise AssertionError(f"Unexpected external command {program}")
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr=b"")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(daemon, "RETRY_SECONDS", 0)
    adapters = Adapters({
        "DISCOVERY_DEVICE_IDS": device_id,
        "DISCOVERY_DEVICE_PINECONE_01_ETH0_MAC": eth0_mac,
        "DISCOVERY_DEVICE_PINECONE_01_WLAN0_MAC": wlan0_mac,
        "DISCOVERY_DEVICE_PINECONE_01_WIFI_HOST": host,
        "DISCOVERY_DEVICE_PINECONE_01_TOKEN": token,
        "DISCOVERY_PINECONE_REPO": str(tmp_path),
    })
    interface, = adapters.wifi_targets.values()
    attachment = daemon.Attachment(interface)
    active = {interface.connection: attachment}

    def discover(executor):
        daemon.advance(attachment, adapters, executor, tmp_path, active, False)
        if pending := attachment.future:
            pending.result(timeout=3)
            daemon.advance(attachment, adapters, executor, tmp_path, active, False)

    def await_launches(count):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            if launches.is_file():
                lines = launches.read_text().splitlines()
                if len(lines) == count:
                    return [json.loads(line) for line in lines]
            sleep(0.01)
        pytest.fail(f"Expected {count} Wi-Fi deployments")

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            discover(executor)
            assert ssh_peers == [paired]
            if reported_eth0 != eth0_mac:
                assert attachment.process is None
                assert not launches.exists()
                return

            first, = await_launches(1)
            assert first == {"host": paired, "url": "http://192.0.2.1:8000", "id": device_id, "token": token}
            attachment.process.terminate()
            attachment.process.wait(timeout=3)
            addresses[:] = [foreign, moved]
            discover(executor)
            assert ssh_peers == [paired, moved]
            assert await_launches(2)[-1] == {**first, "host": moved}
    finally:
        attachment.stop()
