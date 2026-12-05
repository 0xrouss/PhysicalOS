"""Local configuration, SQLite transactions and the event journal."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import json
from io import StringIO
import fcntl
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
from uuid import uuid4

from dotenv import dotenv_values
from pydantic import TypeAdapter

from .models import CAPTURE as CAMERA, CLEAR, DISPLAY, INFERENCE, PROMPT, CapabilityName

def utc_now(milliseconds: int = 0) -> str:
    return (datetime.now(UTC) + timedelta(milliseconds=milliseconds)).isoformat()


def new_id(kind: str) -> str:
    return f"{kind}_{uuid4().hex}"


def packed(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class Problem(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False, status: int = 409, **context):
        super().__init__(message)
        self.detail = {"code": code, "message": message, "retryable": retryable, **context}
        self.status = status

    def response(self) -> dict:
        return {"schema_version": 1, "ok": False, "error": self.detail}


def port_in_use(port: int) -> bool:
    """True when another server already answers on loopback.

    macOS lets a process bind 127.0.0.1:PORT while another one listens on 0.0.0.0:PORT;
    the Mac would then reach one server and the devices on the LAN the other.
    """
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


SCREEN = [DISPLAY, PROMPT, CLEAR]
allowed_capabilities = TypeAdapter(list[CapabilityName])


def _create_file(path: Path, contents: str) -> None:
    """Publish a complete, owner-only file once, including during concurrent init."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            temporary.unlink(missing_ok=True)


def init_config() -> None:
    with os.fdopen(os.open(".env", os.O_RDWR | os.O_CREAT, 0o600), "r+") as env_file:
        fcntl.flock(env_file.fileno(), fcntl.LOCK_EX)
        contents = env_file.read()
        configured = dotenv_values(stream=StringIO(contents))
        values = {**configured, **os.environ}
        directory = Path(values.get("PHYSICAL_OS_DATA_DIR") or "./data").resolve()
        path = Path(values.get("PHYSICAL_OS_DEVICE_CREDENTIALS_FILE") or directory / "devices.json").resolve()
        generated = {
            "PHYSICAL_OS_DATA_DIR": str(directory), "PHYSICAL_OS_DEVICE_CREDENTIALS_FILE": str(path),
            "PHYSICAL_OS_MCP_TOKEN": values.get("PHYSICAL_OS_MCP_TOKEN") or secrets.token_urlsafe(32),
            "PHYSICAL_OS_OPERATOR_TOKEN": values.get("PHYSICAL_OS_OPERATOR_TOKEN") or secrets.token_urlsafe(32),
        }
        missing = {key: value for key, value in generated.items() if not configured.get(key)}
        if missing:
            if contents and not contents.endswith("\n"):
                env_file.write("\n")
            env_file.writelines(f"{key}={json.dumps(value)}\n" for key, value in missing.items())
            env_file.flush()
            os.fsync(env_file.fileno())
    caps = {"pinecone-01": [CAMERA, *INFERENCE], "m5-01": [CAMERA, *SCREEN], "stick-01": SCREEN,
            "sim-camera-01": [CAMERA], "sim-m5-01": [CAMERA, *SCREEN]}
    credentials = {name: {"token": secrets.token_urlsafe(32), "simulated": name.startswith("sim-"),
                          "virtual": False, "capabilities": allowed} for name, allowed in caps.items()}
    _create_file(path, json.dumps(credentials, indent=2) + "\n")


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    profile: str
    host: str
    port: int
    mcp_token: str
    operator_token: str
    devices: dict
    heartbeat_ms: int
    offline_ms: int
    poll_ms: int
    capture_ms: int
    display_ms: int
    interaction_ms: int
    max_image_bytes: int

    @classmethod
    def load(cls, profile=None, host=None, port=None):
        values = {**dotenv_values(".env"), **os.environ}
        def value(key, default=""):
            return values.get(f"PHYSICAL_OS_{key}") or default
        def positive(key, default):
            number = int(value(key, str(default)))
            if number < 1:
                raise ValueError(f"PHYSICAL_OS_{key} must be positive")
            return number
        directory = Path(value("DATA_DIR", "./data")).resolve()
        profile = profile or value("PROFILE", "simulation")
        if profile not in {"simulation", "physical"}:
            raise ValueError("Profile must be physical or simulation")
        mcp, operator = value("MCP_TOKEN"), value("OPERATOR_TOKEN")
        if not (mcp and operator and mcp != operator):
            raise ValueError("Configure distinct MCP and operator credentials with physical-os init")
        devices = json.loads(Path(value("DEVICE_CREDENTIALS_FILE", str(directory / "devices.json"))).read_text())
        tokens = {mcp, operator}
        for name, identity in devices.items():
            if (name == "operator-ui" or type(identity.get("simulated")) is not bool
                    or type(identity.get("virtual")) is not bool):
                raise ValueError("Invalid server-owned device classification")
            if not identity["token"] or identity["token"] in tokens:
                raise ValueError("Invalid or duplicated device credentials")
            allowed_capabilities.validate_python(identity["capabilities"], strict=True)
            tokens.add(identity["token"])
        return cls(directory, profile, host or value("HOST", "127.0.0.1"), port or positive("PORT", 8000),
                   mcp, operator, devices, positive("HEARTBEAT_MS", 2000), positive("OFFLINE_MS", 8000),
                   positive("POLL_MS", 500), positive("CAPTURE_TIMEOUT_MS", 20000), positive("DISPLAY_TIMEOUT_MS", 5000),
                   positive("INTERACTION_TIMEOUT_MS", 120000), positive("MAX_IMAGE_BYTES", 2097152))

    def identity(self, device_id: str) -> dict:
        if device_id == "operator-ui":
            return {"token": self.operator_token, "virtual": True, "simulated": False, "capabilities": SCREEN}
        return self.devices.get(device_id, {})


