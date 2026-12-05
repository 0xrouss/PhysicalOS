"""One-minute readiness check before a demo: `physical-os preflight`.

Every check is read-only: no capture, no motion, nothing written to a device.
"""

import asyncio
from dataclasses import dataclass
import glob
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from time import monotonic

import httpx

from .storage import Problem, Settings


ROOT = Path(__file__).resolve().parents[2]
OPENCLAW_VERSION = "2026.12.2"
LAUNCHD_LABEL = "org.physicalos.discovery"
WHISPER_MODEL = Path.home() / ".cache/whisper/ggml-small.bin"
STICK_SCRIPT = ROOT / "firmware/m5_stick_s3/src/physicalos_voice.py"
STICK_LOCK = Path("/tmp/sticks3-usb.lock")
ARM_SDK = Path.home() / ".cache/physical-os"


@dataclass
class Result:
    area: str
    level: str  # OK, AVISO or FALLO
    detail: str
    fix: str = ""


def ok(area, detail):
    return Result(area, "OK", detail)


def warn(area, detail, fix=""):
    return Result(area, "AVISO", detail, fix)


def fail(area, detail, fix=""):
    return Result(area, "FALLO", detail, fix)


async def run(*command, timeout=10, env=None):
    """Run a command and return (returncode, combined output); 127 when it is missing."""
    try:
        process = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env,
        )
    except FileNotFoundError:
        return 127, ""
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        return 124, "timeout"
    return process.returncode, output.decode(errors="replace")


def dotenv(path):
    values = {}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return values
    for line in lines:
        match = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)", line)
        if match:
            values[match[1]] = match[2].strip().strip("'\"")
    return values


def sim_token_dirs():
    """Directories printed by `physical-os demo` / `python -m adapters.sim`, newest first."""
    pattern = str(Path(tempfile.gettempdir()) / "physical-os-sim-*" / "mcp-token")
    return [Path(path).parent for path in sorted(glob.glob(pattern), key=os.path.getmtime, reverse=True)]


async def listeners(port):
    code, output = await run("lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpcn")
    found, pid, command = {}, None, ""
    for line in output.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("c"):
            command = line[1:]
        elif line.startswith("n") and pid:
            found.setdefault(pid, (command, []))[1].append(line[1:])
    return found


async def process_command(pid):
    _, output = await run("ps", "-o", "command=", "-p", str(pid))
    return output.strip()


async def check_port(port):
    found = await listeners(port)
    if not found:
        return fail("Puerto", f"nadie escucha en {port}",
                    "Arranca el servidor: `uv run physical-os demo` (simulado) o el servicio de discovery (físico).")
    if len(found) > 1:
        details = []
        for pid, (_, addresses) in found.items():
            command = await process_command(pid)
            checkout = re.search(r"([^/\s]+)/\.venv/", command)
            program = re.search(r"(physical-os\b.*|-m \S+.*)$", command)
            details.append(f"pid {pid} {'/'.join(addresses)} ({checkout[1] if checkout else '?'}: "
                           f"{program[1][:60] if program else command[-60:]})")
        return fail("Puerto", f"{len(found)} procesos escuchan en {port}; el Mac y los dispositivos pueden hablar con servidores distintos: "
                    + " | ".join(details), "Deja uno solo: para los demás con `kill <pid>` o `uv run python -m discovery.service uninstall`.")
    pid, (_, addresses) = next(iter(found.items()))
    return ok("Puerto", f"un servidor en {', '.join(addresses)} (pid {pid})")


def credentials(settings, token_dir):
    """Candidate (source, mcp, operator) token pairs, in the order to try them."""
    pairs = []
    if token_dir:
        pairs.append((str(token_dir), *(Path(token_dir, f"{role}-token").read_text().strip() for role in ("mcp", "operator"))))
    if settings:
        pairs.append((".env", settings.mcp_token, settings.operator_token))
    for directory in sim_token_dirs()[:3]:
        try:
            pairs.append((str(directory), *((directory / f"{role}-token").read_text().strip() for role in ("mcp", "operator"))))
        except OSError:
            continue
    return pairs


