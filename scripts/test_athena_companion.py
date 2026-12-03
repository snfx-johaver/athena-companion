"""Focused Companion regressions without installing Home Assistant locally."""

from __future__ import annotations

import asyncio
import ast
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import importlib.util
import json
import logging
from pathlib import Path
import secrets
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

import voluptuous as vol

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = Path("custom_components/athena_companion")
spec = importlib.util.spec_from_file_location("companion_policy", ROOT / COMPONENT / "policy.py")
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)
spec = importlib.util.spec_from_file_location("companion_constants", ROOT / COMPONENT / "const.py")
constants = importlib.util.module_from_spec(spec)
spec.loader.exec_module(constants)


def load_definitions(path, names, namespace):
    """Load real definitions with HA boundary doubles, without HA installation."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    selected = [node for node in tree.body if getattr(node, "name", None) in names]
    if len(selected) != len(names):
        raise AssertionError(f"Missing definitions in {path}")
    module = ast.Module(body=[
        ast.ImportFrom("__future__", [ast.alias("annotations")], 0), *selected,
    ], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(path), "exec"), namespace)
    return namespace


class States:
    def __init__(self, values):
        self.values = values

    def get(self, entity_id):
        return self.values.get(entity_id)

    def async_all(self, domain):
        return [state for name, state in self.values.items() if name.startswith(domain + ".")]


def state(source_id, value, **attributes):
    return SimpleNamespace(entity_id=source_id, state=value, attributes=attributes,
                           last_updated=datetime.now(timezone.utc))


def make_hass(options, values):
    entry = SimpleNamespace(options=options, data={"id_secret": "private-key"}, entry_id="test")
    hass = SimpleNamespace(states=States(values), services=SimpleNamespace(async_call=AsyncMock()),
                           data={}, areas={}, entities={}, devices={})
    hass.config_entries = SimpleNamespace(async_update_entry=lambda target, **kwargs: setattr(target, "options", kwargs["options"]))
    return hass, entry


def snapshot_namespace():
    namespace = {name: getattr(policy, name) for name in ("capability_id", "controls", "energy_value", "revision")}
    namespace.update({name: getattr(constants, name) for name in ("ENERGY_ROLES", "GROUPS", "LIGHT_ATTRIBUTES", "VERSION")})
    namespace.update({
        "Counter": Counter, "datetime": datetime, "timezone": timezone,
        "er": SimpleNamespace(async_get=lambda hass: SimpleNamespace(async_get=hass.entities.get)),
        "dr": SimpleNamespace(async_get=lambda hass: SimpleNamespace(async_get=hass.devices.get)),
        "ar": SimpleNamespace(async_get=lambda hass: SimpleNamespace(async_get_area=hass.areas.get)),
    })
    return load_definitions(COMPONENT / "snapshot.py",
        ["area_for", "members", "scene_targets", "light_targets", "verified_scene_targets",
         "light_area", "selected_lights", "discover_scenes", "build_snapshot"], namespace)


class ProjectionTests(unittest.TestCase):
    def test_explicit_sources_coverage_privacy_and_scene_bounds(self):
        hass, entry = make_hass({
            "lights": {"entities": ["light.room"], "scenes": ["scene.safe", "scene.unsafe"], "allow_controls": True},
            "security": {"opening": ["binary_sensor.windows"]},
            "energy": {"grid": "sensor.grid", "solar": "sensor.solar"},
        }, {
            "light.room": state("light.room", "on", entity_id=["light.a", "light.b"]),
            "light.a": state("light.a", "on", supported_color_modes=frozenset({"rgb"})),
            "light.b": state("light.b", "off"),
            "scene.safe": state("scene.safe", "unknown", entity_id=frozenset({"light.a", "light.b"})),
            "scene.unsafe": state("scene.unsafe", "unknown", entity_id=["light.a", "lock.front"]),
            "sensor.grid": state("sensor.grid", "-1500", unit_of_measurement="W", entity_picture="/secret?token=leak"),
            "sensor.solar": state("sensor.solar", "unknown", unit_of_measurement="W"),
            "binary_sensor.windows": state("binary_sensor.windows", "off", entity_id=["binary_sensor.window", "binary_sensor.lost"]),
            "binary_sensor.window": state("binary_sensor.window", "off"),
        })
        hass.states.values["light.a"].last_updated -= timedelta(days=10)
        snapshot, dispatch = snapshot_namespace()["build_snapshot"](hass, entry)
        public = json.dumps(snapshot)
        for forbidden in ("sensor.grid", "light.a", "lock.front", "entity_picture", "secret?token", "private-key"):
            self.assertNotIn(forbidden, public)
        self.assertEqual(set(snapshot["groups"]), set(constants.GROUPS))
        caps = {private["entity_id"]: next(cap for cap in snapshot["capabilities"] if cap["id"] == cap_id)
                for cap_id, private in dispatch.items()}
        self.assertTrue(caps["light.a"]["available"])
        self.assertFalse(caps["light.a"]["attributes"]["stale"])
        self.assertTrue(caps["scene.safe"]["controls"])
        self.assertEqual(caps["scene.unsafe"]["controls"], [])
        self.assertEqual(len(caps["light.room"]["attributes"]["memberIds"]), 2)
        self.assertFalse(snapshot["coverage"]["security"]["complete"])
        self.assertFalse(caps["sensor.solar"]["available"])
        self.assertEqual(caps["sensor.grid"]["state"], -1500)
        first_revision = snapshot["revision"]
        hass.states.values["light.a"].state = "off"
        self.assertEqual(snapshot_namespace()["build_snapshot"](hass, entry)[0]["revision"], first_revision)
        hass.states.values["light.room"].attributes["entity_id"].append("light.new")
        self.assertNotEqual(snapshot_namespace()["build_snapshot"](hass, entry)[0]["revision"], first_revision)

    def test_energy_freshness_field_unit_and_nonnegative_roles(self):
        now = datetime.now(timezone.utc)
        hass, entry = make_hass({"energy": {
            "grid": "sensor.grid", "solar": "sensor.solar", "home": "sensor.home",
            "grid_field": "power.value", "grid_unit": "kW", "maxAgeMinutes": 15,
        }}, {
            "sensor.grid": state("sensor.grid", "ready", power={"value": -1.2}),
            "sensor.solar": state("sensor.solar", "-5", unit_of_measurement="W"),
            "sensor.home": state("sensor.home", "800", unit_of_measurement="W"),
        })
        hass.states.values["sensor.home"].last_updated = now - timedelta(minutes=16)
        caps = snapshot_namespace()["build_snapshot"](hass, entry)[0]["capabilities"]
        self.assertEqual(caps[1]["state"], -1.2)
        self.assertEqual(caps[1]["unit"], "kW")
        self.assertTrue(caps[1]["available"])
        self.assertFalse(caps[0]["available"])
        self.assertTrue(caps[0]["attributes"]["stale"])
        self.assertFalse(caps[2]["available"])
        for invalid in ("nan", "inf", "unavailable"):
            self.assertIsNone(policy.numeric_state(invalid))
        hass.states.values["sensor.grid"].last_updated = now + timedelta(seconds=61)
        self.assertFalse(snapshot_namespace()["build_snapshot"](hass, entry)[0]["capabilities"][1]["available"])

    def test_scene_discovery_requires_targets_not_area_or_name(self):
        hass, _ = make_hass({}, {
            "light.room": state("light.room", "on", entity_id=["light.a", "light.b"]),
            "light.a": state("light.a", "on"), "light.b": state("light.b", "off"),
            "scene.area": state("scene.area", "unknown"),
            "scene.subset": state("scene.subset", "unknown", entity_id=["light.a"]),
            "scene.room_evening": state("scene.room_evening", "unknown"),
            "scene.unrelated": state("scene.unrelated", "unknown", entity_id=["light.other"]),
        })
        hass.entities = {key: SimpleNamespace(area_id="living", device_id=None, platform="test")
                         for key in ("light.a", "light.b", "scene.area")}
        namespace = snapshot_namespace()
        self.assertEqual(namespace["light_area"](hass, "light.room"), "living")
        self.assertEqual(namespace["discover_scenes"](hass, ["light.room"]), ["scene.subset"])

    def test_automatic_scenes_follow_areas_nested_groups_and_exclusions(self):
        hass, entry = make_hass({
            "lights": {"areas": ["living"], "auto_scenes": True, "allow_controls": True,
                       "scenes": ["scene.manual"], "excluded_scenes": ["scene.hidden"]},
        }, {
            "light.room": state("light.room", "on", entity_id=["light.nested"]),
            "light.nested": state("light.nested", "on", entity_id=["light.a", "light.b"]),
            "light.a": state("light.a", "on"), "light.b": state("light.b", "off"),
            "light.other": state("light.other", "off"),
            "scene.evening": state("scene.evening", "unknown", entity_id=["light.a", "light.b"]),
            "scene.group": state("scene.group", "unknown", entity_id=["light.nested"]),
            "scene.hidden": state("scene.hidden", "unknown", entity_id=["light.a"]),
            "scene.manual": state("scene.manual", "unknown"),
            "scene.room_guess": state("scene.room_guess", "unknown"),
            "scene.outside": state("scene.outside", "unknown", entity_id=["light.a", "light.other"]),
            "scene.lock": state("scene.lock", "unknown", entity_id=["light.a", "lock.front"]),
        })
        hass.entities["light.room"] = SimpleNamespace(area_id="living", device_id=None)
        ns = snapshot_namespace()
        snapshot, dispatch = ns["build_snapshot"](hass, entry)
        caps = {private["entity_id"]: next(cap for cap in snapshot["capabilities"] if cap["id"] == cap_id)
                for cap_id, private in dispatch.items()}
        self.assertEqual({name for name in caps if name.startswith("scene.")},
                         {"scene.evening", "scene.group", "scene.manual"})
        self.assertEqual(set(caps["light.room"]["attributes"]["sceneIds"]),
                         {caps["scene.evening"]["id"], caps["scene.group"]["id"]})
        self.assertEqual(set(caps["scene.group"]["attributes"]["targetIds"]),
                         {caps["light.a"]["id"], caps["light.b"]["id"]})
        self.assertTrue(caps["scene.group"]["controls"])
        self.assertEqual(caps["scene.manual"]["controls"], [])
        before = snapshot["revision"]
        hass.states.values["scene.evening"].attributes["entity_id"].append("light.other")
        changed, dispatch = ns["build_snapshot"](hass, entry)
        self.assertNotEqual(changed["revision"], before)
        self.assertNotIn("scene.evening", {item["entity_id"] for item in dispatch.values()})

    def test_legacy_manual_scenes_stay_explicit_and_controls_stay_opt_in(self):
        hass, entry = make_hass({"lights": {"entities": ["light.a"], "scenes": ["scene.saved"]}}, {
            "light.a": state("light.a", "on"),
            "scene.saved": state("scene.saved", "unknown", entity_id=["light.a"]),
            "scene.new": state("scene.new", "unknown", entity_id=["light.a"]),
        })
        ns = snapshot_namespace()
        snapshot, dispatch = ns["build_snapshot"](hass, entry)
        self.assertEqual({item["entity_id"] for item in dispatch.values()}, {"light.a", "scene.saved"})
        entry.options["lights"]["auto_scenes"] = True
        snapshot, dispatch = ns["build_snapshot"](hass, entry)
        self.assertIn("scene.new", {item["entity_id"] for item in dispatch.values()})
        self.assertTrue(all(not cap["controls"] for cap in snapshot["capabilities"]))

    def test_unknown_malformed_and_unsafe_group_targets_fail_closed(self):
        hass, entry = make_hass({"lights": {
            "entities": ["light.a"], "auto_scenes": True, "allow_controls": True,
            "scenes": ["scene.mixed", "scene.cycle", "scene.malformed"],
        }}, {
            "light.a": state("light.a", "on"),
            "light.mixed": state("light.mixed", "on", entity_id=["light.a", "lock.front"]),
            "light.cycle": state("light.cycle", "on", entity_id=["light.cycle"]),
            "scene.mixed": state("scene.mixed", "unknown", entity_id=["light.mixed"]),
            "scene.cycle": state("scene.cycle", "unknown", entity_id=["light.cycle"]),
            "scene.malformed": state("scene.malformed", "unknown", entity_id=["light.a", None]),
            "scene.missing": state("scene.missing", "unknown", entity_id=["light.missing"]),
            "scene.empty": state("scene.empty", "unknown", entity_id=[]),
        })
        snapshot, dispatch = snapshot_namespace()["build_snapshot"](hass, entry)
        self.assertEqual({item["entity_id"] for item in dispatch.values()},
                         {"light.a", "scene.mixed", "scene.cycle", "scene.malformed"})
        for cap in snapshot["capabilities"]:
            if cap["kind"] == "light.scene":
                self.assertEqual(cap["controls"], [])
                self.assertEqual(cap["attributes"]["targetIds"], [])

    def test_hue_targets_use_cached_resource_ids_not_names(self):
        hass, _ = make_hass({}, {"scene.hue": state("scene.hue", "unknown", group_name="Not authority")})
        registered = SimpleNamespace(platform="hue", config_entry_id="bridge", unique_id="scene-resource")
        registry = SimpleNamespace(async_get=lambda entity: registered,
            async_get_entity_id=lambda domain, platform, unique: {"light-resource": "light.actual"}.get(unique))
        action = SimpleNamespace(target=SimpleNamespace(rtype=SimpleNamespace(value="light"), rid="light-resource"))
        scene = SimpleNamespace(actions=[action])
        bridge = SimpleNamespace(api_version=2, api=SimpleNamespace(scenes=SimpleNamespace(get=lambda unique: scene)))
        hass.config_entries.async_get_entry = lambda entry_id: SimpleNamespace(runtime_data=bridge)
        ns = snapshot_namespace()
        ns["er"] = SimpleNamespace(async_get=lambda hass: registry)
        self.assertEqual(ns["scene_targets"](hass, "scene.hue"), ["light.actual"])
        hass.states.values["light.actual"] = state("light.actual", "off")
        self.assertEqual(ns["discover_scenes"](hass, ["light.actual"]), ["scene.hue"])
        action.target.rid = "unmapped-light"
        self.assertIsNone(ns["scene_targets"](hass, "scene.hue"))
        action.target.rtype.value = "grouped_light"
        self.assertIsNone(ns["scene_targets"](hass, "scene.hue"))


class ControlTests(unittest.TestCase):
    def test_rejects_sensitive_services_extra_targets_and_invalid_values(self):
        allowed = policy.controls("light", {
            "supported_color_modes": ["rgb", "color_temp"],
            "min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500,
        }, True)
        self.assertEqual(policy.validate_action("set_brightness", {"brightness": 128}, allowed),
                         ("light", "turn_on", {"brightness": 128}))
        for action, parameters in [
            ("unlock", {}), ("disarm", {}), ("turn_on", {"entity_id": "lock.front"}),
            ("set_brightness", {"brightness": True}), ("set_brightness", {"brightness": 256}),
            ("set_rgb_color", {"rgb_color": [1, 2]}), ("set_rgb_color", {"rgb_color": [1, 2, 256]}),
            ("set_color_temperature", {"color_temp_kelvin": 1999}),
        ]:
            with self.subTest(action=action, parameters=parameters), self.assertRaises(policy.CapabilityError):
                policy.validate_action(action, parameters, allowed)
        self.assertEqual(policy.controls("lock", {}, True), [])
        self.assertEqual(policy.controls("light", {}, False), [])
        self.assertEqual(policy.controls("light", {"supported_color_modes": ["onoff"]}, True),
                         [{"action": "turn_on", "parameters": {}}, {"action": "turn_off", "parameters": {}}])


class OptionsFlowStub:
    def async_show_form(self, **kwargs):
        return {"type": "form", **kwargs}

    def async_create_entry(self, **kwargs):
        return {"type": "create_entry", **kwargs}


class SelectorStub:
    def __init__(self, config):
        self.config = config

    def __call__(self, value):
        return value


def options_flow(options=None, values=None):
    selectors = SimpleNamespace(NumberSelectorMode=SimpleNamespace(BOX="box"))
    for kind in ("Entity", "Area", "Select", "Number"):
        setattr(selectors, f"{kind}Selector", SelectorStub)
        setattr(selectors, f"{kind}SelectorConfig", lambda **kwargs: kwargs)
    ns = load_definitions(COMPONENT / "config_flow.py", ["_entities", "CompanionOptionsFlow"], {
        "config_entries": SimpleNamespace(OptionsFlow=OptionsFlowStub),
        "selector": selectors, "vol": vol, "secrets": secrets,
        "ENERGY_ROLES": constants.ENERGY_ROLES, "HOME_DOMAINS": constants.HOME_DOMAINS,
        "SECURITY_ROLES": constants.SECURITY_ROLES, "VEHICLE_ROLES": constants.VEHICLE_ROLES,
        "DOMAIN": constants.DOMAIN, "CapabilityError": policy.CapabilityError,
        "validate_energy": policy.validate_energy,
    })
    flow = ns["CompanionOptionsFlow"]()
    flow.hass, flow.config_entry = make_hass(options or {}, values or {})
    return flow


class OptionsTests(unittest.IsolatedAsyncioTestCase):
    async def test_lighting_default_and_saved_manual_choices_survive_simple_save(self):
        flow = options_flow({
            "lights": {"entities": ["light.old"], "scenes": ["scene.saved"], "excluded_scenes": ["scene.hidden"]},
            "home": {"entities": ["sensor.home"]}, "pairing": {"connection_id": "keep"},
        })
        form = await flow.async_step_lights()
        values = form["data_schema"]({"entities": ["light.room"]})
        self.assertTrue(values["auto_scenes"])
        self.assertFalse(values["allow_controls"])
        self.assertNotIn("scenes", {key.schema for key in form["data_schema"].schema})
        result = await flow.async_step_lights(values)
        self.assertEqual(result["data"]["lights"]["scenes"], ["scene.saved"])
        self.assertEqual(result["data"]["lights"]["excluded_scenes"], ["scene.hidden"])
        self.assertEqual(result["data"]["home"], flow.config_entry.options["home"])
        self.assertEqual(result["data"]["pairing"], flow.config_entry.options["pairing"])
        self.assertNotIn("configure_scenes", result["data"]["lights"])
        self.assertNotIn("auto_scenes", flow.config_entry.options["lights"])
        disabled = options_flow({"lights": {"auto_scenes": False}})
        self.assertFalse((await disabled.async_step_lights())["data_schema"]({})["auto_scenes"])

    async def test_scene_customization_saves_together_without_losing_light_selection(self):
        flow = options_flow({"lights": {"scenes": ["scene.saved"]}})
        form = await flow.async_step_lights()
        next_form = await flow.async_step_lights(form["data_schema"]({
            "entities": ["light.room"], "configure_scenes": True,
        }))
        self.assertEqual(next_form["step_id"], "light_scenes")
        self.assertEqual(flow.config_entry.options, {"lights": {"scenes": ["scene.saved"]}})
        result = await flow.async_step_light_scenes(next_form["data_schema"]({
            "scenes": [], "excluded_scenes": ["scene.saved"],
        }))
        self.assertEqual(result["data"]["lights"]["entities"], ["light.room"])
        self.assertEqual(result["data"]["lights"]["scenes"], [])
        self.assertEqual(result["data"]["lights"]["excluded_scenes"], ["scene.saved"])
        self.assertTrue(result["data"]["lights"]["auto_scenes"])

    async def test_simple_energy_save_preserves_advanced_settings_and_clears_sources(self):
        flow = options_flow({"energy": {
            "grid": "sensor.grid", "home": "sensor.old", "grid_field": "power.value", "grid_unit": "kW",
            "solarToEv": "sensor.route", "maxAgeMinutes": 20,
        }}, {
            "sensor.grid": state("sensor.grid", "ready", power={"value": -1}),
            "sensor.route": state("sensor.route", "200", unit_of_measurement="W"),
        })
        form = await flow.async_step_energy()
        fields = {key.schema for key in form["data_schema"].schema}
        self.assertNotIn("grid_field", fields)
        self.assertNotIn("solarToEv", fields)
        values = form["data_schema"]({})
        values.pop("home")
        result = await flow.async_step_energy(values)
        self.assertEqual(result["type"], "create_entry")
        energy = result["data"]["energy"]
        self.assertNotIn("home", energy)
        self.assertEqual(energy["grid_field"], "power.value")
        self.assertEqual(energy["grid_unit"], "kW")
        self.assertEqual(energy["solarToEv"], "sensor.route")
        self.assertEqual(energy["maxAgeMinutes"], 20)
        self.assertNotIn("configure_advanced", energy)

    async def test_energy_advanced_validation_and_draft_preservation(self):
        flow = options_flow({"energy": {"grid": "sensor.grid", "solarToEv": "sensor.old"}}, {
            "sensor.grid": state("sensor.grid", "100", unit_of_measurement="W"),
        })
        form = await flow.async_step_energy()
        advanced = await flow.async_step_energy(form["data_schema"]({"configure_advanced": True}))
        values = advanced["data_schema"]({"deriveHome": True})
        values.pop("solarToEv")
        invalid = await flow.async_step_energy_advanced(values)
        self.assertEqual(invalid["errors"], {"base": "invalid_energy"})
        self.assertEqual(flow.config_entry.options["energy"]["solarToEv"], "sensor.old")
        self.assertIn("grid", (await flow.async_step_energy())["data_schema"]({}))
        values["homeBoundary"] = "excludes_battery_charging"
        result = await flow.async_step_energy_advanced(values)
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["data"]["energy"]["grid"], "sensor.grid")
        self.assertNotIn("solarToEv", result["data"]["energy"])
        self.assertTrue(result["data"]["energy"]["deriveHome"])

    async def test_forms_and_selectors_have_matching_english_labels(self):
        strings = json.loads((ROOT / COMPONENT / "strings.json").read_text(encoding="utf-8"))
        english = json.loads((ROOT / COMPONENT / "translations" / "en.json").read_text(encoding="utf-8"))
        self.assertEqual(strings, english)
        flow = options_flow()
        flow._lights, flow._energy = {}, {}
        for step in ("lights", "light_scenes", "home", "environment", "energy", "energy_advanced",
                     "security", "vehicles", "vehicle"):
            form = await getattr(flow, f"async_step_{step}")()
            fields = {key.schema for key in form["data_schema"].schema}
            self.assertEqual(fields, set(strings["options"]["step"][step]["data"]), step)
            for value in form["data_schema"].schema.values():
                if isinstance(value, SelectorStub) and "translation_key" in value.config:
                    labels = strings["selector"][value.config["translation_key"]]["options"]
                    self.assertEqual(set(value.config["options"]), set(labels))


class Content:
    def __init__(self, value):
        self.value = value

    async def iter_chunked(self, size):
        for offset in range(0, len(self.value), size):
            yield self.value[offset:offset + size]


def request(body=None, token=None):
    return SimpleNamespace(content_type="application/json",
        content=Content(json.dumps(body).encode()), headers={"Authorization": f"Bearer {token}"} if token else {})


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hass, self.entry = make_hass({"lights": {"entities": ["light.a"], "allow_controls": True}},
                                        {"light.a": state("light.a", "on")})
        namespace = {
            "deque": deque, "dataclass": dataclass, "field": field, "hashlib": hashlib, "hmac": hmac,
            "json": json, "secrets": secrets, "monotonic": monotonic,
            "HomeAssistantView": object, "CapabilityError": policy.CapabilityError,
            "validate_action": policy.validate_action, "build_snapshot": snapshot_namespace()["build_snapshot"],
            "BASE_URL": constants.BASE_URL, "DOMAIN": constants.DOMAIN, "VERSION": constants.VERSION,
            "HomeAssistantError": RuntimeError, "_LOGGER": logging.getLogger("companion.test"),
            "web": SimpleNamespace(json_response=lambda payload, **kwargs: {"payload": payload, **kwargs}),
        }
        self.ns = load_definitions(COMPONENT / "__init__.py", [
            "CompanionRuntime", "_limited", "_response", "_error", "_body", "CompanionView",
        ], namespace)
        self.runtime = self.ns["CompanionRuntime"](self.entry)
        self.hass.data[constants.DOMAIN] = {"test": self.runtime}
        self.pair_view = self.ns["CompanionView"](self.hass, "pair")
        self.snapshot_view = self.ns["CompanionView"](self.hass, "snapshot")
        self.action_view = self.ns["CompanionView"](self.hass, "actions")

    async def pair(self):
        code = self.runtime.create_pairing_code()
        result = await self.pair_view.post(request({"code": code, "client_name": "ATHENA"}))
        self.assertEqual(result["status"], 200)
        self.assertNotIn(result["payload"]["token"], json.dumps(self.entry.options))
        return result["payload"]["token"], code

    async def test_pair_single_use_rotation_revocation_and_expiry(self):
        token, code = await self.pair()
        self.assertEqual((await self.pair_view.post(request({"code": code, "client_name": "ATHENA"})))["status"], 401)
        self.assertEqual((await self.snapshot_view.get(request(token=token)))["status"], 200)
        self.assertEqual((await self.snapshot_view.get(request()))["status"], 401)
        new_token, _ = await self.pair()
        self.assertEqual((await self.snapshot_view.get(request(token=token)))["status"], 401)
        self.assertEqual((await self.pair_view.delete(request(token=new_token)))["payload"], {"version": 1, "success": True})
        self.assertEqual((await self.snapshot_view.get(request(token=new_token)))["status"], 401)
        code = self.runtime.create_pairing_code()
        self.runtime.pair_deadline = monotonic() - 1
        self.assertEqual((await self.pair_view.post(request({"code": code, "client_name": "ATHENA"})))["status"], 401)

    async def test_bounded_request_pairing_rate_and_action_dispatch(self):
        for _ in range(5):
            self.assertEqual((await self.pair_view.post(request({"code": "wrong", "client_name": "ATHENA"})))["status"], 401)
        self.assertEqual((await self.pair_view.post(request({"code": "wrong", "client_name": "ATHENA"})))["status"], 429)
        self.runtime.pair_attempts.clear()
        token, _ = await self.pair()
        snapshot = (await self.snapshot_view.get(request(token=token)))["payload"]
        body = {"capabilityId": snapshot["capabilities"][0]["id"], "action": "turn_off",
                "parameters": {}, "expectedRevision": snapshot["revision"]}
        invalid = dict(body, expectedRevision="old")
        self.assertEqual((await self.action_view.post(request(invalid, token)))["status"], 409)
        invalid = dict(body, capabilityId="not_exposed")
        self.assertEqual((await self.action_view.post(request(invalid, token)))["status"], 403)
        invalid = dict(body, parameters={"entity_id": "light.other"})
        self.assertEqual((await self.action_view.post(request(invalid, token)))["status"], 400)
        self.hass.services.async_call.assert_not_called()
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 200)
        self.hass.services.async_call.assert_awaited_once_with("light", "turn_off", {"entity_id": "light.a"}, blocking=True)
        with self.assertRaises(policy.CapabilityError):
            await self.ns["_body"](request({"padding": "x" * 17000}))

    async def test_scene_control_is_rechecked_when_targets_change(self):
        self.entry.options["lights"]["auto_scenes"] = True
        self.hass.states.values["scene.auto"] = state("scene.auto", "unknown", entity_id=["light.a"])
        token, _ = await self.pair()
        snapshot = (await self.snapshot_view.get(request(token=token)))["payload"]
        scene = next(cap for cap in snapshot["capabilities"] if cap["kind"] == "light.scene")
        body = {"capabilityId": scene["id"], "action": "activate_scene",
                "parameters": {}, "expectedRevision": snapshot["revision"]}
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 200)
        self.hass.services.async_call.assert_awaited_once_with(
            "scene", "turn_on", {"entity_id": "scene.auto"}, blocking=True)
        self.hass.services.async_call.reset_mock()
        self.hass.states.values["scene.auto"].attributes["entity_id"].append("lock.front")
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 409)
        refreshed = (await self.snapshot_view.get(request(token=token)))["payload"]
        body["expectedRevision"] = refreshed["revision"]
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 403)
        self.hass.services.async_call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
