"""Identify supported boards and launch the external adapters."""

from dataclasses import dataclass
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
from string import Formatter
import subprocess
import sys

from .macos import Interface, SERIAL_LOCK, serial_banner, serial_in_use, ssh_banner, usb_ipv4, wifi_ipv4


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
MAC = re.compile(r"(?:[a-f0-9]{2}:){5}[a-f0-9]{2}")
LOCAL_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+local\.?", re.IGNORECASE)
DEVICE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
GENERIC_IDENTITIES = {"usb_serial": "serial", "usb_location": "location"}
BUILTIN_ADAPTERS = {"pinecone", "m5_stick_s3"}
MATCH_FIELDS = {"transport", "vid", "pid", "product", "manufacturer"}
STICK_PROBE = (
    "import os, M5; machine = os.uname().machine; "
    "print('PHYSICALOS_MICROPYTHON', machine)"
)


@dataclass(frozen=True)
class Probe:
    manifest: dict
    evidence: dict
    device_id: str = ""
    retry: bool = False
    voice_usb: bool = False


def read_env(path):
    values = {}
    if path.exists():
        if path.stat().st_mode & 0o077:
            raise ValueError("El archivo .env debe tener permisos 0600.")
        for number, line in enumerate(path.read_text().splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.partition("=")
            if not separator or not ENV_NAME.fullmatch(key):
                raise ValueError(f"Clave .env inválida en línea {number}.")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values[key] = value
    return values


def expand(value, fields):
    if not isinstance(value, str):
        raise ValueError("Las plantillas de entrypoint deben ser cadenas.")
    for _, name, spec, conversion in Formatter().parse(value):
        if name is not None and (name not in fields or spec or conversion):
            raise ValueError("Variable de entrypoint desconocida o no admitida.")
    return value.format_map(fields)


class Adapters:
    def __init__(self, settings, learned=None):
        self.base = settings = dict(settings)
        self.learned = Path(learned) if learned else None
        learned_manifests = []
        if self.learned is not None:
            learned_settings = read_env(self.learned / "pairings.env")
            ids = [value for value in (settings.get("DISCOVERY_DEVICE_IDS", ""),
                                       learned_settings.pop("DISCOVERY_DEVICE_IDS", "")) if value]
            settings = {**learned_settings, **settings, "DISCOVERY_DEVICE_IDS": ",".join(ids)}
            learned_manifests = sorted(self.learned.glob("*/manifest.json"))
        self.settings = settings
        self.manifests = [json.loads(path.read_text())
                          for path in [*sorted((HERE / "manifests").glob("*.json")), *learned_manifests]]
        self.mpremote = settings.get("DISCOVERY_MPREMOTE") or "mpremote"
        self.pinecone_root = Path(settings.get("DISCOVERY_PINECONE_REPO") or ROOT).expanduser().resolve()
        self.stick_root = Path(settings.get("DISCOVERY_STICK_REPO") or ROOT).expanduser().resolve()
        self.port = int(settings.get("DISCOVERY_SERVER_PORT") or "8000")
        if not 1 <= self.port <= 65535:
            raise ValueError("DISCOVERY_SERVER_PORT debe estar entre 1 y 65535.")
        self.pairings = {}
        self.wifi_targets = {}
        profile_keys = set()
        wifi_macs = set()
        for device_id in settings.get("DISCOVERY_DEVICE_IDS", "").split(","):
            device_id = device_id.strip()
            if not device_id:
                continue
            profile = device_id.upper().replace("-", "_")
            if not DEVICE_ID.fullmatch(device_id) or profile in profile_keys:
                raise ValueError("DISCOVERY_DEVICE_IDS debe tener identificadores válidos y únicos.")
            profile_keys.add(profile)
            for field in ("ETH0_MAC", "USB_SERIAL", "USB_LOCATION"):
                value = self.device_setting(device_id, field)
                if not value:
                    continue
                if field == "ETH0_MAC":
                    value = value.lower()
                    if not MAC.fullmatch(value):
                        raise ValueError(f"MAC eth0 inválida para {device_id}.")
                key = (field, value)
                if key in self.pairings:
                    raise ValueError(f"Identidad de hardware repetida para {device_id}.")
                self.pairings[key] = device_id

            host = self.device_setting(device_id, "WIFI_HOST")
            if not host:
                continue
            try:
                ipaddress.IPv4Address(host)
            except ValueError:
                if len(host) > 254 or not LOCAL_HOST.fullmatch(host):
                    raise ValueError(f"WIFI_HOST debe ser un nombre .local o una IPv4 para {device_id}.") from None
            wlan0_mac = self.device_setting(device_id, "WLAN0_MAC").lower()
            eth0_mac = self.device_setting(device_id, "ETH0_MAC").lower()
            if not MAC.fullmatch(wlan0_mac) or not MAC.fullmatch(eth0_mac):
                raise ValueError(f"El perfil Wi-Fi de {device_id} requiere las MAC de wlan0 y eth0.")
            if wlan0_mac in wifi_macs:
                raise ValueError(f"MAC wlan0 repetida para {device_id}.")
            wifi_macs.add(wlan0_mac)
            connection = f"wifi:{device_id}"
            self.wifi_targets[connection] = Interface(connection, "wifi", device_id, product="PineaCam")

    def device_setting(self, device_id, suffix):
        key = device_id.upper().replace("-", "_")
        return self.settings.get(f"DISCOVERY_DEVICE_{key}_{suffix}", "")

    def ssh_env(self):
        env = {**os.environ, "PATH": f"{HERE / 'bin'}:{os.defpath}:{os.environ.get('PATH', '')}"}
        env["DISCOVERY_SSH_PASSWORD"] = self.settings.get("DISCOVERY_PINECONE_SSH_PASSWORD", "")
        return env

    def identify(self, interface):
        if interface.transport == "wifi":
            if self.wifi_targets.get(interface.connection) != interface:
                return Probe({}, {"ssh": "perfil Wi-Fi no configurado"})
            manifest = next((entry for entry in self.manifests if entry["adapter_kind"] == "pinecone"), None)
            if manifest is None:
                raise ValueError("Falta el manifiesto de PineaCam para discovery por Wi-Fi.")
            return self.pinecone_probe(interface, manifest)

        matches = [entry for entry in self.manifests if all(
            getattr(interface, key, None) == value for key, value in entry["match"].items()
        )]
        manifest = next((entry for entry in matches if entry["adapter_kind"] in BUILTIN_ADAPTERS), {})
        if interface.transport in {"serial", "usb"} and (
                interface.product == "StickS3" or interface.product.startswith("StickS3_")):
            device_id = self.pairings.get(("USB_SERIAL", interface.serial), "")
            if manifest.get("adapter_kind") == "m5_stick_s3" and device_id and not interface.simulated:
                return self.identify_paired_stick(interface, manifest, device_id)
            return Probe({"hardware": "StickS3"}, {"status": "descriptores USB"}, voice_usb=True)
        if not manifest and matches:
            if len(matches) != 1:
                return Probe({}, {"manifest": "coincidencia ambigua"})
            return self.generic_probe(interface, matches[0])
        if manifest.get("identity") == "eth0_mac":
            return self.pinecone_probe(interface, manifest)
        if interface.transport == "usb" or interface.name.startswith("/dev/cu.usbserial"):
            return Probe({}, {"status": "descriptores USB; sin sondeo activo"})
        if interface.simulated:
            return Probe({}, {"status": "puerto serie simulado; sin sondeo activo"})
        if interface.transport == "serial":
            try:
                SERIAL_LOCK.mkdir(mode=0o700)
            except FileExistsError:
                return Probe(manifest, {"serial": "puerto reservado por otra sesión"}, retry=True)
            try:
                return Probe({}, {"serial": serial_banner(interface.name)})
            finally:
                SERIAL_LOCK.rmdir()
        local, peer = usb_ipv4(interface.name, maixcam=False)
        return Probe({}, {"local_ipv4": local, "dhcp_peer": peer,
                          "ssh_banner": ssh_banner(interface.name, peer) if peer else None})

    def generic_probe(self, interface, manifest):
        identity = manifest.get("identity")
        match = manifest["match"]
        if (manifest.get("schema_version") != 1 or not {"transport", "vid", "pid"} <= match.keys()
                or not match.keys() <= MATCH_FIELDS or identity not in GENERIC_IDENTITIES
                or match["transport"] not in {"serial", "network", "usb"}
                or any(not isinstance(value, str) or not value for value in match.values())):
            return Probe({}, {"manifest": "coincidencia o identidad genérica no admitida"})
        value = getattr(interface, GENERIC_IDENTITIES[identity])
        device_id = self.pairings.get((identity.upper(), value), "")
        return Probe(manifest, {identity: value, "paired": bool(device_id)}, device_id)

    def pinecone_probe(self, interface, manifest):
        wifi = interface.transport == "wifi"
        if wifi:
            local, peer = wifi_ipv4(
                self.device_setting(interface.name, "WIFI_HOST"),
                self.device_setting(interface.name, "WLAN0_MAC").lower(),
            )
            alias = f"physical-os-{interface.name}"
            proxy = []
        else:
            local, peer = usb_ipv4(interface.name, maixcam=True)
            alias = self.settings.get("DISCOVERY_PINECONE_PROBE_HOST_KEY_ALIAS") or peer
            proxy = ["-o", f"ProxyCommand=/usr/bin/nc -4 -n -b {interface.name} -G 4 %h %p"]
        evidence = {"local_ipv4": local, "peer_ipv4": peer}
        if not peer:
            waiting = ("en espera del host Wi-Fi con la MAC configurada" if wifi
                       else "en espera de la dirección IPv4 USB")
            return Probe(manifest, {**evidence, "ssh": waiting}, retry=True)
        user = self.settings.get("DISCOVERY_PINECONE_SSH_USER") or "root"
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", alias) or not re.fullmatch(r"[a-zA-Z0-9_.-]+", user):
            raise ValueError("Usuario SSH o alias de clave SSH inválido.")
        command = [
            str(HERE / "bin/ssh"), "-T", "-o", "ConnectTimeout=4",
            "-o", f"HostKeyAlias={alias}", "-o", "ControlPath=none",
            *proxy, "-l", user, "--", peer, "hostname; cat /sys/class/net/eth0/address",
        ]
        try:
            result = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL,
                                    env=self.ssh_env(), timeout=8, check=False)
        except subprocess.TimeoutExpired:
            return Probe(manifest, {**evidence, "ssh": "timeout"}, retry=True)
        if result.returncode:
            stderr = result.stderr.decode(errors="replace")
            reason = next((line for line in ("Host key verification failed", "Permission denied",
                                            "REMOTE HOST IDENTIFICATION HAS CHANGED")
                           if line in stderr), "conexión no disponible")
            if not wifi:
                evidence["ssh_banner"] = ssh_banner(interface.name, peer)
            return Probe(manifest, {**evidence, "ssh": reason}, retry=True)
        lines = result.stdout.decode(errors="replace").splitlines()
        if len(lines) != 2 or not re.fullmatch(r"[A-Za-z0-9_.-]{1,253}", lines[0]):
            return Probe(manifest, {**evidence, "ssh": "respuesta de identidad inválida"}, retry=wifi)
        hostname, mac = lines[0], lines[1].lower()
        if not MAC.fullmatch(mac):
            return Probe(manifest, {**evidence, "ssh": "sin MAC eth0 válida"}, retry=wifi)
        device_id = self.pairings.get(("ETH0_MAC", mac), "")
        if wifi and device_id != interface.name:
            return Probe(manifest, {**evidence, "ssh": "MAC eth0 ajena al perfil Wi-Fi"}, retry=True)
        return Probe(manifest, {**evidence, "hostname": hostname, "eth0_mac": mac}, device_id)

    def identify_paired_stick(self, interface, manifest, device_id):
        reserved = Probe(manifest, {"serial": "puerto reservado por otra sesión"}, retry=True, voice_usb=True)
        try:
            SERIAL_LOCK.mkdir(mode=0o700)
        except FileExistsError:
            return reserved
        try:
            if serial_in_use(interface.name):
                return reserved
            return self.stick_probe(interface, manifest, device_id)
        finally:
            SERIAL_LOCK.rmdir()

    def stick_probe(self, interface, manifest, device_id):
        try:
            result = subprocess.run([self.mpremote, "connect", interface.name, "resume", "exec", STICK_PROBE],
                                    capture_output=True, stdin=subprocess.DEVNULL, timeout=8, check=False)
        except (FileNotFoundError, subprocess.TimeoutExpired) as error:
            return Probe(manifest, {"repl": type(error).__name__}, retry=True, voice_usb=True)
        match = re.search(rb"(?m)^PHYSICALOS_MICROPYTHON ([ -~]{1,120})\r?$", result.stdout)
        if result.returncode or not match or not re.search(rb"ESP32[- ]?S3|StickS3", match[1], re.I):
            return Probe(manifest, {"repl": "MicroPython ESP32-S3 con módulo M5 sin confirmar"},
                         retry=True, voice_usb=True)
        return Probe(manifest, {"repl": match[1].decode(), "module": "M5"}, device_id)

    def capabilities(self, manifest):
        return [entry["name"] for entry in manifest["capabilities"]]

    def launch(self, interface, probe, staging, replace=False):
        device_id = probe.device_id
        token = self.device_setting(device_id, "TOKEN")
        if not token or any(char in token for char in "\r\n\0"):
            raise ValueError("Falta un token válido para la identidad provisionada en el servidor.")
        label = self.device_setting(device_id, "LABEL") or probe.manifest["hardware"]
        if probe.manifest["adapter_kind"] not in BUILTIN_ADAPTERS:
            return self.generic_launch(interface, probe, token, label)
        if probe.manifest["identity"] == "eth0_mac":
            path = self.pinecone_root / probe.manifest["deployment"]
            if not path.is_file():
                raise ValueError("Falta deploy.py de PineaCam. Configura DISCOVERY_PINECONE_REPO.")
            profile = staging / ".env"
            profile.touch(mode=0o600)
            config = {
                "PHYSICAL_OS_DEVICE_URL": f"http://{probe.evidence['local_ipv4']}:{self.port}",
                "PHYSICAL_OS_DEVICE_ID": device_id,
                "PHYSICAL_OS_DEVICE_TOKEN": token,
                "PHYSICAL_OS_DEVICE_LABEL": label,
                "PINECONE_EXPECTED_ETH_MAC": probe.evidence["eth0_mac"],
                "PINECONE_EXPECTED_HOSTNAME": probe.evidence["hostname"],
                "PINECONE_SSH_USER": self.settings.get("DISCOVERY_PINECONE_SSH_USER") or "root",
                "PINECONE_SSH_PORT": "22",
                "PINECONE_REMOTE_PYTHON": self.settings.get("DISCOVERY_PINECONE_REMOTE_PYTHON") or "python3",
                "PINECONE_START_HOST": "",
            }
            profile.write_text("".join(f"{key}={value}\n" for key, value in config.items()))
            endpoint = (["--host", probe.evidence["peer_ipv4"]] if interface.transport == "wifi"
                        else ["--interface", interface.name])
            argv = [sys.executable, "-u", str(path), "--config", str(profile), *endpoint]
            if replace:
                argv.append("--replace")
            return argv, self.ssh_env()

        path = self.stick_root / probe.manifest["deployment"]
        if not path.is_file():
            raise ValueError("Falta deploy.sh de StickS3. Configura DISCOVERY_STICK_REPO.")
        wifi_ssid = self.settings.get("DISCOVERY_STICK_WIFI_SSID")
        lan = self.settings.get("DISCOVERY_STICK_MAC_LAN_IPV4", "")
        if not wifi_ssid or not lan:
            raise ValueError("Configura DISCOVERY_STICK_WIFI_SSID y DISCOVERY_STICK_MAC_LAN_IPV4.")
        address = ipaddress.IPv4Address(lan)
        if address.is_loopback or address.is_unspecified or address.is_multicast or address.is_link_local:
            raise ValueError("DISCOVERY_STICK_MAC_LAN_IPV4 debe ser una dirección alcanzable por Wi-Fi.")
        (staging / "dev").mkdir()
        shutil.copy2(path, staging / "dev/deploy.sh")
        shutil.copytree(path.parent.parent / "src", staging / "src")
        config = staging / "config.json"
        config.touch(mode=0o600)
        config.write_text(json.dumps({
            "device_id": device_id, "device_label": label, "device_token": token,
            "device_url": f"http://{address}:{self.port}", "wifi_ssid": wifi_ssid,
            "wifi_password": self.settings.get("DISCOVERY_STICK_WIFI_PASSWORD", ""),
        }))
        mpremote = shutil.which(self.mpremote)
        if not mpremote:
            raise ValueError("No se encontró mpremote.")
        return ["/bin/sh", str(staging / "dev/deploy.sh"), interface.name], {
            **os.environ, "MPREMOTE": mpremote, "PYTHONUNBUFFERED": "1",
        }

    def generic_launch(self, interface, probe, token, label):
        manifest = probe.manifest
        name = manifest.get("deployment")
        if not isinstance(name, str) or not name or Path(name).is_absolute():
            raise ValueError("El manifiesto debe declarar deployment relativo al checkout.")
        deployment = (ROOT / name).resolve()
        if not deployment.is_relative_to(ROOT) or not deployment.is_file():
            raise ValueError("El deployment debe existir dentro del checkout.")

        server_url = (self.device_setting(probe.device_id, "URL") or self.settings.get("DISCOVERY_SERVER_URL")
                      or f"http://127.0.0.1:{self.port}")
        fields = {
            "deployment": str(deployment), "python": sys.executable, "server_url": server_url,
            "server_port": str(self.port), "device_id": probe.device_id, "interface": interface.name,
            "label": label, "connection": interface.connection,
        }
        entrypoint = manifest.get("entrypoint")
        if entrypoint is None:
            uv = os.environ.get("UV") or shutil.which("uv")
            if not uv:
                raise ValueError("No se encontró uv para lanzar el adaptador genérico.")
            entrypoint = [uv, "run", "python", "{deployment}"]
        if not isinstance(entrypoint, list) or not entrypoint:
            raise ValueError("entrypoint debe ser una lista de comando y argumentos.")
        argv = [expand(value, fields) for value in entrypoint]
        if not argv[0]:
            raise ValueError("entrypoint requiere un comando.")

        custom = manifest.get("environment", {})
        if not isinstance(custom, dict) or any(not ENV_NAME.fullmatch(key) for key in custom):
            raise ValueError("environment debe declarar variables de entorno válidas.")
        env = {
            **os.environ,
            **{key: expand(value, {**fields, "token": token}) for key, value in custom.items()},
            "PHYSICAL_OS_DEVICE_URL": server_url,
            "PHYSICAL_OS_DEVICE_TOKEN": token,
            "PHYSICAL_OS_DEVICE_ID": probe.device_id,
            "PHYSICAL_OS_DEVICE_LABEL": label,
            "PHYSICAL_OS_DEVICE_PORT": interface.name,
            "PYTHONUNBUFFERED": "1",
        }
        return argv, env