async def check_server(base, pairs):
    """Health, console page, operator token and MCP inventory. Returns results and the working token pair."""
    results = []
    async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=4) as client:
        started = monotonic()
        try:
            health = await client.get("/healthz")
            health.raise_for_status()
        except httpx.HTTPError as error:
            return [fail("Servidor", f"{base}/healthz no responde ({type(error).__name__})",
                         "Arranca el servidor o revisa `~/Library/Logs/PhysicalOS/stderr.log`.")], None
        results.append(ok("Servidor", f"{base}/healthz en {round((monotonic() - started) * 1000)} ms"))
        page = await client.get("/")
        if page.is_success and "<html" in page.text.lower():
            results.append(ok("Consola", f"{base}/ sirve la consola"))
        else:
            results.append(fail("Consola", f"{base}/ devolvió {page.status_code}", "Revisa los logs del servidor."))
        for source, mcp_token, operator_token in pairs:
            reply = await client.get("/api/operator/state", headers={"Authorization": f"Bearer {operator_token}"})
            if reply.is_success:
                results.append(ok("Token consola", f"token de operador válido ({source}); entra con `uv run physical-os token`"
                                  if source == ".env" else f"token de operador válido ({source})"))
                return results, (source, mcp_token, operator_token, reply.json())
        results.append(fail("Token consola", "ningún token de operador conocido es válido para este servidor",
                            "Usa `--token-dir` con el directorio que imprime la demo, o `uv run physical-os token`."))
    return results, None


