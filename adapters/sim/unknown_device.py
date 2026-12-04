"""The unknown-device moment: plug in hardware PhysicalOS has no code for and let OpenClaw learn it.

Runs next to the simulated server. It starts the discovery daemon (virtual bus only, or the real
USB tree with --real-usb), keeps the SIMULATED Tindra AN-2 ready to plug, and when discovery files
an unknown serial report it runs the learn-unknown-device skill: OpenClaw drafts the protocol from
the report and the manufacturer datasheet, the draft passes the automatic checks and the read-only
live self-test, and the staged manifest and generated adapter are provisioned. Discovery then
loads them without a restart, launches the adapter and the device registers its capabilities.
"""

import asyncio
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
from time import monotonic, strftime, time

import httpx


ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / "discovery" / ".state"
VOICE_LOG = STATE / "voice-turns"
FIXTURES = ROOT / "fixtures"
VOICE_CONFIG = ROOT / "adapters" / "voice" / "openclaw.modelbest.json"
PHRASES = ("¿Qué temperatura hace?", "Enciende la luz en rojo")


def emulator_class():
    sys.path.insert(0, str(FIXTURES / "tindra-an2"))
    from emulator import VirtualPort
    return VirtualPort


class Timeline:
    """Stopwatch for the rehearsal: every milestone relative to the plug-in moment."""

    def __init__(self, path):
        self.path = path
        self.origin = None
        self.marks = []

    def start(self):
        self.origin = monotonic()
        self.marks = []

    def mark(self, name, detail=""):
        if self.origin is None:
            self.start()
        elapsed = monotonic() - self.origin
        self.marks.append({"t": round(elapsed, 2), "milestone": name, "detail": detail})
        print(f"⏱  t+{elapsed:5.1f} s  {name}{f' · {detail}' if detail else ''}", flush=True)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"recorded_at": time(), "marks": self.marks}, indent=2) + "\n")
        except OSError:
            pass
        return elapsed


