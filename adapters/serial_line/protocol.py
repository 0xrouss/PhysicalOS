"""Line-oriented serial protocols described as data, checked before any adapter runs them.

A protocol spec is what the learn-unknown-device skill drafts from a datasheet: one command
line per capability, a regex for its success reply and the typed fields that reply carries.
Everything here is deterministic so a drafted spec can be validated automatically.
"""

import os
import re
import select
import string
import termios
from time import monotonic

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError


NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+\.v[1-9][0-9]*$")
FIELD = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
RETURN_TYPES = {"number": float, "integer": int, "string": str, "boolean": bool}
ARGUMENT_TYPES = {"integer", "number", "string", "boolean"}
BAUDRATES = {9600: termios.B9600, 19200: termios.B19200, 38400: termios.B38400,
             57600: termios.B57600, 115200: termios.B115200, 230400: termios.B230400}
SPEC_KEYS = {"hardware", "baudrate", "error", "self_test", "capabilities"}
CAPABILITY_KEYS = {"name", "description", "effect", "send", "expect", "arguments", "returns"}
BUILTIN = {"vision.capture.v1", "vision.detect.v1", "vision.ocr.v1", "ui.display.v1", "ui.prompt.v1", "ui.clear.v1"}


class ProtocolError(Exception):
    pass


def compiled(pattern, where, problems):
    if not isinstance(pattern, str) or not pattern or len(pattern) > 300:
        problems.append(f"{where} must be a regex string")
        return None
    try:
        return re.compile(pattern)
    except re.error as error:
        problems.append(f"{where} is not a valid regex ({error})")
        return None


def placeholders(template):
    try:
        return [name for _, name, _, _ in string.Formatter().parse(template) if name is not None]
    except ValueError:
        return None


def check(spec):
    """Return every problem with a drafted spec; an empty list means it can be staged."""
    problems = []
    if not isinstance(spec, dict):
        return ["the spec must be a JSON object"]
    if missing := SPEC_KEYS - spec.keys():
        problems.append(f"missing keys: {', '.join(sorted(missing))}")
    if extra := spec.keys() - SPEC_KEYS:
        problems.append(f"unexpected keys: {', '.join(sorted(extra))}")
    if not isinstance(spec.get("hardware"), str) or not 3 <= len(spec.get("hardware", "")) <= 120:
        problems.append("hardware must name the maker and model")
    if spec.get("baudrate") not in BAUDRATES:
        problems.append(f"baudrate must be one of {sorted(BAUDRATES)}")
    compiled(spec.get("error"), "error", problems)
    test = spec.get("self_test")
    if not isinstance(test, dict) or set(test) != {"send", "expect"}:
        problems.append("self_test must have exactly send and expect")
    else:
        if not isinstance(test["send"], str) or not test["send"] or placeholders(test["send"]):
            problems.append("self_test.send must be a fixed read-only command")
        compiled(test["expect"], "self_test.expect", problems)
    capabilities = spec.get("capabilities")
    if not isinstance(capabilities, list) or not 1 <= len(capabilities) <= 16:
        problems.append("capabilities must list 1 to 16 commands")
        return problems
    names = set()
    for index, capability in enumerate(capabilities):
        where = f"capabilities[{index}]"
        if not isinstance(capability, dict):
            problems.append(f"{where} must be an object")
            continue
        if missing := CAPABILITY_KEYS - capability.keys():
            problems.append(f"{where} is missing {', '.join(sorted(missing))}")
            continue
        if extra := capability.keys() - CAPABILITY_KEYS:
            problems.append(f"{where} has unexpected keys {', '.join(sorted(extra))}")
        name = capability["name"]
        if not isinstance(name, str) or not NAME.fullmatch(name) or len(name) > 128 or name in BUILTIN:
            problems.append(f"{where}.name {name!r} must be lowercase dotted snake_case ending in .v1, "
                            "like env.temperature.v1")
        elif name in names:
            problems.append(f"{where}.name {name} is repeated")
        names.add(name)
        where = f"{name if isinstance(name, str) else where}"
        if not isinstance(capability["description"], str) or not 3 <= len(capability["description"]) <= 200:
            problems.append(f"{where}.description must be a short sentence")
        if capability["effect"] not in {"read", "write"}:
            problems.append(f"{where}.effect must be read or write")
        arguments, returns = capability["arguments"], capability["returns"]
        if not isinstance(arguments, dict) or not isinstance(returns, dict):
            problems.append(f"{where}.arguments and returns must be objects")
            continue
        for argument, schema in arguments.items():
            if not FIELD.fullmatch(argument):
                problems.append(f"{where}.arguments.{argument} must be snake_case")
            if not isinstance(schema, dict) or schema.get("type") not in ARGUMENT_TYPES:
                problems.append(f"{where}.arguments.{argument} needs a JSON Schema with a scalar type")
                continue
            try:
                Draft202012Validator.check_schema(schema)
            except SchemaError as error:
                problems.append(f"{where}.arguments.{argument} is not a valid JSON Schema ({error.message})")
        send = capability["send"]
        fields = placeholders(send) if isinstance(send, str) and send else None
        if fields is None or any(not field for field in fields):
            problems.append(f"{where}.send must be a command line with named {{placeholders}}")
        elif set(fields) != set(arguments):
            problems.append(f"{where}.send placeholders {sorted(set(fields))} must match arguments {sorted(arguments)}")
        if capability["effect"] == "read" and arguments:
            problems.append(f"{where} has arguments, so its effect must be write")
        expect = compiled(capability["expect"], f"{where}.expect", problems)
        for field, kind in returns.items():
            if not FIELD.fullmatch(field) or kind not in RETURN_TYPES:
                problems.append(f"{where}.returns.{field} must be one of {', '.join(RETURN_TYPES)}")
        if expect is not None and set(expect.groupindex) != set(returns):
            problems.append(f"{where}.expect named groups {sorted(expect.groupindex)} must match returns {sorted(returns)}")
    return problems


