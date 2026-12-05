"""Local installation, service and simulator controls."""

import argparse
import json
from importlib.metadata import version
from ipaddress import ip_address
from pathlib import Path
import sqlite3
import sys
import tempfile

import uvicorn

from .app import create_app
from .device_api import SIMULATORS, simulation_state
from .storage import Problem, Settings, init_config, port_in_use


def main():
    parser = argparse.ArgumentParser(prog="physical-os")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("init")
    commands.add_parser("token", help="Print the operator token for the console login.")
    commands.add_parser("doctor")
    fixtures = commands.add_parser("fixtures")
    fixtures.add_subparsers(dest="fixtures_command", required=True).add_parser("generate")
    serve = commands.add_parser("serve")
    serve.add_argument("--profile", choices=["physical", "simulation"])
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)
    demo = commands.add_parser("demo", help="Run the server, simulated hardware and the signed-in console together.")
    demo.add_argument("--port", type=int, default=8000)
    demo.add_argument("--meshcat", action="store_true", help="Also show the simulated arm in MeshCat")
    demo.add_argument("--no-browser", action="store_true", help="Do not open the console in a browser")
    demo.add_argument("--unknown-device", action="store_true",
                      help="Plug-and-learn: OpenClaw learns a device PhysicalOS has no code for")
    demo.add_argument("--real-usb", action="store_true", help="Also learn a real USB serial device (needs --datasheet)")
    demo.add_argument("--datasheet", type=Path, help="Manufacturer protocol document for the real device")
    demo.add_argument("--plug-after", type=float, help="Plug the SIMULATED AN-2 automatically after N seconds")
    demo.add_argument("--learn-backend", choices=("openclaw", "modelbest"), default="openclaw")
    demo.add_argument("--rehearse", type=int, default=0, metavar="N", help="Run N timed passes of the unknown-device moment")
    demo.add_argument("--no-console-voice", action="store_true",
                      help="Do not start the voice bridge behind the console's Talk box")
    preflight = commands.add_parser("preflight", help="Check server, console, MCP, devices, OpenClaw, ModelBest and audio.")
    preflight.add_argument("--port", type=int)
    preflight.add_argument("--token-dir", type=Path, help="directory printed by `physical-os demo`")
    preflight.add_argument("--skip-stick", action="store_true", help="do not open the StickS3 serial port")
    preflight.add_argument("--no-stick-copy", action="store_true",
                           help="only check physicalos_voice.py on the StickS3, do not copy it")
    sim = commands.add_parser("sim")
    sim.add_argument("device", choices=list(SIMULATORS))
    availability = sim.add_mutually_exclusive_group()
    availability.add_argument("--online", action="store_true")
    availability.add_argument("--offline", action="store_true")
    sim.add_argument("--view", choices=["front", "side", "back"])
    args = parser.parse_args()
    if args.command is None:
        # `physical-os` alone serves MCP, the device API and the console with the configured profile.
        args = parser.parse_args(["serve"])
    try:
        if args.command == "init":
            init_config()
            Settings.load()
            print("Local credentials are ready in .env and the configured device credentials file.")
            return
        if args.command == "preflight":
            from .preflight import main as check
            sys.exit(1 if check(args) else 0)
        if args.command == "demo":
            root = Path(__file__).resolve().parents[2]
            if not (root / "adapters" / "sim" / "__main__.py").is_file():
                parser.error("demo runs from a PhysicalOS source checkout")
            sys.path.insert(0, str(root))
            from adapters.sim.__main__ import main as simulate
            extra = []
            if args.unknown_device:
                extra += ["--unknown-device", "--learn-backend", args.learn_backend]
                extra += ["--real-usb"] if args.real_usb else []
                extra += ["--datasheet", str(args.datasheet.resolve())] if args.datasheet else []
                extra += ["--plug-after", str(args.plug_after)] if args.plug_after is not None else []
                extra += ["--rehearse", str(args.rehearse)] if args.rehearse else []
            extra += ["--no-console-voice"] if args.no_console_voice else []
            simulate(["--port", str(args.port), *(["--meshcat"] if args.meshcat else []),
                      *([] if args.no_browser else ["--open"]), *extra])
            return
        if args.command == "serve":
            settings = Settings.load(args.profile, args.host, args.port)
            if settings.profile == "simulation" and not ip_address(settings.host).is_loopback:
                parser.error("Use a loopback address for simulation")
            if port_in_use(settings.port):
                parser.error(f"Port {settings.port} is already in use; stop the other PhysicalOS server "
                             "(`uv run physical-os preflight` shows it) or choose --port")
            local = "127.0.0.1" if not ip_address(settings.host).is_loopback else settings.host
            print(f"PhysicalOS {settings.profile} · console http://{local}:{settings.port}/ · MCP /mcp\n"
                  "Sign in to the console with the operator token: uv run physical-os token", flush=True)
            uvicorn.run(create_app(settings), host=settings.host, port=settings.port, workers=1, proxy_headers=False)
            return
        settings = Settings.load()
        if args.command == "token":
            print(settings.operator_token)
            return
        if args.command == "fixtures":
            from .markers import generate_markers, render_view_image
            from .missions import fixture_for
            fixture = fixture_for("three_faces_v1")
            output = settings.data_dir / "fixtures"
            output.mkdir(parents=True, exist_ok=True)
            for view in fixture.views:
                (output / f"{view}.jpg").write_bytes(render_view_image(fixture, view))
            generate_markers(fixture, output / "print")
            print(f"SIMULATED JPEGs and printable markers are in {output}")
            return
        if args.command == "sim":
            state = simulation_state(settings.data_dir, args.device)
            if args.online or args.offline:
                state["online"] = args.online
            if args.view:
                state["view"] = args.view
            with tempfile.NamedTemporaryFile(mode="w", dir=settings.data_dir, delete=False) as stream:
                json.dump(state, stream)
            Path(stream.name).replace(settings.data_dir / f"{args.device}.json")
            print(json.dumps(state))
            return
        db_path = settings.data_dir / "physical-os.sqlite3"
        report = dict(python=sys.version.split()[0], mcp=version("mcp"), profile=settings.profile,
                      data_dir=str(settings.data_dir), configured_devices=list(settings.devices))
        if db_path.is_file():
            with sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True) as db:
                report["database"] = db.execute("PRAGMA quick_check").fetchone()[0]
                report["devices"] = db.execute("SELECT device_id,status FROM devices ORDER BY device_id").fetchall()
        else:
            report["database"] = "awaiting first serve"
        print(json.dumps(report, indent=2))
    except (ModuleNotFoundError, Problem, ValueError, OSError, sqlite3.Error) as error:
        parser.exit(1, f"physical-os: {error}\n")


if __name__ == "__main__":
    main()