class UnknownDeviceDemo:
    def __init__(self, settings, runtime, *, real_usb=False, datasheet=None, backend="openclaw", plug_after=None,
                 rehearse=0):
        self.settings = settings
        self.runtime = runtime
        self.real_usb = real_usb
        self.datasheet = datasheet
        self.backend = backend
        self.plug_after = plug_after
        self.rehearse = rehearse
        self.registered = None
        self.voice_profile = "simulation"
        self.port = emulator_class()(STATE / "virtual", log=lambda text: print(text, flush=True))
        self.discovery = None
        self.seen = set()
        self.learning = {}
        self.pending_approval = None
        self.failed = None
        self.timeline = Timeline(STATE / "unknown-device-timeline.json")
        self.client = httpx.AsyncClient(base_url=f"http://{settings.host}:{settings.port}", trust_env=False)
        self.started = time()

    # ---------- lifecycle ----------
    def reset(self):
        """Every rehearsal starts from zero: no learned manifests, pairings or virtual devices."""
        for name in ("learned", "virtual"):
            shutil.rmtree(STATE / name, ignore_errors=True)
        STATE.mkdir(mode=0o700, exist_ok=True)
        (STATE / "learned").mkdir(mode=0o700)
        print("Unknown-device demo: cleared discovery/.state/learned; PhysicalOS knows nothing about the AN-2.",
              flush=True)

    def start_discovery(self):
        argv = [sys.executable, "-m", "discovery", "--server-port", str(self.settings.port),
                "--env", str(self.settings.data_dir / "discovery.env"), "--exit-with-parent"]
        if not self.real_usb:
            argv.append("--virtual-only")
        self.discovery = subprocess.Popen(argv, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, text=True, start_new_session=True,
                                          env={**os.environ, "PYTHONUNBUFFERED": "1"})

    async def follow_discovery(self):
        reader = asyncio.StreamReader()
        loop = asyncio.get_running_loop()
        await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), self.discovery.stdout)
        while line := await reader.readline():
            text = line.decode(errors="replace").rstrip()
            print(f"discovery │ {text}", flush=True)
            if "Ya hay un demonio" in text:
                print("Another discovery daemon owns this checkout (LaunchAgent or an old demo). Stop it with "
                      "`uv run python -m discovery.service uninstall` or `pkill -f 'python -m discovery'`.", flush=True)
            if "registrado (§10" in text:
                self.timeline.mark("registered with declared capabilities", text.split(": ", 1)[-1])
                if self.registered and not self.registered.done():
                    self.registered.set_result(True)
        print("discovery │ exited", flush=True)

    async def run(self):
        self.reset()
        self.start_discovery()
        tasks = [asyncio.create_task(self.follow_discovery()), asyncio.create_task(self.watch_reports())]
        print("Unknown-device demo ready. Type `plug an2` to plug in the "
              "SIMULATED Tindra AN-2, then `say <frase>` to use it.", flush=True)
        try:
            if self.rehearse:
                # A rehearsal ends the demo once its summary is printed.
                await self.rehearsal(self.rehearse)
                return
            if self.plug_after is not None:
                await asyncio.sleep(self.plug_after)
                self.plug()
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            self.stop()

    def stop(self):
        self.port.unplug()
        if self.discovery and self.discovery.poll() is None:
            try:
                os.killpg(self.discovery.pid, signal.SIGTERM)
                self.discovery.wait(timeout=5)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass

    def plug(self):
        if self.port.plugged:
            return
        self.timeline.start()
        self.port.plug()
        self.timeline.mark("plugged in", "SIMULATED Tindra AN-2 on a virtual serial port")

    def unplug(self):
        self.port.unplug()

    def retry(self):
        if self.failed is None:
            print("Nothing to retry: no learning attempt failed.", flush=True)
            return
        path, report = self.failed
        self.failed = None
        self.learning[report["connection"]] = asyncio.create_task(self.learn(path, report))

    def answer(self, allowed):
        if self.pending_approval is None or self.pending_approval.done():
            print("No learning step is waiting for approval.", flush=True)
            return
        self.pending_approval.set_result(allowed)

    # ---------- voice through OpenClaw ----------
    def voice_environment(self):
        from discovery.learn import environment, openclaw_binary

        env = environment()
        binary = Path(openclaw_binary(env))
        state = Path.home() / ".cache" / "physicalos-openclaw-voice-demo"
        state.mkdir(parents=True, exist_ok=True)
        return {**env, "PATH": f"{binary.parent}:{env.get('PATH', '')}", "OPENCLAW_CONFIG_PATH": str(VOICE_CONFIG),
                "OPENCLAW_STATE_DIR": str(state),
                "PHYSICAL_OS_OPENCLAW_PROMPT_PLUGIN": str(ROOT / "adapters" / "voice" / "openclaw-voice-prompt"),
                "PHYSICAL_OS_MCP_URL": f"http://{self.settings.host}:{self.settings.port}/mcp",
                "PHYSICAL_OS_MCP_TOKEN": self.settings.mcp_token, "PYTHONUNBUFFERED": "1"}

    async def say(self, text, language="es"):
        """A voice turn from text: OpenClaw picks the capability and PhysicalOS runs it.

        A turn where the agent ran nothing is safe to repeat, so the phrase is said once more, as the
        presenter would do on stage.
        """
        started = monotonic()
        try:
            env = self.voice_environment()
        except Exception as error:  # noqa: BLE001 - reported to the operator, the demo keeps running
            print(f"voice │ unavailable: {error}", flush=True)
            return None
        action, reply = await self.voice_turn(text, language, env)
        if action is None:
            print(f"voice │ «{text}» → no action ({reply or 'no reply'}), saying it once more", flush=True)
            action, reply = await self.voice_turn(text, language, env)
        elapsed = monotonic() - started
        print(f"voice │ «{text}» → {action or 'no action'} → «{reply or 'no reply'}» ({elapsed:.1f} s)", flush=True)
        self.timeline.mark(f"voice: {text}", f"{action or 'no action'} → {reply or 'no reply'} ({elapsed:.1f} s)")
        return {"text": text, "capability": action, "reply": reply, "seconds": round(elapsed, 1)}

    async def voice_turn(self, text, language, env):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "adapters.voice", "--token-dir", str(self.settings.data_dir),
            "--url", f"http://{self.settings.host}:{self.settings.port}", "--openclaw-local",
            "--profile", self.voice_profile,
            "--language", language, "--no-speech", "--text", text,
            cwd=ROOT, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        reply, action, raw = None, None, []
        while line := await process.stdout.readline():
            raw.append(line.decode(errors="replace"))
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "voice.action":
                action = event.get("details", {}).get("capability")
            if event.get("type") == "voice.response":
                reply = event.get("text")
        await process.wait()
        VOICE_LOG.mkdir(parents=True, exist_ok=True)
        (VOICE_LOG / f"{strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}.log").write_text(f"{text}\n" + "".join(raw))
        return action, reply

    async def rehearsal(self, passes):
        """Plug, learn, register and act by voice `passes` times from a clean slate, then summarize."""
        await asyncio.sleep(2)
        rows = []
        for number in range(1, passes + 1):
            print(f"\n===== Rehearsal pass {number}/{passes} =====", flush=True)
            self.registered = asyncio.get_running_loop().create_future()
            self.plug()
            try:
                await asyncio.wait_for(self.registered, 150)
            except TimeoutError:
                rows.append({"pass": number, "registered_s": None, "error": "not registered in 150 s"})
                self.unplug()
                continue
            registered = self.timeline.marks[-1]["t"]
            turns = [await self.say(text) for text in PHRASES]
            total = monotonic() - self.timeline.origin
            rows.append({"pass": number, "registered_s": registered, "total_s": round(total, 1), "turns": turns})
            self.unplug()
            await asyncio.sleep(3)
            self.forget()
            await asyncio.sleep(3)
        print("\n===== Rehearsal summary =====", flush=True)
        for row in rows:
            turns = " | ".join(f"{t['capability']} {t['seconds']} s «{t['reply']}»" for t in row.get("turns") or [] if t)
            print(f"pass {row['pass']}: registered t+{row['registered_s']} s · total t+{row.get('total_s')} s · {turns}"
                  f"{' · ' + row['error'] if row.get('error') else ''}", flush=True)
        (STATE / "unknown-device-rehearsal.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n")

    def forget(self):
        """Drop what was learned so the next pass starts from an unknown device again."""
        for device_id in [path.name for path in (STATE / "learned").iterdir() if path.is_dir()]:
            self.settings.devices.pop(device_id, None)
        shutil.rmtree(STATE / "learned", ignore_errors=True)
        (STATE / "learned").mkdir(mode=0o700)
        self.learning.clear()
        print("Forgot the learned AN-2: manifests, adapter, pairing and server identity removed.", flush=True)

    # ---------- learning ----------
    async def watch_reports(self):
        directory = STATE / "unknown"
        while True:
            for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
                if path in self.seen or path.stat().st_mtime < self.started:
                    continue
                self.seen.add(path)
                try:
                    report = json.loads(path.read_text())
                except (OSError, ValueError):
                    continue
                connection = report.get("connection", "")
                if report.get("transport") != "serial" or connection in self.learning:
                    continue
                if not report.get("simulated") and not self.real_usb:
                    continue
                self.learning[connection] = asyncio.create_task(self.learn(path, report))
            await asyncio.sleep(0.25)

    async def report(self, report, detail):
        body = {"connection": report["connection"][:200], "stage": "learning", "transport": "serial",
                "interface": report.get("name", "")[:200], "product": report.get("product", "")[:200],
                "vid": report.get("vid", "")[:8], "pid": report.get("pid", "")[:8], "detail": detail[:500]}
        try:
            await self.client.post("/api/discovery/report", json=body)
        except httpx.RequestError:
            pass

    def provision(self, device_id, manifest, report):
        """Server-owned identity for the learned device: its own token and only its declared capabilities."""
        token = secrets.token_urlsafe(32)
        self.settings.devices[device_id] = {
            "token": token, "simulated": bool(report.get("simulated")), "virtual": False,
            "capabilities": [capability["name"] for capability in manifest["capabilities"]],
        }
        return token

    async def approve(self, report, port):
        """Real hardware needs the operator's consent before the first byte is sent to it."""
        if report.get("simulated"):
            return True
        self.pending_approval = asyncio.get_running_loop().create_future()
        await self.report(report, "Waiting for the operator to allow the read-only self-test")
        print(f"\nAllow the read-only self-test on {port} ({report.get('product') or 'USB serial'})? "
              "Type `learn yes` or `learn no`.", flush=True)
        try:
            return await asyncio.wait_for(self.pending_approval, 120)
        except TimeoutError:
            return False

    async def learn(self, path, report):
        from discovery import learn

        loop = asyncio.get_running_loop()
        name = report.get("product") or "USB serial device"
        self.timeline.mark("discovery: unknown device", f"{name} {report.get('vid')}:{report.get('pid')}")
        datasheet = self.datasheet or learn.find_datasheet(report, FIXTURES)
        if datasheet is None:
            await self.report(report, "No datasheet names this USB ID. Pass --datasheet to learn it.")
            print(f"No datasheet for {report.get('vid')}:{report.get('pid')}; restart with --datasheet PATH.", flush=True)
            return
        if not await self.approve(report, report.get("name", "")):
            await self.report(report, "Self-test not allowed; the device stays unknown")
            return

        def progress(message):
            print(f"learn │ {message}", flush=True)
            if message.startswith("Draft") and "accepted" in message:
                self.timeline.mark("protocol accepted", message)
            asyncio.run_coroutine_threadsafe(self.report(report, message), loop)

        await self.report(report, f"Reading the discovery report and {Path(datasheet).name}")
        self.timeline.mark("OpenClaw: learn-unknown-device", f"{Path(path).name} + {Path(datasheet).name}")
        try:
            agent = (learn.OpenClaw("learn-" + secrets.token_hex(4)) if self.backend == "openclaw"
                     else learn.ModelBestDirect())
            outcome = await asyncio.to_thread(learn.learn, path, datasheet, agent, self.provision, True, progress)
        except (learn.LearnError, OSError, ValueError) as error:
            print(f"learn │ failed: {error}", flush=True)
            await self.report(report, f"Learning failed: {error}"[:500])
            self.failed = (path, report)
            print("Type `learn retry` to run the skill again.", flush=True)
            return
        # The voice bridge lists only devices of its profile: a real learned device needs a physical turn.
        self.voice_profile = "simulation" if report.get("simulated") else "physical"
        capabilities = ", ".join(capability["name"] for capability in outcome["spec"]["capabilities"])
        self.timeline.mark("manifest + adapter staged and provisioned", f"{outcome['device_id']}: {capabilities}")
        await self.report(report, f"Manifest and adapter staged for {outcome['device_id']}; discovery is loading them")
