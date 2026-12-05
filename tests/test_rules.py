import asyncio
from uuid import uuid4

import pytest

from physical_os.missions import Missions
from physical_os.models import CAPTURE, DETECT, DeviceResult, Invoke, Register, Session, execute_input
from physical_os.operations import Operations
from physical_os.registry import Registry
from physical_os.rules import Predicate, Rules, WhenRequest, rule_schema
from physical_os.storage import Problem, Settings, Storage, init_config, utc_now


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    init_config()
    settings = Settings.load(profile="physical")
    store = Storage(tmp_path / "test-data")
    registry = Registry(store, settings)
    operations = Operations(store, registry, settings)
    rules = Rules(Missions(store, registry, operations, settings))
    register(registry, "pinecone-01", [dict(name=name, health="ready") for name in (DETECT, CAPTURE)])
    yield rules
    store.db.close()


def register(registry, device_id, capabilities, *, simulated=False):
    return registry.register(Register(schema_version=1, device_id=device_id, boot_id=str(uuid4()),
                                      label=device_id, adapter_kind="fixture", capabilities=capabilities),
                             {"capabilities": [cap["name"] for cap in capabilities], "simulated": simulated,
                              "virtual": False})


def watch(engine, kind, **kwargs):
    return engine.execute(WhenRequest(action="create", language="es", when={
        "device_id": "pinecone-01", "capability": DETECT, "arguments": {"source": "frame"},
        "predicate": {"type": kind, "label": "bottle"},
    }, then=[{"say": "Han cogido la botella."}], **kwargs))["rule"]


def sample(engine, rule, labels):
    with engine.store.transaction():
        engine.store.db.execute("UPDATE rules SET due_at=? WHERE rule_id=?", (utc_now(), rule["rule_id"]))
    engine.tick()
    camera = engine.registry.device("pinecone-01")
    session = Session(boot_id=camera["boot_id"], connection_epoch=camera["connection_epoch"])
    command = engine.operations.poll(camera["device_id"], session)["command"]
    assert command["capability"] == DETECT
    if labels is None:
        body = DeviceResult(**session.model_dump(), error=dict(code="CAMERA", message="No frame", retryable=True))
    else:
        body = DeviceResult(**session.model_dump(), result={
            "boxes": [dict(label=label, score=0.9, x=5, y=5, w=3, h=5) for label in labels],
            "model": "test", "width": 640, "height": 480, "inference_ms": 0.1, "truncated": False,
        })
    engine.operations.result(camera["device_id"], command["operation_id"], body)
    engine.tick()


@pytest.mark.parametrize(("kind", "readings"), [
    ("object_appears", [["bottle"], [], [], ["bottle"]]),
    ("object_disappears", [[], [], ["bottle"], [], None, [], ["bottle"], [], []]),
])
def test_object_edges_baseline_and_debounce(engine, monkeypatch, kind, readings):
    spoken = []

    async def say(text, language):
        spoken.append((text, language))

    monkeypatch.setattr("physical_os.rules.say", say)

    async def exercise():
        rule = watch(engine, kind)
        for reading in readings[:-1]:
            sample(engine, rule, reading)
            assert engine.active()[0]["rule_id"] == rule["rule_id"]
            assert not engine.alerts()
        sample(engine, rule, readings[-1])
        assert engine.active() == []
        alerts = engine.alerts()
        assert len(alerts) == 1
        assert alerts[0]["payload"]["when"]["predicate"]["type"] == kind
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert spoken == [("Han cogido la botella.", "es")]
        assert engine.store.one("SELECT state FROM operations WHERE capability=?", (CAPTURE,))["state"] == "accepted"
        await engine.shutdown()

    asyncio.run(exercise())


def test_expiration_and_cancel_drop_accepted_observations_and_replay(engine):
    expiring = watch(engine, "object_disappears", expires_in_s=1)
    engine.tick()
    with engine.store.transaction():
        engine.store.db.execute("UPDATE rules SET expires_at=? WHERE rule_id=?", (utc_now(-1), expiring["rule_id"]))
    engine.tick()
    assert engine.active() == []
    assert engine.store.one("SELECT state FROM operations WHERE capability=?", (DETECT,))["state"] == "cancelled"
    assert engine.store.one("SELECT type FROM events WHERE type='rule.expired'")

    rule = watch(engine, "object_appears")
    engine.tick()
    request = WhenRequest(action="cancel", rule_id=rule["rule_id"], idempotency_key="cancel-tested")
    result = engine.execute(request)
    assert result["cancelled"] == 1
    assert engine.execute(request) == result
    assert engine.active() == []
    assert len(engine.store.rows("SELECT * FROM operations WHERE state='cancelled'")) == 2


