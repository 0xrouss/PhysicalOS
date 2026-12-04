"""Install, inspect or remove the Physical OS user service on macOS."""

import argparse
from ipaddress import IPv4Address
import os
from pathlib import Path
import plistlib
import shutil
import signal
import socket
import subprocess
import sys
from threading import Event
from time import monotonic

import httpx

from physical_os.storage import Settings

from .adapters import HERE, ROOT, Adapters, read_env


LABEL = "org.physicalos.discovery"
LAUNCHCTL = "/bin/launchctl"


def launchctl(*arguments, check=True):
    return subprocess.run([LAUNCHCTL, *map(str, arguments)], check=check)


def loaded(target):
    return subprocess.run([LAUNCHCTL, "print", target], capture_output=True).returncode == 0


def install(settings, domain, target, plist, logs):
    if not (HERE / ".env").is_file():
        raise ValueError("Prepara primero discovery/.env con permisos 0600.")
    Adapters(read_env(HERE / ".env"))
    executable = os.environ.get("UV") or shutil.which("uv")
    if not executable or not Path(executable).is_absolute():
        raise ValueError("No se encontró la ruta absoluta al ejecutable uv.")
    if loaded(target) and not plist.is_file():
        raise ValueError("Ya hay un servicio con esta etiqueta. Comprueba su origen con status.")

    logs.mkdir(mode=0o700, parents=True, exist_ok=True)
    plist.parent.mkdir(parents=True, exist_ok=True)
    arguments = [executable, "run", "--locked", "--with", "mpremote==1.27.0",
                 "python", "-m", "discovery.service", "run",
                 "--host", settings.host, "--port", str(settings.port)]
    configuration = plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": arguments,
        "WorkingDirectory": str(ROOT),
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "ExitTimeOut": 30,
        "StandardOutPath": str(logs / "stdout.log"),
        "StandardErrorPath": str(logs / "stderr.log"),
    })
    created = False
    try:
        with plist.open("xb") as stream:
            created = True
            stream.write(configuration)
    except FileExistsError:
        if plist.read_bytes() != configuration:
            raise ValueError("El servicio instalado usa otra configuración. Ejecuta uninstall antes de cambiarla.")
    try:
        if not loaded(target):
            launchctl("bootstrap", domain, plist)
    except (OSError, subprocess.CalledProcessError):
        if created and not loaded(target):
            plist.unlink(missing_ok=True)
        raise
    print(f"Servicio instalado. Logs en {logs}")


def uninstall(target, plist):
    if not plist.is_file():
        if loaded(target):
            raise ValueError("El servicio activo no corresponde al plist de usuario esperado.")
        print("Servicio sin instalar.")
        return
    if loaded(target):
        launchctl("bootout", target)
    plist.unlink()
    print("Servicio desinstalado. Se conservan la configuración, los datos y los logs.")


def stop_process(process, timeout=6):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def wait_for_server(server, address, port, stop):
    clock = monotonic() + 30
    url = f"http://{address}:{port}/healthz"
    with httpx.Client(trust_env=False, timeout=0.5) as client:
        while not stop.is_set() and server.poll() is None and monotonic() < clock:
            try:
                reply = client.get(url)
                if reply.is_success and reply.json().get("ok") is True and server.poll() is None:
                    return True
            except (httpx.HTTPError, ValueError):
                pass
            stop.wait(0.2)
    return False


def run(settings):
    stop = Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    address = "127.0.0.1" if settings.host == "0.0.0.0" else settings.host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        if probe.connect_ex((address, settings.port)) == 0:
            raise ValueError(f"Ya hay un proceso escuchando en {address}:{settings.port}.")
    server = subprocess.Popen([
        sys.executable, "-u", "-m", "physical_os.cli", "serve", "--profile", "physical",
        "--host", settings.host, "--port", str(settings.port),
    ])
    discovery = None
    try:
        if not wait_for_server(server, address, settings.port, stop):
            if stop.is_set():
                return
            raise ValueError("Physical OS no alcanzó el estado listo. Consulta stderr.log.")
        if not stop.is_set():
            discovery = subprocess.Popen([
                sys.executable, "-u", "-m", "discovery", "--server-port", str(settings.port),
            ])
            while not stop.wait(0.25):
                for name, process in (("Physical OS", server), ("Discovery", discovery)):
                    if process.poll() is not None:
                        raise ValueError(f"{name} terminó con código {process.returncode}.")
    finally:
        if discovery is not None:
            stop_process(discovery, timeout=20)
        stop_process(server)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for command in ("install", "run"):
        options = actions.add_parser(command)
        options.add_argument("--host", type=IPv4Address, default="0.0.0.0")
        options.add_argument("--port", type=int, choices=range(1, 65536), metavar="PORT")
    actions.add_parser("status")
    actions.add_parser("uninstall")
    args = parser.parse_args()
    if sys.platform != "darwin" or os.getuid() == 0:
        parser.error("Ejecuta este comando como usuario de una sesión de macOS, sin sudo.")
    library = Path.home() / "Library"
    plist = library / "LaunchAgents" / f"{LABEL}.plist"
    logs = library / "Logs" / "PhysicalOS"
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{LABEL}"
    try:
        if args.action == "status":
            print(f"Configuración: {plist}\nLogs: {logs}", flush=True)
            if loaded(target):
                launchctl("print", target)
            else:
                print("Servicio instalado pero no cargado." if plist.is_file() else "Servicio sin instalar.")
            return
        if args.action == "uninstall":
            uninstall(target, plist)
            return
        os.chdir(ROOT)
        settings = Settings.load(profile="physical", host=str(args.host), port=args.port)
        if args.action == "run":
            run(settings)
        else:
            install(settings, domain, target, plist, logs)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Discovery: {error}\n")


if __name__ == "__main__":
    main()