async def check_mcp(base, mcp_token):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    import httpx2

    started = monotonic()
    try:
        async with (
            asyncio.timeout(8),
            httpx2.AsyncClient(headers={"Authorization": f"Bearer {mcp_token}"}, trust_env=False) as http,
            streamable_http_client(base + "/mcp", http_client=http) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            tools = {tool.name for tool in (await session.list_tools()).tools}
            listing = await session.call_tool("physical_list", {"online_only": False})
    except Exception as error:  # noqa: BLE001 - any transport failure is a failed check
        return [fail("MCP", f"/mcp no responde ({type(error).__name__}: {str(error)[:120]})",
                     "Comprueba el token MCP y que el servidor sea el de este checkout.")], []
    expected = {"physical_list", "physical_execute", "physical_status", "physical_when"}
    elapsed = round((monotonic() - started) * 1000)
    if not expected <= tools:
        return [fail("MCP", f"faltan herramientas: {sorted(expected - tools)}")], []
    devices = (listing.structured_content or {}).get("devices", [])
    return [ok("MCP", f"{len(expected)} herramientas y physical_list en {elapsed} ms")], devices


def check_devices(devices, profile_hint):
    results = []
    online = [d for d in devices if d["status"] == "online"]
    offline = [d["device_id"] for d in devices if d["status"] != "online"]
    real = [d for d in online if not d["simulated"] and not d.get("virtual")]
    simulated = [d for d in online if d["simulated"]]

    def describe(group):
        return ", ".join(
            f"{d['device_id']} ({len([c for c in d['capabilities'] if c['health'] == 'ready'])}/{len(d['capabilities'])} listas)"
            for d in group) or "ninguno"

    results.append(ok("Dispositivos", f"reales online: {describe(real)}"))
    results.append(ok("Dispositivos", f"simulados online: {describe(simulated)}"))
    if offline:
        results.append(warn("Dispositivos", f"registrados pero offline: {', '.join(offline)}",
                            "Si deberían estar: revisa el cable de datos, `discovery/.state` y los logs de discovery."))
    cameras = [d for d in online if any(c["name"] == "vision.capture.v1" and c["health"] == "ready" for c in d["capabilities"])]
    if not cameras:
        results.append(fail("Cámara", "no hay ninguna cámara lista", "Conecta una PineaCam o arranca la demo simulada."))
    arms = [d for d in online if any(c["name"].startswith("arm.") for c in d["capabilities"])]
    if not arms:
        results.append(warn("Brazo", "no hay brazo online",
                            "Físico: 24 V + XCAN-USB. Simulado: `uv run python -m adapters.seeed_arm.sdk_setup` y reinicia la demo."))
    else:
        for arm in arms:
            stopped = [c["name"] for c in arm["capabilities"] if c["name"].startswith("arm.") and c["health"] != "ready"]
            if stopped:
                results.append(warn("Brazo", f"{arm['device_id']}: capacidades no listas {stopped[:4]}",
                                    "Tras un STOP hay que reiniciar el adaptador del brazo."))
    if profile_hint == "physical" and simulated and not real:
        results.append(warn("Dispositivos", "sólo hay dispositivos simulados en el perfil físico"))
    return results


def check_mission(state):
    mission = (state or {}).get("mission")
    if not mission or mission["status"] in {"completed", "cancelled"}:
        return ok("Misión", "no hay misión abierta: la voz y OpenClaw pueden crear la suya")
    goal = mission.get("goal_text", "")[:60]
    return warn("Misión", f"{mission['mission_id']} sigue {mission['status']} ({goal!r}); un `mission.create` nuevo devolverá MISSION_BUSY",
                "Si no es la de la demo, ciérrala con *Cancel* en la consola.")


async def check_discovery(simulated_only):
    uid = os.getuid()
    plist = Path.home() / "Library/LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
    code, output = await run("/bin/launchctl", "print", f"gui/{uid}/{LAUNCHD_LABEL}", timeout=5)
    level = warn if simulated_only else fail
    if code != 0:
        return level("Discovery", "servicio launchd sin instalar" if not plist.is_file() else "servicio instalado pero no cargado",
                     "Físico: `uv run python -m discovery.service install` (arranca servidor + discovery al iniciar sesión).")
    state = re.search(r"^\s*state = (\S+)", output, re.M)
    runs = re.search(r"^\s*runs = (\d+)", output, re.M)
    if not state or state[1] != "running":
        return level("Discovery", f"servicio launchd en estado {state[1] if state else 'desconocido'}",
                     "Mira `~/Library/Logs/PhysicalOS/stderr.log`; reinstala con uninstall + install.")
    restarts = int(runs[1]) if runs else 0
    if restarts > 3:
        return warn("Discovery", f"servicio en marcha pero reiniciado {restarts} veces",
                    "Busca la causa en `~/Library/Logs/PhysicalOS/stderr.log` (¿puerto ocupado?).")
    return ok("Discovery", "servicio launchd en marcha")


async def check_openclaw(env):
    results = []
    if not shutil.which("openclaw"):
        return [fail("OpenClaw", "`openclaw` no está en el PATH",
                     f"`npm install -g --prefix ~/.local openclaw@{OPENCLAW_VERSION}` y añade ~/.local/bin al PATH.")]
    code, output = await run("openclaw", "--version", timeout=15)
    version = re.search(r"(\d{4}\.\d+\.\d+)", output)
    if not version or version[1] != OPENCLAW_VERSION:
        results.append(warn("OpenClaw", f"versión {version[1] if version else output.strip()[:40]}; ensayado con {OPENCLAW_VERSION}"))
    else:
        results.append(ok("OpenClaw", f"versión {OPENCLAW_VERSION}"))
    config = env.get("OPENCLAW_CONFIG_PATH")
    if not config or not Path(config).is_file():
        results.append(warn("OpenClaw", "OPENCLAW_CONFIG_PATH no apunta a un perfil",
                            "Exporta las variables OPENCLAW_* del apartado «Gateway de OpenClaw» de DEMO.md antes del preflight."))
        return results
    for name in ("PHYSICAL_OS_MCP_TOKEN", "PHYSICAL_OS_MCP_URL"):
        if not env.get(name):
            results.append(fail("OpenClaw", f"falta {name} en el entorno", "Exporta las variables de DEMO.md."))
            return results
    code, output = await run("openclaw", "mcp", "doctor", "physical_os", "--probe", timeout=25, env=env)
    if code == 0 and "physical_os: ok" in output:
        results.append(ok("OpenClaw MCP", "`openclaw mcp doctor physical_os --probe` ok"))
    elif "exclusive offline state ownership" in output:
        # doctor only runs with the Gateway stopped; the token in the environment is checked against the server below.
        results.append(warn("OpenClaw MCP", "el Gateway en marcha tiene el perfil y `mcp doctor` no puede ejecutarse",
                            "Si reiniciasteis `physical-os demo` después del Gateway, reiniciad el Gateway con el token nuevo."))
    else:
        results.append(fail("OpenClaw MCP", f"doctor falló: {output.strip().splitlines()[-1][:120] if output.strip() else code}",
                            "Revisa PHYSICAL_OS_MCP_TOKEN (cambia en cada `physical-os demo`) y PHYSICAL_OS_MCP_URL."))
    port = int(env.get("OPENCLAW_GATEWAY_PORT") or 18793)
    if await listeners(port):
        results.append(ok("Gateway", f"OpenClaw Gateway escucha en {port}"))
    else:
        results.append(warn("Gateway", f"no hay Gateway en {port}; la voz `--openclaw-warm` usará el plan B local",
                            "Arranca `openclaw gateway run ...` (DEMO.md, terminal 2)."))
    return results


async def check_modelbest(key):
    if not key:
        return [fail("ModelBest", "MODELBEST_API_KEY no está en .env",
                     "Añádela a `.env` (no se sube al repo). Sin ella la voz usa el plan B local.")]
    started = monotonic()
    body = {"model": "MiniCPM5-15B-A2.5B", "max_tokens": 5, "messages": [{"role": "user", "content": "ping"}],
            "chat_template_kwargs": {"enable_thinking": False}}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            reply = await client.post("https://api.modelbest.cn/v1/chat/completions", json=body,
                                      headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as error:
        return [fail("ModelBest", f"sin respuesta ({type(error).__name__}): sin Internet o red bloqueada",
                     "La voz pasa sola a «Modo local». Para la skill de OpenClaw prueba el hotspot del móvil.")]
    elapsed = round((monotonic() - started) * 1000)
    if reply.status_code == 401:
        return [fail("ModelBest", "la clave fue rechazada (401)", "Revisa MODELBEST_API_KEY en `.env`.")]
    if not reply.is_success:
        return [fail("ModelBest", f"HTTP {reply.status_code}: {reply.text[:100]}")]
    level = ok if elapsed < 3000 else warn
    return [level("ModelBest", f"MiniCPM5 respondió en {elapsed} ms")]


async def check_fallback(env):
    base = env.get("VOICE_LLM_BASE_URL")
    if not base:
        return [ok("Plan B", "sin LLM local: la voz usa los comandos fijos (foto, ¿qué ves?, izquierda, pinza, inventario)")]
    try:
        async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
            (await client.get(base.rstrip("/") + "/models")).raise_for_status()
    except httpx.HTTPError:
        return [warn("Plan B", f"VOICE_LLM_BASE_URL={base} no responde; se usarían los comandos fijos",
                     "Arranca `llama-server` (adapters/voice/README.md) o quita la variable.")]
    return [ok("Plan B", f"LLM local en {base}")]


async def check_audio():
    results = []
    missing = [tool for tool in ("ffmpeg", "whisper-cli", "say", "afplay") if not shutil.which(tool)]
    if missing:
        results.append(fail("Audio", f"faltan {', '.join(missing)}", "`brew install ffmpeg whisper-cpp`."))
    if not WHISPER_MODEL.is_file():
        results.append(fail("Audio", f"falta el modelo {WHISPER_MODEL}", "Descarga ggml-small.bin (adapters/voice/README.md)."))
    code, output = await run("say", "-v", "?", timeout=5)
    voices = [voice for voice in ("Paulina", "Samantha") if voice not in output]
    if voices:
        results.append(warn("Audio", f"faltan voces de `say`: {', '.join(voices)}",
                            "Ajustes del Sistema → Accesibilidad → Contenido leído → Voces."))
    code, output = await run("osascript", "-e", "get volume settings", timeout=5)
    volume = re.search(r"output volume:(\d+)", output)
    if "output muted:true" in output or (volume and int(volume[1]) < 30):
        results.append(warn("Audio", f"volumen del Mac bajo o silenciado ({volume[1] if volume else '?'}%)",
                            "Sube el volumen si la respuesta sale por el Mac."))
    if not results:
        results.append(ok("Audio", "ffmpeg, whisper-cli, modelo small, voces Paulina/Samantha y volumen"))
    return results


async def mpremote(port, *command, timeout=15):
    return await run("uv", "run", "--with", "mpremote==1.27.0", "mpremote", "connect", port, "resume", *command,
                     timeout=timeout)


async def check_stick(copy=True):
    """Find the StickS3 among the USB serial ports and make sure it runs the repo's voice script."""
    ports = sorted(glob.glob("/dev/cu.usbmodem*"))
    if not ports:
        return [warn("StickS3", "no hay /dev/cu.usbmodem*", "Conecta el Stick con un cable USB-C de datos.")]
    if STICK_LOCK.exists():
        return [ok("StickS3", f"{', '.join(ports)}; el puente de voz tiene el puerto ({STICK_LOCK})")]
    expected = hashlib.sha256(STICK_SCRIPT.read_bytes()).hexdigest()
    command = (f"`uv run --with mpremote mpremote connect <puerto> resume cp "
               f"{STICK_SCRIPT.relative_to(ROOT)} :/flash/physicalos_voice.py`")
    try:
        STICK_LOCK.mkdir()  # the voice bridge uses the same lock for the serial port
    except FileExistsError:
        return [ok("StickS3", f"{', '.join(ports)}; el puente de voz tiene el puerto ({STICK_LOCK})")]
    try:
        for port in ports:
            # Only a MicroPython board answers; other serial devices are left untouched.
            code, output = await mpremote(port, "exec", "import os; print('MPY', os.uname().sysname)", timeout=10)
            if code != 0 or "MPY" not in output:
                continue
            code, output = await mpremote(port, "sha256sum", ":/flash/physicalos_voice.py")
            if code == 0 and expected in output:
                return [ok("StickS3", f"{port} con physicalos_voice.py actualizado; usa `--usb {port}`")]
            if not copy:
                return [fail("StickS3", f"{port}: physicalos_voice.py falta o no coincide con el del repo", command)]
            code, output = await mpremote(port, "cp", str(STICK_SCRIPT), ":/flash/physicalos_voice.py", timeout=30)
            verify, digest = await mpremote(port, "sha256sum", ":/flash/physicalos_voice.py")
            if code == 0 and verify == 0 and expected in digest:
                return [ok("StickS3", f"{port}: physicalos_voice.py copiado y verificado; usa `--usb {port}`")]
            return [fail("StickS3", f"{port}: no se pudo copiar physicalos_voice.py ({output.strip()[-100:]})",
                         command + " con el puente de voz parado.")]
    finally:
        STICK_LOCK.rmdir()
    return [warn("StickS3", f"{', '.join(ports)}: ningún puerto responde como MicroPython",
                 "Reconecta el Stick; si sigue, cierra cualquier programa que use el puerto serie.")]


async def check_hardware():
    results = []
    code, output = await run("ioreg", "-p", "IOUSB", "-l", "-w", "0", timeout=8)
    products = {(int(v), int(p)) for v, p in re.findall(r'"idVendor" = (\d+)[\s\S]{0,400}?"idProduct" = (\d+)', output)}
    if (0x0C72, 0x000C) in products:
        results.append(ok("USB", "XCAN-USB del brazo (0c72:000c) conectado"))
    if (0x359F, 0x2200) in products:
        results.append(ok("USB", "PineaCam (359f:2200) conectada"))
    if not ARM_SDK.joinpath("reBotArm_control_py").is_dir():
        results.append(warn("Brazo simulado", "SDK DM sin instalar: la demo arranca sin brazo",
                            "`uv run python -m adapters.seeed_arm.sdk_setup` (con Internet, una vez)."))
    return results


async def check_processes(port):
    code, output = await run("pgrep", "-fl", "physical-os|adapters.sim|discovery.service run|adapters.voice", timeout=5)
    lines = [line for line in output.splitlines() if "preflight" not in line and "pgrep" not in line]
    others = [line for line in lines if str(ROOT) not in line and ".venv" in line]
    if others:
        return [warn("Procesos", f"{len(others)} procesos de PhysicalOS de otro checkout: {others[0][:110]}",
                     "Páralos para no confundir servidor, tokens o el puerto USB del Stick.")]
    return []


def print_report(results, elapsed):
    width = max(len(result.area) for result in results)
    colors = {"OK": "\033[32m", "AVISO": "\033[33m", "FALLO": "\033[31m"} if sys.stdout.isatty() else {}
    reset = "\033[0m" if colors else ""
    for result in results:
        color = colors.get(result.level, "")
        print(f"{color}{result.level:<5}{reset} {result.area:<{width}}  {result.detail}")
        if result.fix and result.level != "OK":
            print(f"{'':<5} {'':<{width}}  → {result.fix}")
    failures = sum(result.level == "FALLO" for result in results)
    warnings = sum(result.level == "AVISO" for result in results)
    verdict = "LISTO" if not failures else "NO LISTO"
    print(f"\n{verdict}: {failures} fallos, {warnings} avisos en {elapsed:.1f} s")
    return failures


async def preflight(args):
    started = monotonic()
    try:
        settings = Settings.load(port=args.port)
    except (Problem, ValueError, OSError):
        settings = None
    port = args.port or (settings.port if settings else 8000)
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ)
    secrets = dotenv(ROOT / ".env")
    pairs = credentials(settings, args.token_dir)
    results = [ok("Configuración", f"perfil {settings.profile}, datos en {settings.data_dir}") if settings else
               warn("Configuración", "sin .env de PhysicalOS", "`uv run physical-os init`.")]

    server_task = asyncio.create_task(check_server(base, pairs))
    side = await asyncio.gather(
        check_port(port), check_openclaw(env), check_modelbest(env.get("MODELBEST_API_KEY") or secrets.get("MODELBEST_API_KEY")),
        check_fallback({**secrets, **env}), check_audio(), check_hardware(), check_processes(port),
        *([] if args.skip_stick else [check_stick(copy=not args.no_stick_copy)]),
    )
    server_results, session = await server_task
    results.append(side[0])
    results.extend(server_results)
    simulated_only = True
    if session:
        source, mcp_token, _, state = session
        mcp_results, devices = await check_mcp(base, mcp_token)
        results.extend(mcp_results)
        results.extend(check_devices(devices, settings.profile if settings else None))
        results.append(check_mission(state))
        simulated_only = not any(not d["simulated"] for d in devices) and source != ".env"
        if env.get("PHYSICAL_OS_MCP_TOKEN") and env["PHYSICAL_OS_MCP_TOKEN"] != mcp_token:
            results.append(fail("OpenClaw MCP", "PHYSICAL_OS_MCP_TOKEN del entorno no es el de este servidor",
                                f"`export PHYSICAL_OS_MCP_TOKEN=\"$(cat {source}/mcp-token)\"`" if source != ".env"
                                else "Exporta el token MCP de `.env`."))
    results.append(await check_discovery(simulated_only))
    for group in side[1:]:
        results.extend(group)
    return print_report(results, monotonic() - started)


def main(args):
    return asyncio.run(preflight(args))
