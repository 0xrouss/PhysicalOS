"""Run the PhysicalOS USB and Wi-Fi discovery daemon on macOS."""

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import urllib.request
from time import monotonic

from .adapters import Adapters, HERE, ROOT, Probe, read_env
from .macos import Interface, SERIAL_LOCK, usb_snapshot


STATE = HERE / ".state"
RETRY_SECONDS = 10


def log(interface, message):
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    message = re.sub(r"[\x00-\x1f\x7f-\x9f]", "?", message)
    print(f"{stamp} {interface}: {message}", flush=True)


class Reporter:
    """Send display-only lifecycle stages to the PhysicalOS console without blocking discovery."""

    def __init__(self, port):
        self.url = f"http://127.0.0.1:{port}/api/discovery/report"
        self.queue = SimpleQueue()
        Thread(target=self.send, daemon=True).start()

    def send(self):
        while True:
            body = json.dumps(self.queue.get()).encode()
            request = urllib.request.Request(self.url, body, {"Content-Type": "application/json"})
            try:
                urllib.request.urlopen(request, timeout=2).close()
            except OSError:
                pass


REPORTER = None


def stage(interface, name, probe=None, detail="", capabilities=()):
    if REPORTER is None:
        return
    transport = interface.transport if interface.transport in {"usb", "network", "serial", "wifi"} else "usb"
    item = {"connection": interface.connection[:200], "stage": name, "transport": transport,
            "interface": interface.name[:200], "product": interface.product[:200], "vid": interface.vid[:8],
            "pid": interface.pid[:8], "detail": detail[:500], "capabilities": list(capabilities)[:64]}
    if probe is not None and probe.device_id:
        item["device_id"] = probe.device_id[:128]
    if probe is not None and probe.manifest:
        item["hardware"] = str(probe.manifest.get("hardware", ""))[:200]
    REPORTER.queue.put(item)