def input_schema(capability):
    return {"type": "object", "description": capability["description"], "properties": capability["arguments"],
            "required": sorted(capability["arguments"]), "additionalProperties": False}


def output_schema(capability):
    returns = capability["returns"] or {"ok": "boolean"}
    return {"type": "object", "properties": {field: {"type": kind} for field, kind in returns.items()},
            "required": sorted(returns), "additionalProperties": False}


def contract(capability):
    """The §10 registration entry for one protocol command."""
    return {"name": capability["name"], "health": "ready",
            "properties": {"description": capability["description"], "effect": capability["effect"]},
            "input_schema": input_schema(capability), "output_schema": output_schema(capability)}


def render(capability, arguments):
    values = {}
    for name, value in arguments.items():
        if isinstance(value, bool):
            value = int(value)
        values[name] = str(value)
        if any(char in values[name] for char in "\r\n\0"):
            raise ProtocolError(f"{name} contains a line break")
    return capability["send"].format_map(values)


def parse(capability, line):
    match = re.search(capability["expect"], line)
    if not match:
        return None
    if not capability["returns"]:
        return {"ok": True}
    result = {}
    for field, kind in capability["returns"].items():
        raw = match[field]
        if kind == "boolean":
            result[field] = raw.strip().lower() in {"1", "true", "on", "yes", "ok"}
        elif kind == "string":
            result[field] = raw
        else:
            try:
                result[field] = RETURN_TYPES[kind](raw)
            except (TypeError, ValueError):
                return None
    return result


def sample_arguments(capability):
    """Typical values used to dry-run a write command without sending it."""
    values = {}
    for name, schema in capability["arguments"].items():
        if "enum" in schema and schema["enum"]:
            values[name] = schema["enum"][0]
        elif schema["type"] in {"integer", "number"}:
            values[name] = schema.get("maximum", schema.get("minimum", 1))
        elif schema["type"] == "boolean":
            values[name] = True
        else:
            values[name] = "x"
    return values


class SerialLine:
    """Minimal raw serial port that sends one command line and reads one reply line."""

    def __init__(self, path, baudrate, timeout=1.0):
        self.path = path
        self.timeout = timeout
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            attributes = termios.tcgetattr(self.fd)
            attributes[0] = 0  # iflag: raw input
            attributes[1] = 0  # oflag: raw output
            attributes[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attributes[3] = 0  # lflag: no echo, non-canonical
            attributes[4] = attributes[5] = BAUDRATES[baudrate]
            attributes[6][termios.VMIN] = 0
            attributes[6][termios.VTIME] = 0
            termios.tcsetattr(self.fd, termios.TCSANOW, attributes)
            termios.tcflush(self.fd, termios.TCIOFLUSH)
        except (termios.error, OSError):
            os.close(self.fd)
            raise
        self.buffer = b""

    def close(self):
        os.close(self.fd)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def exchange(self, command):
        self.buffer = b""
        os.write(self.fd, command.encode() + b"\n")
        deadline = monotonic() + self.timeout
        while (remaining := deadline - monotonic()) > 0:
            ready, _, _ = select.select([self.fd], [], [], remaining)
            if not ready:
                continue
            try:
                chunk = os.read(self.fd, 512)
            except BlockingIOError:
                continue
            if not chunk:
                raise ProtocolError("serial port closed")
            self.buffer += chunk
            while b"\n" in self.buffer:
                line, self.buffer = self.buffer.split(b"\n", 1)
                text = line.decode(errors="replace").strip()
                if text:
                    return text
            if len(self.buffer) > 4096:
                raise ProtocolError("reply line too long")
        raise ProtocolError(f"no reply to {command!r} within {self.timeout:g} s")


def self_test(spec, link):
    """Send the documented identify command and every read-only command once.

    Every mismatch is collected so a drafted spec can be corrected in one pass.
    """
    failures = []
    reply = link.exchange(spec["self_test"]["send"])
    if not re.search(spec["self_test"]["expect"], reply):
        failures.append(f"self_test reply {reply!r} does not match {spec['self_test']['expect']!r}")
    results = {spec["self_test"]["send"]: reply}
    for capability in spec["capabilities"]:
        if capability["effect"] != "read":
            render(capability, sample_arguments(capability))
            continue
        reply = link.exchange(render(capability, {}))
        value = parse(capability, reply)
        if value is None:
            failures.append(f"{capability['name']} reply {reply!r} does not match {capability['expect']!r}")
            continue
        if any(Draft202012Validator(output_schema(capability)).iter_errors(value)):
            failures.append(f"{capability['name']} result {value} does not match its returns")
            continue
        results[capability["name"]] = value
    if failures:
        raise ProtocolError("; ".join(failures))
    return results