_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
INSERT INTO meta VALUES ('registry_revision', 0);
CREATE TABLE devices (
    device_id TEXT PRIMARY KEY, boot_id TEXT NOT NULL, connection_epoch INTEGER NOT NULL,
    label TEXT NOT NULL, adapter_kind TEXT NOT NULL, capabilities TEXT NOT NULL,
    metadata TEXT NOT NULL, status TEXT NOT NULL, last_seen_at TEXT NOT NULL,
    simulated INTEGER NOT NULL, virtual INTEGER NOT NULL
);
CREATE TABLE missions (
    mission_id TEXT PRIMARY KEY, template_id TEXT NOT NULL, fixture_id TEXT NOT NULL, object_id TEXT NOT NULL,
    goal_text TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL, result_revision INTEGER NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, last_agent_activity_at TEXT, reason TEXT
);
CREATE UNIQUE INDEX one_active_mission ON missions ((1)) WHERE status NOT IN ('completed','cancelled');
CREATE TABLE operations (
    operation_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL REFERENCES missions, device_id TEXT NOT NULL REFERENCES devices,
    boot_id TEXT NOT NULL, connection_epoch INTEGER NOT NULL, capability TEXT NOT NULL, arguments TEXT NOT NULL,
    idempotency_key TEXT NOT NULL, state TEXT NOT NULL, eligible_for_progress INTEGER NOT NULL,
    created_at TEXT NOT NULL, dispatched_at TEXT, acknowledged_at TEXT, finished_at TEXT, deadline_at TEXT,
    result TEXT, error TEXT, completion_hash TEXT
);
CREATE INDEX device_operations ON operations (device_id, connection_epoch, state);
CREATE TABLE interactions (
    interaction_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL REFERENCES missions, kind TEXT NOT NULL,
    result_revision INTEGER, target_device_id TEXT NOT NULL REFERENCES devices,
    display_operation_id TEXT NOT NULL REFERENCES operations, delivered_boot_id TEXT, delivered_connection_epoch INTEGER,
    prompt TEXT NOT NULL, choices TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL, answered_at TEXT, answer TEXT
);
CREATE TABLE evidences (
    evidence_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE REFERENCES operations, mission_id TEXT NOT NULL REFERENCES missions,
    device_id TEXT NOT NULL REFERENCES devices, boot_id TEXT NOT NULL, connection_epoch INTEGER NOT NULL,
    frame_seq INTEGER NOT NULL, captured_at_device TEXT, received_at TEXT NOT NULL, sha256 TEXT NOT NULL,
    mime_type TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL, storage_path TEXT NOT NULL,
    detected_markers TEXT NOT NULL, target_view TEXT NOT NULL, validation TEXT NOT NULL, simulated INTEGER NOT NULL,
    UNIQUE (device_id, boot_id, connection_epoch, frame_seq)
);
CREATE TABLE mission_views (
    mission_id TEXT NOT NULL REFERENCES missions, view TEXT NOT NULL,
    evidence_id TEXT NOT NULL UNIQUE REFERENCES evidences, sha256 TEXT NOT NULL,
    PRIMARY KEY (mission_id, view), UNIQUE (mission_id, sha256)
);
CREATE TABLE events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT NOT NULL, mission_id TEXT REFERENCES missions,
    device_id TEXT REFERENCES devices, operation_id TEXT REFERENCES operations, created_at TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE idempotency_keys (
    client TEXT NOT NULL, key TEXT NOT NULL, request_hash TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY (client, key)
);
"""

_RULES_SCHEMA = """
CREATE TABLE rules (
    rule_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL REFERENCES missions,
    rule_spec TEXT NOT NULL, state TEXT NOT NULL, expires_at TEXT NOT NULL,
    due_at TEXT NOT NULL, sample_operation_id TEXT REFERENCES operations,
    sample_epoch INTEGER, latched INTEGER, misses INTEGER NOT NULL DEFAULT 0, cooldown_until TEXT, issue TEXT
);
CREATE INDEX active_rules ON rules (due_at) WHERE state='active';
"""

_JSON = {"capabilities", "metadata", "arguments", "result", "error", "choices", "detected_markers", "payload", "validation",
         "rule_spec"}
_BOOL = {"simulated", "virtual", "eligible_for_progress"}


class Storage:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.files = directory / "images"
        self.files.mkdir(exist_ok=True)
        self.db = sqlite3.connect(directory / "physical-os.sqlite3", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self.db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + _RULES_SCHEMA + "\nPRAGMA user_version=2; COMMIT;")
        elif version == 1:
            self.db.executescript("BEGIN IMMEDIATE;\n" + _RULES_SCHEMA + "\nPRAGMA user_version=2; COMMIT;")
        elif version != 2:
            self.db.close()
            raise ValueError(f"Unsupported PhysicalOS schema version {version}")
        self.changed = asyncio.Event()
        self._notify = False

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.db.execute("BEGIN IMMEDIATE")
        self._notify = False
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        if self._notify:
            self.changed.set()
            self.changed = asyncio.Event()

    @staticmethod
    def decoded(row: sqlite3.Row) -> dict:
        item = dict(row)
        for key in item.keys() & _JSON:
            if item[key] is not None:
                item[key] = json.loads(item[key])
        for key in item.keys() & _BOOL:
            item[key] = bool(item[key])
        return item

    def one(self, sql: str, args: tuple = ()) -> dict | None:
        row = self.db.execute(sql, args).fetchone()
        return self.decoded(row) if row is not None else None

    def rows(self, sql: str, args: tuple = ()) -> list[dict]:
        return [self.decoded(row) for row in self.db.execute(sql, args)]

    def insert(self, table: str, **fields) -> None:
        # Identifiers are internal constants at each call site.
        values = [packed(v) if k in _JSON and v is not None else v for k, v in fields.items()]
        self.db.execute(f"INSERT INTO {table} ({','.join(fields)}) VALUES ({','.join('?' for _ in values)})", values)

    def event(self, event_type: str, *, mission_id=None, device_id=None, operation_id=None, **payload):
        self.insert("events", type=event_type, mission_id=mission_id, device_id=device_id, operation_id=operation_id,
                    created_at=utc_now(), payload=payload)
        self._notify = True

    def revision(self) -> int:
        return self.db.execute("SELECT value FROM meta WHERE key='registry_revision'").fetchone()[0]

    def bump_registry(self) -> None:
        self.db.execute("UPDATE meta SET value=value+1 WHERE key='registry_revision'")

    def cursor(self) -> int:
        return self.db.execute("SELECT coalesce(max(event_id),0) FROM events").fetchone()[0]