def test_repeating_rule_requires_new_edge_after_cooldown(engine, monkeypatch):
    async def no_actions(*args):
        pass

    monkeypatch.setattr(engine, "run_actions", no_actions)

    async def exercise():
        rule = watch(engine, "object_appears", once=False)
        sample(engine, rule, [])
        sample(engine, rule, ["bottle"])
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        sample(engine, rule, [])
        sample(engine, rule, ["bottle"])
        assert len(engine.alerts()) == 1
        with engine.store.transaction():
            engine.store.db.execute("UPDATE rules SET cooldown_until=?", (utc_now(-1),))
        sample(engine, rule, ["bottle"])
        assert len(engine.alerts()) == 1
        sample(engine, rule, [])
        sample(engine, rule, ["bottle"])
        assert len(engine.alerts()) == 2
        await engine.shutdown()

    asyncio.run(exercise())


def test_stop_and_new_mission_cancel_rules(engine):
    stop_cap = {"name": "arm.stop.v1", "health": "ready", "input_schema": {"type": "object"},
                "output_schema": {"type": "object"}}
    arm = register(engine.registry, "arm", [stop_cap])
    rule = watch(engine, "object_disappears")
    engine.tick()
    stop = Invoke(action="capability.invoke", mission_id=rule["mission_id"], device_id="arm", capability=stop_cap["name"],
                  arguments={}, connection_epoch=arm["connection_epoch"], idempotency_key="stop")
    assert engine.missions.execute(stop)["state"] == "accepted"
    assert engine.active() == []
    assert engine.operations.get(engine.store.one("SELECT sample_operation_id FROM rules")["sample_operation_id"])["state"] == "cancelled"

    replacement = watch(engine, "object_disappears")
    assert engine.missions.execute(stop)["state"] == "accepted"  # A retried STOP cannot cancel a newer rule.
    assert engine.active() == [replacement]
    created = engine.missions.execute(execute_input.validate_python({
        "action": "mission.create", "idempotency_key": "new", "template_id": "document_three_views",
        "fixture_id": "three_faces_v1", "goal_text": "New mission", "mode": "physical",
    }), client="operator")
    assert created["mission_id"] != replacement["mission_id"]
    assert engine.active() == []


def test_newly_registered_read_only_sensor_and_validation(engine):
    temperature = "sensor.temperature.v1"
    sensor = register(engine.registry, "new-sensor", [{
        "name": temperature, "health": "ready", "properties": {"effect": "read"},
        "input_schema": {"type": "object", "additionalProperties": False},
        "output_schema": {"type": "object", "properties": {"celsius": {"type": "number"}}, "required": ["celsius"]},
    }])
    rule = engine.execute(WhenRequest(action="create", then=[{"say": "Hot."}], when={
        "device_id": "new-sensor", "capability": temperature,
        "predicate": {"type": "value_above", "field": "celsius", "threshold": 30},
    }))["rule"]
    engine.tick()
    session = Session(boot_id=sensor["boot_id"], connection_epoch=sensor["connection_epoch"])
    command = engine.operations.poll("new-sensor", session)["command"]
    assert command["capability"] == temperature and command["mission_id"] == rule["mission_id"]
    assert Predicate(type="value_below", field="result.temp", threshold=30).matches({"result": {"temp": 29}})
    assert Predicate(type="count_at_least", field="items", label="hand", threshold=2).matches(
        {"items": ["Hand", {"label": "hand"}, "bottle"]},
    )
    assert Predicate(type="count_at_least", threshold=2).matches(["a", "b"])
    assert Predicate(type="value_above", field="$", threshold=30).matches(35)
    with pytest.raises(Problem, match="read-only"):
        engine.execute(WhenRequest(action="create", then=[{"say": "Hot."}], when={
            "device_id": "pinecone-01", "capability": CAPTURE,
            "predicate": {"type": "value_above", "field": "celsius", "threshold": 30},
        }))
    assert rule_schema()["properties"]["when"]["properties"]["predicate"]["properties"]["type"]["type"] == "string"