def report(state, interface, evidence):
    directory = state / "unknown"
    directory.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
    file = directory / f"{stamp}-{Path(interface.name).name}.json"
    temporary = file.with_suffix(".tmp")
    temporary.touch(mode=0o600)
    temporary.write_text(json.dumps({**interface.report(), "status": "desconocido",
                                     "probe": evidence}, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(file)
    log(interface.name, f"desconocido → {file}")
    stage(interface, "unknown", detail=file.name)


def collect(process, lines):
    with process.stdout:
        for line in process.stdout:
            lines.put(line.rstrip()[:500])


@dataclass
class Attachment:
    interface: Interface
    future: Future = None
    retry_at: float = 0
    probe: Probe = None
    last_evidence: dict = field(default_factory=dict)
    process: subprocess.Popen = None
    stage: TemporaryDirectory = None
    lines: SimpleQueue = None
    deployed: bool = False
    serial_locked: bool = False

    def drain(self, adapters):
        if self.lines is None:
            return
        name = self.interface.name
        device_id = self.probe.device_id
        while True:
            try:
                line = self.lines.get_nowait()
            except Empty:
                return
            camera_registration = re.search(
                rf"\bregistered device={re.escape(device_id)} epoch=(\d+) mode=PHYSICAL\b", line
            )
            stick_registration = re.fullmatch(rf"Registered {re.escape(device_id)} epoch (\d+)", line)
            registration = camera_registration or stick_registration
            camera_test = re.search(r"\bcamera probe passed \(\d+x\d+ [\w/]+\)", line)
            if not self.deployed and (registration or camera_test or line == "Wi-Fi connected"):
                self.stage.cleanup()
                self.stage = None
                self.deployed = True
                log(name, f"{device_id} → adaptador desplegado y en ejecución")
                stage(self.interface, "deployed", self.probe)
            if registration:
                log(name, f"{device_id} → registrado (§10, época {registration[1]})")
                capabilities = ", ".join(adapters.capabilities(self.probe.manifest))
                log(name, f"{device_id} → capacidades declaradas: {capabilities}")
                stage(self.interface, "registered", self.probe, f"epoch {registration[1]}")
                stage(self.interface, "capabilities", self.probe, capabilities=adapters.capabilities(self.probe.manifest))
            if camera_test:
                log(name, f"{device_id} → autoprueba JPEG superada")
            if "already has a running adapter" in line:
                log(name, f"{device_id} → sesión de despliegue previa activa")
            if line.startswith("self-test unavailable: "):
                log(name, f"{device_id} → {line}")
            if "device request failed" in line or line.startswith("Device API "):
                status = re.search(r"\b[45]\d\d\b", line)
                log(name, f"{device_id} → error del servidor" + (f" HTTP {status[0]}" if status else ""))
            marker = next((marker for marker in ("Permission denied", "Host key verification failed",
                                                 "PineaCam inesperada", "camera probe failed")
                           if marker in line), None)
            if marker:
                log(name, f"{device_id} → {marker}")
                stage(self.interface, "error", self.probe, marker)

    def record_probe_failure(self, state, evidence):
        if evidence == self.last_evidence:
            return
        self.last_evidence = evidence
        if self.interface.transport == "wifi":
            log(self.interface.name, evidence.get("ssh") or evidence["error"])
        else:
            report(state, self.interface, evidence)

    def retry_later(self):
        self.retry_at = monotonic() + RETRY_SECONDS
        if self.interface.transport == "wifi":
            self.probe = None

    def stop(self):
        if self.future is not None:
            self.future.cancel()
        if self.process and self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.process.wait()
            except ProcessLookupError:
                pass
        if self.stage:
            self.stage.cleanup()
        if self.serial_locked:
            SERIAL_LOCK.rmdir()
            self.serial_locked = False
        self.process = self.stage = self.lines = None
        self.deployed = False


def identity_running(active, device_id):
    return any(item.process and item.probe.device_id == device_id for item in active.values())


def advance(attachment, adapters, executor, state, active, observe):
    interface = attachment.interface
    wifi = interface.transport == "wifi"
    if attachment.process:
        attachment.drain(adapters)
        if (status := attachment.process.poll()) is None:
            return
        log(interface.name, f"{attachment.probe.device_id} → adaptador detenido ({status}); reintento programado")
        stage(interface, "error", attachment.probe, f"adapter exited ({status}); retrying")
        attachment.stop()
        attachment.retry_later()
    if monotonic() < attachment.retry_at:
        return
    if wifi and attachment.future is None and identity_running(active, interface.name):
        attachment.retry_later()
        return
    if attachment.probe is None:
        if attachment.future is None:
            attachment.future = executor.submit(adapters.identify, interface)
        if not attachment.future.done():
            return
        try:
            probe = attachment.future.result()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            probe = None
            attachment.record_probe_failure(state, {"error": type(error).__name__})
        attachment.future = None
        if probe is None or probe.retry:
            if probe:
                attachment.record_probe_failure(state, probe.evidence)
            attachment.retry_later()
            return
        attachment.probe = probe
        if not probe.device_id:
            report(state, interface, probe.evidence)
            return
        if not wifi or probe.evidence != attachment.last_evidence:
            link = " por Wi-Fi" if wifi else ""
            log(interface.name, f"identificado{link} como {probe.manifest['hardware']} ({probe.device_id})")
            stage(interface, "identified", probe)
        if wifi:
            attachment.last_evidence = probe.evidence

    probe = attachment.probe
    if observe or not probe.device_id:
        if wifi:
            attachment.retry_later()
        return
    if identity_running(active, probe.device_id):
        log(interface.name, f"{probe.device_id} → identidad activa en otra interfaz")
        attachment.retry_later()
        return
    try:
        if interface.transport == "serial" and not interface.name.startswith("/dev/cu.usbserial"):
            try:
                SERIAL_LOCK.mkdir(mode=0o700)
            except FileExistsError:
                log(interface.name, f"{probe.device_id} → puerto reservado por otra sesión")
                attachment.retry_later()
                return
            attachment.serial_locked = True
        attachment.stage = TemporaryDirectory(prefix="deploy-", dir=state)
        argv, env = adapters.launch(interface, probe, Path(attachment.stage.name))
        attachment.process = subprocess.Popen(
            argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            cwd=ROOT, start_new_session=True, text=True, errors="replace",
        )
    except (OSError, ValueError) as error:
        log(interface.name, f"{probe.device_id} → error al preparar el despliegue ({error})")
        stage(interface, "error", probe, "deployment could not start")
        attachment.stop()
        attachment.retry_later()
        return
    log(interface.name, f"{probe.device_id} → desplegando adaptador")
    stage(interface, "deploying", probe)
    attachment.lines = SimpleQueue()
    Thread(target=collect, args=(attachment.process, attachment.lines), daemon=True).start()


def run(adapters, state, observe):
    global REPORTER
    REPORTER = Reporter(adapters.port)
    stop = Event()
    for command in (signal.SIGINT, signal.SIGTERM):
        signal.signal(command, lambda *_: stop.set())
    active = {}
    with ThreadPoolExecutor(max_workers=4) as executor:
        scan_failed = False
        try:
            while not stop.is_set():
                try:
                    snapshot = usb_snapshot() | adapters.wifi_targets
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    if not scan_failed:
                        log("USB", f"inventario temporalmente no disponible ({type(error).__name__})")
                    scan_failed = True
                    snapshot = {key: item.interface for key, item in active.items()
                                if item.interface.transport != "wifi"} | adapters.wifi_targets
                else:
                    scan_failed = False
                for connection in active.keys() - snapshot.keys():
                    attachment = active.pop(connection)
                    device_id = attachment.probe.device_id if attachment.probe else ""
                    log(attachment.interface.name, f"desconectado {device_id}".rstrip())
                    stage(attachment.interface, "disconnected", attachment.probe)
                    attachment.stop()
                for connection, interface in snapshot.items():
                    if connection not in active:
                        active[connection] = Attachment(interface)
                        if interface.transport != "wifi":
                            log(interface.name, f"conectado {interface.product or interface.transport} "
                                                f"({interface.vid or '?'}:{interface.pid or '?'})")
                            stage(interface, "connected")
                    if not scan_failed or interface.transport == "wifi":
                        advance(active[connection], adapters, executor, state, active, observe)
                stop.wait(1)
        finally:
            for attachment in active.values():
                attachment.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observe", action="store_true", help="Identifica dispositivos USB y Wi-Fi sin desplegar.")
    parser.add_argument("--server-port", type=int, help="Puerto HTTP del servidor Physical OS.")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("El inventario USB requiere macOS.")
    try:
        settings = read_env(HERE / ".env")
        if args.server_port is not None:
            settings["DISCOVERY_SERVER_PORT"] = str(args.server_port)
        adapters = Adapters(settings)
        STATE.mkdir(mode=0o700, exist_ok=True)
        with (STATE / "daemon.lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                parser.exit(1, "Ya hay un demonio de descubrimiento activo en este checkout.\n")
            run(adapters, STATE, args.observe)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Discovery: {error}\n")


if __name__ == "__main__":
    main()
