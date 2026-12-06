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
from io import BytesIO
import json
import logging
import math
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import voluptuous as vol
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = Path("custom_components/athena_companion")
spec = importlib.util.spec_from_file_location("companion_policy", ROOT / COMPONENT / "policy.py")
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)
spec = importlib.util.spec_from_file_location("companion_constants", ROOT / COMPONENT / "const.py")
constants = importlib.util.module_from_spec(spec)
spec.loader.exec_module(constants)
spec = importlib.util.spec_from_file_location("companion_vehicle_image", ROOT / COMPONENT / "vehicle_image.py")
vehicle_image = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vehicle_image)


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
    hass = SimpleNamespace(states=States(values), services=SimpleNamespace(async_call=AsyncMock(), has_service=lambda *args: True),
                           data={}, areas={}, entities={}, devices={})
    hass.config_entries = SimpleNamespace(async_update_entry=lambda target, **kwargs: setattr(target, "options", kwargs["options"]))
    hass.config = SimpleNamespace(path=lambda name: str(ROOT / name))
    hass.async_add_executor_job = AsyncMock(side_effect=lambda function, *args: function(*args))
    return hass, entry


def native_namespace():
    tree = ast.parse((ROOT / COMPONENT / "native_vehicle.py").read_text(encoding="utf-8"))
    nodes = [node for node in tree.body if isinstance(node, (ast.Assign, ast.FunctionDef))]
    namespace = {"vol": vol,
                 "er": SimpleNamespace(async_get=lambda hass: SimpleNamespace(async_get=hass.entities.get)),
                 "dr": SimpleNamespace(async_get=lambda hass: SimpleNamespace(async_get=hass.devices.get))}
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])), "native_vehicle.py", "exec"), namespace)
    return namespace


def snapshot_namespace():
    namespace = {name: getattr(policy, name) for name in (
        "action_service", "capability_id", "controls", "energy_value", "revision", "vehicle_pictures")}
    namespace.update({name: getattr(constants, name) for name in (
        "CARD_SLOTS", "CONTROL_ROLES", "ENERGY_ROLES", "GROUPS", "LIGHT_ATTRIBUTES", "SECURITY_ROLES", "VERSION")})
    namespace.update({
        "Counter": Counter, "datetime": datetime, "timezone": timezone,
        "er": SimpleNamespace(async_get=lambda hass: SimpleNamespace(async_get=hass.entities.get)),
        "dr": SimpleNamespace(async_get=lambda hass: SimpleNamespace(async_get=hass.devices.get)),
        "ar": SimpleNamespace(async_get=lambda hass: SimpleNamespace(async_get_area=hass.areas.get)),
    })
    namespace.update({name: native_namespace()[name] for name in ("NATIVE_ACTIONS", "native_payload", "resolve_native_device")})
    return load_definitions(COMPONENT / "snapshot.py",
        ["control_sources", "area_for", "members", "scene_targets", "light_targets", "verified_scene_targets",
         "light_area", "selected_lights", "discover_scenes", "build_snapshot"], namespace)


class ProjectionTests(unittest.TestCase):
    def test_profile_climate_entity_is_explicit_and_never_inherits_controls(self):
        options = {"vehicles": [{"id": "car", "label": "Car", "card_profile": True,
            "sources": {"climate": ["climate.car"]}, "card_slots": {"climate_entity": "climate.car"}}],
            "controls": {"turn_on": ["climate.car"]}}
        hass, entry = make_hass(options, {"climate.car": state("climate.car", "off", supported_features=256)})
        snapshot, dispatch = snapshot_namespace()["build_snapshot"](hass, entry)
        profile = next(cap for cap in snapshot["capabilities"] if cap["attributes"].get("cardSlot") == "climate_entity")
        generic = next(cap for cap in snapshot["capabilities"] if cap["kind"] == "vehicle.climate"
                       and not cap["attributes"].get("cardSlot"))
        self.assertEqual(profile["kind"], "vehicle.climate")
        self.assertEqual(profile["state"], "off")
        self.assertEqual(profile["controls"], [])
        self.assertEqual(dispatch[profile["id"]]["controls"], [])
        self.assertEqual(generic["controls"], [{"action": "turn_on", "parameters": {}}])
        entry.options["vehicles"][0]["sources"] = {}
        self.assertEqual(snapshot_namespace()["control_sources"](entry.options), set())
        self.assertEqual(snapshot_namespace()["build_snapshot"](hass, entry)[0]["capabilities"][0]["controls"], [])

    def test_native_action_allowlist_has_only_fixed_reference_commands(self):
        ns = native_namespace()
        names = set(ns["NATIVE_ACTIONS"])
        self.assertEqual(names, {
            "start_charger", "stop_charger", "start_timed_charger", "stop_climatisation",
            "start_window_heating", "stop_window_heating", "stop_preheater", "refresh_vehicle_data",
            "refresh_cloud_data", "start_climate_control", "start_climate_control_glass",
            "start_climate_control_glass_seats", "start_auxiliary_heating_20", "start_auxiliary_heating_40",
        })
        self.assertEqual(ns["NATIVE_ACTIONS"]["start_auxiliary_heating_20"][1], {"duration": 20})
        self.assertEqual(ns["NATIVE_ACTIONS"]["start_auxiliary_heating_40"][1], {"duration": 40})

    def test_profile_slots_are_explicit_and_controls_remain_opt_in(self):
        options = {"vehicles": [{"id": "car", "label": "Car", "card_profile": True,
            "card_slots": {"charge_target": "number.target", "charge_mode_select": "select.mode",
                           "seat_front_left": "switch.seat", "location": "device_tracker.car"},
            "history_enabled": True, "sources": {}}],
            "controls": {"set_value": ["number.target"], "select_option": ["select.mode"]}}
        hass, entry = make_hass(options, {
            "number.target": state("number.target", "80", min=20, max=100, step=5),
            "select.mode": state("select.mode", "manual", options=["manual", "timer"]),
            "switch.seat": state("switch.seat", "off"),
            "device_tracker.car": state("device_tracker.car", "home", latitude=50, longitude=10),
        })
        snapshot, _ = snapshot_namespace()["build_snapshot"](hass, entry)
        caps = {cap["attributes"]["cardSlot"]: cap for cap in snapshot["capabilities"]}
        self.assertEqual(caps["charge_target"]["controls"][0]["parameters"]["value"]["step"], 5)
        self.assertEqual(caps["charge_mode_select"]["controls"][0]["parameters"]["option"]["options"], ["manual", "timer"])
        self.assertEqual(caps["seat_front_left"]["controls"], [])
        self.assertTrue(caps["location"]["attributes"]["historyEnabled"])
        self.assertNotIn("number.target", json.dumps(snapshot))
        entry.options["vehicles"][0]["card_profile"] = False
        self.assertEqual(snapshot_namespace()["build_snapshot"](hass, entry)[0]["capabilities"], [])

    def test_number_and_select_controls_enforce_live_bounds_and_options(self):
        number = policy.controls("number", {"min": 20, "max": 100, "step": 5}, True, ["set_value"])
        for value in (19, 21, 101, True, float("nan"), 10 ** 400):
            with self.subTest(value=value), self.assertRaises(policy.CapabilityError):
                policy.validate_action("set_value", {"value": value}, number, "number")
        self.assertEqual(policy.validate_action("set_value", {"value": 80}, number, "number")[2], {"value": 80})
        selection = policy.controls("select", {"options": ["manual"]}, True, ["select_option"])
        with self.assertRaises(policy.CapabilityError):
            policy.validate_action("select_option", {"option": "timer"}, selection, "select")
        self.assertEqual(policy.supported_controls("number", {"min": 0, "max": 100, "step": 0}), [])

    def test_security_coverage_is_complete_for_mapped_sources_not_optional_roles(self):
        hass, entry = make_hass({"security": {"opening": ["binary_sensor.windows"]}}, {
            "binary_sensor.windows": state("binary_sensor.windows", "off", entity_id=["binary_sensor.nested"]),
            "binary_sensor.nested": state("binary_sensor.nested", "off", entity_id=["binary_sensor.window"]),
            "binary_sensor.window": state("binary_sensor.window", "off"),
        })
        ns = snapshot_namespace()
        snapshot, dispatch = ns["build_snapshot"](hass, entry)
        coverage = snapshot["coverage"]["security"]
        self.assertTrue(coverage["complete"])
        self.assertEqual(coverage["scope"], "mapped_sources")
        self.assertTrue(coverage["roles"]["opening"]["complete"])
        self.assertFalse(coverage["roles"]["alarm"]["configured"])
        parent = next(cap for cap in snapshot["capabilities"]
                      if dispatch[cap["id"]]["entity_id"] == "binary_sensor.windows")
        self.assertEqual(parent["attributes"]["coverage"]["total"], 1)
        self.assertTrue(parent["attributes"]["coverage"]["complete"])
        for change in ("restored", "missing", "cycle", "unsupported", "malformed"):
            with self.subTest(change=change):
                original = dict(hass.states.values)
                original_attrs = dict(hass.states.get("binary_sensor.window").attributes)
                if change == "restored":
                    hass.states.get("binary_sensor.window").attributes["restored"] = True
                elif change == "missing":
                    del hass.states.values["binary_sensor.window"]
                elif change == "cycle":
                    hass.states.get("binary_sensor.window").attributes["entity_id"] = ["binary_sensor.windows"]
                elif change == "unsupported":
                    hass.states.get("binary_sensor.window").attributes["entity_id"] = ["switch.other"]
                    hass.states.values["switch.other"] = state("switch.other", "off")
                else:
                    hass.states.get("binary_sensor.window").attributes["entity_id"] = "binary_sensor.other"
                current, _ = ns["build_snapshot"](hass, entry)
                self.assertFalse(current["coverage"]["security"]["complete"])
                hass.states.values = original
                hass.states.get("binary_sensor.window").attributes = original_attrs

    def test_device_controls_are_exact_opt_in_and_do_not_inherit_to_members(self):
        options = {
            "security": {"lock": ["lock.group"], "camera_privacy": ["switch.privacy", "binary_sensor.privacy"]},
            "vehicles": [{"id": "car", "label": "Car", "sources": {
                "lock_state": ["lock.car"], "charging": ["switch.charger"],
                "climate": ["climate.car"], "command": ["button.horn"], "indicator": ["switch.unmapped"],
            }}],
            "controls": {"unlock": ["lock.group", "lock.child", "lock.car", "lock.unmapped"],
                         "turn_on": ["switch.privacy", "binary_sensor.privacy", "switch.charger", "climate.car", "switch.unmapped"],
                         "press": ["button.horn"]},
        }
        hass, entry = make_hass(options, {
            "lock.group": state("lock.group", "locked", entity_id=["lock.child"]),
            "lock.child": state("lock.child", "locked"), "lock.car": state("lock.car", "locked"),
            "switch.privacy": state("switch.privacy", "off"), "binary_sensor.privacy": state("binary_sensor.privacy", "off"),
            "switch.charger": state("switch.charger", "off"), "climate.car": state("climate.car", "off", supported_features=256),
            "button.horn": state("button.horn", "unknown"), "switch.unmapped": state("switch.unmapped", "off"),
            "lock.unmapped": state("lock.unmapped", "locked"),
        })
        ns = snapshot_namespace()
        snapshot, dispatch = ns["build_snapshot"](hass, entry)
        caps = {target["entity_id"]: next(cap for cap in snapshot["capabilities"] if cap["id"] == cap_id)
                for cap_id, target in dispatch.items()}
        for entity_id in ("lock.group", "lock.car", "switch.privacy", "switch.charger", "climate.car", "button.horn"):
            self.assertEqual(len(caps[entity_id]["controls"]), 1)
            self.assertEqual(caps[entity_id]["controls"][0]["parameters"], {})
        for entity_id in ("lock.child", "binary_sensor.privacy", "switch.unmapped"):
            self.assertEqual(caps[entity_id]["controls"], [])
        self.assertNotIn("lock.unmapped", caps)
        self.assertEqual(caps["button.horn"]["kind"], "vehicle.command")
        self.assertTrue(caps["button.horn"]["available"])
        hass.services.has_service = lambda domain, service: domain != "switch"
        filtered = ns["build_snapshot"](hass, entry)[0]["capabilities"]
        self.assertTrue(all(not cap["controls"] for cap in filtered if cap["kind"] in {
            "security.camera_privacy", "vehicle.charging"}))
        entry.options.pop("controls")
        self.assertTrue(all(not cap["controls"] for cap in ns["build_snapshot"](hass, entry)[0]["capabilities"]))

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
    def test_alarm_codes_and_native_features_bound_actions(self):
        all_modes = ["arm_home", "arm_away", "arm_night", "arm_vacation", "arm_custom_bypass", "disarm"]
        exposed = policy.controls("alarm_control_panel", {"supported_features": 55, "code_format": None}, True, all_modes)
        self.assertEqual({item["action"] for item in exposed}, set(all_modes))
        self.assertEqual(policy.validate_action("arm_home", {}, exposed, "alarm_control_panel"),
                         ("alarm_control_panel", "alarm_arm_home", {}))
        for attrs in ({}, {"supported_features": 55}, {"supported_features": 55, "code_format": "number"},
                      {"supported_features": 55, "code_format": "text", "code_arm_required": True}):
            self.assertEqual(policy.controls("alarm_control_panel", attrs, True, all_modes), [])
        no_arm_code = policy.controls("alarm_control_panel", {
            "supported_features": 2, "code_format": "number", "code_arm_required": False,
        }, True, all_modes)
        self.assertEqual(no_arm_code, [{"action": "arm_away", "parameters": {}}])
        with self.assertRaises(policy.CapabilityError):
            policy.validate_action("disarm", {"code": "1234"}, exposed, "alarm_control_panel")
        self.assertEqual(policy.controls("climate", {"supported_features": 128}, True, ["turn_on", "turn_off"]),
                         [{"action": "turn_off", "parameters": {}}])
        self.assertEqual(policy.controls("climate", {}, True, ["turn_on", "turn_off"]), [])
        class Features(int):
            pass
        self.assertEqual(policy.controls("climate", {"supported_features": Features(256)}, True, ["turn_on"]),
                         [{"action": "turn_on", "parameters": {}}])

    def test_parameterless_controls_never_accept_targets_codes_or_services(self):
        for domain, action in (("lock", "unlock"), ("switch", "turn_on"), ("input_boolean", "turn_off"),
                               ("button", "press")):
            allowed = policy.controls(domain, {}, True, [action])
            self.assertEqual(policy.validate_action(action, {}, allowed, domain), (domain, action, {}))
            for parameters in ({"entity_id": "lock.other"}, {"code": "1234"}, {"service": "restart"}):
                with self.subTest(domain=domain, parameters=parameters), self.assertRaises(policy.CapabilityError):
                    policy.validate_action(action, parameters, allowed, domain)
        with self.assertRaises(policy.CapabilityError):
            policy.validate_action("unlock", {}, [{"action": "unlock", "parameters": {}}], "switch")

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
    for kind in ("Entity", "Area", "Select", "Number", "Text"):
        setattr(selectors, f"{kind}Selector", SelectorStub)
        setattr(selectors, f"{kind}SelectorConfig", lambda **kwargs: kwargs)
    ns = load_definitions(COMPONENT / "config_flow.py", ["_entities", "CompanionOptionsFlow"], {
        "config_entries": SimpleNamespace(OptionsFlow=OptionsFlowStub),
        "selector": selectors, "vol": vol, "secrets": secrets,
        "CARD_SLOTS": constants.CARD_SLOTS, "ENERGY_ROLES": constants.ENERGY_ROLES, "HOME_DOMAINS": constants.HOME_DOMAINS,
        "SECURITY_ROLES": constants.SECURITY_ROLES, "VEHICLE_ROLES": constants.VEHICLE_ROLES,
        "DOMAIN": constants.DOMAIN, "CapabilityError": policy.CapabilityError,
        "validate_energy": policy.validate_energy,
        "CONTROL_ACTIONS": policy.CONTROL_ACTIONS, "action_service": policy.action_service,
        "supported_controls": policy.supported_controls, "vehicle_pictures": policy.vehicle_pictures,
        "control_sources": snapshot_namespace()["control_sources"],
        "NATIVE_ACTIONS": native_namespace()["NATIVE_ACTIONS"],
        "resolve_native_device": native_namespace()["resolve_native_device"],
        "Path": Path, "VehicleImageError": vehicle_image.VehicleImageError,
        "picture_parts": vehicle_image.picture_parts, "read_vehicle_image": vehicle_image.read_vehicle_image,
    })
    flow = ns["CompanionOptionsFlow"]()
    flow.hass, flow.config_entry = make_hass(options or {}, values or {})
    return flow


class OptionsTests(unittest.IsolatedAsyncioTestCase):
    async def test_card_source_selection_requires_existing_supported_domains(self):
        flow = options_flow(values={"number.target": state("number.target", "80")})
        flow._card_vehicles = []
        flow._card_vehicle = {"id": "car", "label": "Car", "sources": {}}
        result = await flow.async_step_vehicle_card({"card_profile": True, "charge_target": "number.target"})
        self.assertEqual(result["data"]["vehicles"][0]["card_slots"], {"charge_target": "number.target"})
        result = await flow.async_step_vehicle_card({"card_profile": True, "charge_target": "sensor.other"})
        self.assertEqual(result["errors"]["base"], "invalid_card_sources")
        flow.hass.states.values["climate.car"] = state("climate.car", "off")
        result = await flow.async_step_vehicle_card({"card_profile": True, "climate_entity": "climate.car"})
        self.assertEqual(result["data"]["vehicles"][0]["card_slots"], {"climate_entity": "climate.car"})
        result = await flow.async_step_vehicle_card({"card_profile": True, "climate_entity": "number.target"})
        self.assertEqual(result["errors"]["base"], "invalid_card_sources")

    async def test_native_permissions_can_be_revoked_while_anchor_is_unavailable(self):
        flow = options_flow()
        flow._card_vehicles = []
        flow._card_vehicle = {"id": "car", "label": "Car", "sources": {}, "card_profile": True,
            "native_anchor": "lock.car", "native_actions": ["start_charger"], "native_cloud_refresh": True}
        saved = await flow.async_step_vehicle_card({"card_profile": True, "native_anchor": "lock.car",
                                                    "native_actions": [], "native_cloud_refresh": False})
        self.assertEqual(saved["data"]["vehicles"][0]["native_actions"], [])
        denied = await flow.async_step_vehicle_card({"card_profile": True, "native_anchor": "lock.car",
                         "native_actions": ["start_charger", "stop_charger"], "native_cloud_refresh": False})
        self.assertEqual(denied["errors"]["base"], "invalid_native_vehicle")

    async def test_control_form_selects_only_mapped_supported_sources_and_revokes(self):
        flow = options_flow({
            "security": {"lock": ["lock.front"], "alarm": ["alarm_control_panel.code"]},
            "controls": {"unlock": ["lock.front", "lock.hidden"]},
        }, {
            "lock.front": state("lock.front", "locked"),
            "lock.hidden": state("lock.hidden", "locked"),
            "alarm_control_panel.code": state("alarm_control_panel.code", "armed_away", code_format="number", supported_features=2),
        })
        form = await flow.async_step_controls()
        self.assertEqual({field.schema for field in form["data_schema"].schema}, {"lock", "unlock"})
        for field, selection in form["data_schema"].schema.items():
            self.assertEqual(selection.config["include_entities"], ["lock.front"])
            if field.schema == "unlock":
                self.assertEqual(field.default(), ["lock.front"])
        self.assertEqual((await flow.async_step_controls({"unlock": ["lock.hidden"]}))["errors"],
                         {"base": "invalid_controls"})
        self.assertEqual((await flow.async_step_controls({"disarm": ["alarm_control_panel.code"]}))["errors"],
                         {"base": "invalid_controls"})
        saved = await flow.async_step_controls({"unlock": ["lock.front"]})
        self.assertEqual(saved["data"]["controls"], {"unlock": ["lock.front"]})
        cleared = await flow.async_step_controls({})
        self.assertEqual(cleared["data"]["controls"], {})

    async def test_vehicle_additional_pictures_validate_all_paths_and_limit(self):
        with TemporaryDirectory() as temp:
            www = Path(temp)
            for name in ("first.png", "second.png"):
                Image.new("RGB", (2, 2)).save(www / name)
            flow = options_flow({"vehicles": [{
                "id": "car", "label": "Car", "picture": "/local/first.png", "sources": {"command": ["button.horn"]},
            }]})
            flow._vehicle_id = "car"
            flow.hass.config.path = lambda name: str(www)
            saved = await flow.async_step_vehicle({"label": "Car", "pictures": ["/local/second.png"]})
            vehicle = saved["data"]["vehicles"][0]
            self.assertEqual(vehicle["picture"], "/local/first.png")
            self.assertEqual(vehicle["pictures"], ["/local/second.png"])
            self.assertEqual(vehicle["sources"], {"command": ["button.horn"]})
            for pictures in (["/local/missing.png"], ["/local/second.png"] * 8):
                result = await flow.async_step_vehicle({"label": "Car", "pictures": pictures})
                self.assertEqual(result["errors"], {"picture": "invalid_vehicle_image"})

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
        flow = options_flow({
            "security": {"lock": ["lock.front"], "alarm": ["alarm_control_panel.home"],
                         "camera_privacy": ["switch.privacy"]},
            "vehicles": [{"id": "car", "label": "Car", "sources": {"command": ["button.horn"]},
                          "card_profile": True, "card_slots": {"charge_target": "number.target",
                                                                 "charge_mode_select": "select.mode"}}],
        }, {
            "lock.front": state("lock.front", "locked"),
            "alarm_control_panel.home": state("alarm_control_panel.home", "disarmed", code_format=None, supported_features=55),
            "switch.privacy": state("switch.privacy", "off"), "button.horn": state("button.horn", "unknown"),
            "number.target": state("number.target", "80", min=20, max=100, step=5),
            "select.mode": state("select.mode", "manual", options=["manual"]),
        })
        flow._lights, flow._energy = {}, {}
        flow._card_vehicles, flow._card_vehicle = [], {"id": "car"}
        for step in ("lights", "light_scenes", "home", "environment", "energy", "energy_advanced",
                     "security", "controls", "vehicles", "vehicle", "vehicle_card"):
            form = await getattr(flow, f"async_step_{step}")()
            fields = {key.schema for key in form["data_schema"].schema}
            self.assertEqual(fields, set(strings["options"]["step"][step]["data"]), step)
            for value in form["data_schema"].schema.values():
                if isinstance(value, SelectorStub) and "translation_key" in value.config:
                    labels = strings["selector"][value.config["translation_key"]]["options"]
                    self.assertEqual(set(value.config["options"]), set(labels))

    async def test_vehicle_picture_edit_preserves_sources_and_rejects_bad_file(self):
        with TemporaryDirectory() as temp:
            www = Path(temp)
            image = www / "car.png"
            Image.new("RGB", (2, 2)).save(image)
            flow = options_flow({"vehicles": [{
                "id": "car", "label": "Car", "sources": {"battery": ["sensor.battery"], "range": ["sensor.range"]},
            }]})
            flow._vehicle_id = "car"
            flow.hass.config.path = lambda name: str(www)
            result = await flow.async_step_vehicle({"label": "Car", "picture": "/local/car.png"})
            vehicle = result["data"]["vehicles"][0]
            self.assertEqual(vehicle["sources"], flow.config_entry.options["vehicles"][0]["sources"])
            self.assertEqual(vehicle["picture"], "/local/car.png")
            invalid = await flow.async_step_vehicle({"label": "Car", "picture": "/local/missing.png"})
            self.assertEqual(invalid["errors"], {"picture": "invalid_vehicle_image"})
            self.assertEqual(invalid["data_schema"]({})["range"], ["sensor.range"])
            self.assertEqual(flow.config_entry.options["vehicles"][0]["sources"]["battery"], ["sensor.battery"])
            flow.config_entry.options = result["data"]
            removed = await flow.async_step_vehicle({"label": "Car", "picture": ""})
            self.assertEqual(removed["data"]["vehicles"][0]["picture"], "")
            self.assertEqual(removed["data"]["vehicles"][0]["sources"], vehicle["sources"])


class VehicleImageTests(unittest.TestCase):
    def test_profile_static_picture_keeps_second_slot_without_dynamic_picture(self):
        options = {"vehicles": [{"id": "car", "label": "Car", "card_profile": True,
                                 "picture": "/local/car.png", "sources": {}}]}
        hass, entry = make_hass(options, {})
        snapshot, _ = snapshot_namespace()["build_snapshot"](hass, entry)
        self.assertEqual(snapshot["capabilities"][0]["attributes"]["pictureIndex"], 1)
        entry.options["vehicles"][0]["card_profile"] = False
        legacy, _ = snapshot_namespace()["build_snapshot"](hass, entry)
        self.assertEqual(legacy["capabilities"][0]["attributes"]["pictureIndex"], 0)

    def test_dynamic_image_is_private_stable_and_tracks_state(self):
        options = {"vehicles": [{"id": "car", "label": "Car", "image_entity": "image.car",
                                 "picture": "/local/car.png", "sources": {}}]}
        hass, entry = make_hass(options, {"image.car": state("image.car", "2026-01-01T10:00:00+00:00")})
        first, _ = snapshot_namespace()["build_snapshot"](hass, entry)
        images = first["capabilities"]
        self.assertEqual([item["attributes"]["pictureIndex"] for item in images], [0, 1])
        self.assertNotIn("image.car", json.dumps(first))
        hass.states.values["image.car"].state = "2026-01-01T10:01:00+00:00"
        second, _ = snapshot_namespace()["build_snapshot"](hass, entry)
        self.assertEqual(first["revision"], second["revision"])
        self.assertEqual(images[0]["id"], second["capabilities"][0]["id"])
        self.assertNotEqual(images[0]["observedAt"], second["capabilities"][0]["observedAt"])
        hass.states.values["image.car"].state = "unknown"
        self.assertFalse(snapshot_namespace()["build_snapshot"](hass, entry)[0]["capabilities"][0]["available"])

    def test_multiple_images_have_opaque_stable_ids_and_order(self):
        hass, entry = make_hass({"vehicles": [{
            "id": "car", "label": "Car", "picture": "/local/first.png",
            "pictures": ["/local/second.png", "/local/third.png", "/local/second.png"], "sources": {},
        }]}, {})
        ns = snapshot_namespace()
        snapshot, dispatch = ns["build_snapshot"](hass, entry)
        images = snapshot["capabilities"]
        self.assertEqual(len(images), 3)
        self.assertEqual([cap["attributes"]["pictureIndex"] for cap in images], [0, 1, 2])
        self.assertEqual(images[0]["id"], policy.capability_id("private-key", "vehicle:car:image"))
        ids = {target["picture"]: key for key, target in dispatch.items()}
        self.assertNotIn("/local/", json.dumps(snapshot))
        self.assertEqual(len({cap["attributes"]["vehicleId"] for cap in images}), 1)
        entry.options["vehicles"][0]["pictures"] = ["/local/third.png", "/local/second.png"]
        reordered, reordered_dispatch = ns["build_snapshot"](hass, entry)
        self.assertNotEqual(reordered["revision"], snapshot["revision"])
        self.assertEqual({target["picture"]: key for key, target in reordered_dispatch.items()}, ids)
        entry.options["vehicles"][0]["pictures"] = []
        remaining, _ = ns["build_snapshot"](hass, entry)
        self.assertEqual(len(remaining["capabilities"]), 1)

    def test_allowed_media_are_verified_by_content(self):
        with TemporaryDirectory() as temp:
            www = Path(temp)
            for format, media in (("PNG", "image/png"), ("JPEG", "image/jpeg"),
                                  ("WEBP", "image/webp"), ("GIF", "image/gif")):
                path = www / "car.png"
                Image.new("RGB", (3, 2)).save(path, format=format)
                data, actual_media = vehicle_image.read_vehicle_image(www, "/local/car.png")
                self.assertEqual(actual_media, media)
                self.assertEqual(data, path.read_bytes())

    def test_invalid_paths_content_size_missing_and_links_are_rejected(self):
        with TemporaryDirectory() as temp:
            www = Path(temp) / "www"
            www.mkdir()
            image = www / "car.png"
            Image.new("RGB", (2, 2)).save(image)
            for path in ("https://example.com/car.png", "/local/../car.png", "/local//car.png",
                         "/local/%2e%2e/car.png", "/local/car.png?token=secret", "/local/car.png#fragment",
                         "/local/..\\car.png", "/local/car.svg", "/local/a:/car.png", "/local/./car.png"):
                with self.subTest(path=path), self.assertRaises(vehicle_image.VehicleImageError):
                    vehicle_image.read_vehicle_image(www, path)
            with self.assertRaises(vehicle_image.VehicleImageError) as error:
                vehicle_image.read_vehicle_image(www, "/local/missing.png")
            self.assertEqual(error.exception.status, 404)
            image.write_bytes(b"<svg>not a raster</svg>")
            with self.assertRaises(vehicle_image.VehicleImageError) as error:
                vehicle_image.read_vehicle_image(www, "/local/car.png")
            self.assertEqual(error.exception.status, 415)
            image.write_bytes(b"x" * (vehicle_image.MAX_IMAGE_BYTES + 1))
            with self.assertRaises(vehicle_image.VehicleImageError) as error:
                vehicle_image.read_vehicle_image(www, "/local/car.png")
            self.assertEqual(error.exception.status, 413)
            outside = Path(temp) / "outside.png"
            Image.new("RGB", (2, 2)).save(outside)
            linked = www / "linked.png"
            try:
                linked.symlink_to(outside)
            except OSError:
                with patch.object(vehicle_image.Path, "lstat", return_value=SimpleNamespace(
                        st_mode=0o120777, st_file_attributes=0)):
                    with self.assertRaises(vehicle_image.VehicleImageError):
                        vehicle_image.read_vehicle_image(www, "/local/car.png")
            else:
                with self.assertRaises(vehicle_image.VehicleImageError) as error:
                    vehicle_image.read_vehicle_image(www, "/local/linked.png")
                self.assertEqual(error.exception.status, 400)

    def test_exact_size_limit_is_allowed_and_truncated_raster_is_not(self):
        with TemporaryDirectory() as temp:
            www = Path(temp)
            path = www / "car.png"
            Image.new("RGB", (2, 2)).save(path)
            original = path.read_bytes()
            path.write_bytes(original + b"\0" * (vehicle_image.MAX_IMAGE_BYTES - len(original)))
            data, media = vehicle_image.read_vehicle_image(www, "/local/car.png")
            self.assertEqual(len(data), vehicle_image.MAX_IMAGE_BYTES)
            self.assertEqual(media, "image/png")
            path.write_bytes(original[:40])
            with self.assertRaises(vehicle_image.VehicleImageError) as error:
                vehicle_image.read_vehicle_image(www, "/local/car.png")
            self.assertEqual(error.exception.status, 415)

    def test_image_projection_is_opaque_and_revision_tracks_reconfiguration(self):
        hass, entry = make_hass({"vehicles": [{
            "id": "car", "label": "Car", "picture": "/local/private-car.png",
            "sources": {"range": ["sensor.range"]},
        }]}, {"sensor.range": state("sensor.range", "200", unit_of_measurement="km")})
        snapshot, dispatch = snapshot_namespace()["build_snapshot"](hass, entry)
        image = next(cap for cap in snapshot["capabilities"] if cap["kind"] == "vehicle.image")
        reading = next(cap for cap in snapshot["capabilities"] if cap["kind"] == "vehicle.range")
        self.assertEqual(image["attributes"]["vehicleId"], reading["attributes"]["vehicleId"])
        self.assertIn(image["id"], snapshot["groups"]["vehicles"])
        self.assertEqual(image["controls"], [])
        self.assertNotIn("/local/", json.dumps(snapshot))
        self.assertEqual(dispatch[image["id"]]["picture"], "/local/private-car.png")
        entry.options["vehicles"][0]["picture"] = "/local/replacement.png"
        changed, _ = snapshot_namespace()["build_snapshot"](hass, entry)
        self.assertNotEqual(snapshot["revision"], changed["revision"])
        entry.options["vehicles"][0]["picture"] = ""
        without, _ = snapshot_namespace()["build_snapshot"](hass, entry)
        self.assertTrue(all(cap["kind"] != "vehicle.image" for cap in without["capabilities"]))


class Content:
    def __init__(self, value):
        self.value = value

    async def iter_chunked(self, size):
        for offset in range(0, len(self.value), size):
            yield self.value[offset:offset + size]


def request(body=None, token=None, query=None):
    return SimpleNamespace(content_type="application/json",
        content=Content(json.dumps(body).encode()), headers={"Authorization": f"Bearer {token}"} if token else {}, query=query or {})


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
            "Path": Path, "VehicleImageError": vehicle_image.VehicleImageError,
            "read_vehicle_image": vehicle_image.read_vehicle_image,
            "validate_image": vehicle_image.validate_image,
            "async_get_image": AsyncMock(),
            "datetime": datetime, "timedelta": timedelta, "timezone": timezone, "math": math,
            "recorder_instance": lambda hass: hass.recorder,
            "is_entity_recorded": lambda hass, entity_id: True,
            "SQLAlchemyError": RuntimeError,
            "history": SimpleNamespace(get_significant_states=lambda *args: {}),
            "web": SimpleNamespace(json_response=lambda payload, **kwargs: {"payload": payload, **kwargs},
                                   Response=lambda **kwargs: {"status": 200, **kwargs}),
        }
        self.ns = load_definitions(COMPONENT / "__init__.py", [
            "CompanionRuntime", "_limited", "_response", "_error", "_body", "CompanionView", "VehicleImageView", "VehicleHistoryView",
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

    async def test_security_and_vehicle_dispatch_use_only_exact_native_services(self):
        self.entry.options.update({
            "security": {"lock": ["lock.front"], "alarm": ["alarm_control_panel.home"],
                         "camera_privacy": ["input_boolean.privacy"]},
            "vehicles": [{"id": "car", "label": "Car", "sources": {
                "command": ["button.horn"], "climate": ["climate.car"], "charging": ["switch.charger"],
                "lock_state": ["lock.car"],
            }}],
            "controls": {
                "lock": ["lock.front"], "unlock": ["lock.car"], "arm_away": ["alarm_control_panel.home"],
                "disarm": ["alarm_control_panel.home"], "turn_on": ["input_boolean.privacy", "switch.charger"],
                "turn_off": ["climate.car"], "press": ["button.horn"],
            },
        })
        for entity_id, value, attrs in (
            ("lock.front", "locked", {}), ("lock.car", "locked", {}),
            ("alarm_control_panel.home", "disarmed", {"supported_features": 2, "code_format": None}),
            ("input_boolean.privacy", "off", {}), ("switch.charger", "off", {}),
            ("climate.car", "off", {"supported_features": 128}), ("button.horn", "unknown", {}),
        ):
            self.hass.states.values[entity_id] = state(entity_id, value, **attrs)
        token, _ = await self.pair()
        snapshot, dispatch = self.ns["build_snapshot"](self.hass, self.entry)
        for cap in snapshot["capabilities"]:
            target = dispatch[cap["id"]]["entity_id"]
            if target == "light.a":
                continue
            for control in cap["controls"]:
                body = {"capabilityId": cap["id"], "action": control["action"],
                        "parameters": {}, "expectedRevision": snapshot["revision"]}
                result = await self.action_view.post(request(body, token))
                self.assertEqual(result["status"], 200)
                domain, service = policy.action_service(control["action"], target.split(".")[0])
                self.hass.services.async_call.assert_awaited_with(
                    domain, service, {"entity_id": target}, blocking=True)
        public = json.dumps(snapshot)
        self.assertNotIn("alarm_control_panel.home", public)
        self.assertNotIn("code_format", public)

    async def test_device_controls_revalidate_code_features_availability_and_exposure(self):
        self.entry.options.update({
            "security": {"alarm": ["alarm_control_panel.home"]},
            "controls": {"arm_away": ["alarm_control_panel.home"], "disarm": ["alarm_control_panel.home"]},
        })
        alarm = state("alarm_control_panel.home", "disarmed", code_format=None, supported_features=2)
        self.hass.states.values[alarm.entity_id] = alarm
        token, _ = await self.pair()
        snapshot = (await self.snapshot_view.get(request(token=token)))["payload"]
        cap = next(cap for cap in snapshot["capabilities"] if cap["kind"] == "security.alarm")
        body = {"capabilityId": cap["id"], "action": "disarm", "parameters": {},
                "expectedRevision": snapshot["revision"]}
        alarm.attributes["code_format"] = "number"
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 400)
        alarm.attributes["code_format"] = None
        body["action"] = "arm_away"
        alarm.attributes["supported_features"] = 0
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 400)
        alarm.attributes["supported_features"] = 2
        alarm.state = "unavailable"
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 503)
        alarm.state = "disarmed"
        self.hass.services.has_service = lambda domain, service: domain != "alarm_control_panel"
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 400)
        self.hass.services.has_service = lambda *args: True
        self.entry.options["controls"] = {}
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 409)
        body["expectedRevision"] = self.ns["build_snapshot"](self.hass, self.entry)[0]["revision"]
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 400)
        self.hass.services.async_call.assert_not_called()

    async def test_action_rechecks_pairing_after_body_io(self):
        token, _ = await self.pair()
        snapshot = self.ns["build_snapshot"](self.hass, self.entry)[0]
        body = {"capabilityId": snapshot["capabilities"][0]["id"], "action": "turn_off",
                "parameters": {}, "expectedRevision": snapshot["revision"]}
        async def revoke_during_read(_request):
            self.entry.options.pop("pairing")
            return body
        with patch.dict(self.ns, {"_body": revoke_during_read}):
            self.assertEqual((await self.action_view.post(request(body, token)))["status"], 401)
        self.hass.services.async_call.assert_not_called()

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

    async def test_each_selected_picture_has_separate_revision_checked_transport(self):
        with TemporaryDirectory() as temp:
            www = Path(temp)
            for name, color in (("first.png", "red"), ("second.png", "blue")):
                Image.new("RGB", (2, 2), color).save(www / name)
            self.hass.config.path = lambda name: str(www)
            self.entry.options["vehicles"] = [{
                "id": "car", "label": "Car", "picture": "/local/first.png",
                "pictures": ["/local/second.png"], "sources": {},
            }]
            token, _ = await self.pair()
            snapshot = (await self.snapshot_view.get(request(token=token)))["payload"]
            images = [cap for cap in snapshot["capabilities"] if cap["kind"] == "vehicle.image"]
            view = self.ns["VehicleImageView"](self.hass)
            for cap, name in zip(images, ("first.png", "second.png"), strict=True):
                result = await view.get(request(token=token, query={"revision": snapshot["revision"]}), cap["id"])
                self.assertEqual(result["body"], (www / name).read_bytes())
                self.assertEqual(result["content_type"], "image/png")
                body = {"capabilityId": cap["id"], "action": "turn_on", "parameters": {},
                        "expectedRevision": snapshot["revision"]}
                self.assertEqual((await self.action_view.post(request(body, token)))["status"], 400)
            self.entry.options["vehicles"][0]["pictures"] = []
            self.assertEqual((await view.get(request(token=token, query={"revision": snapshot["revision"]}),
                                             images[1]["id"]))["status"], 409)
            current = (await self.snapshot_view.get(request(token=token)))["payload"]
            self.assertEqual((await view.get(request(token=token, query={"revision": current["revision"]}),
                                             images[1]["id"]))["status"], 403)
            self.hass.services.async_call.assert_not_called()

    async def test_dynamic_image_fetch_rechecks_state_and_validates_bytes(self):
        self.entry.options["vehicles"] = [{"id": "car", "label": "Car", "image_entity": "image.car", "sources": {}}]
        self.hass.states.values["image.car"] = state("image.car", "2026-01-01T10:00:00+00:00")
        token, _ = await self.pair()
        snapshot, _ = self.ns["build_snapshot"](self.hass, self.entry)
        cap = next(cap for cap in snapshot["capabilities"] if cap["kind"] == "vehicle.image")
        req = request(token=token, query={"revision": snapshot["revision"]})
        stream = BytesIO()
        Image.new("RGB", (2, 2)).save(stream, format="PNG")
        self.ns["async_get_image"].return_value = SimpleNamespace(content=stream.getvalue())
        view = self.ns["VehicleImageView"](self.hass)
        response = await view.get(req, cap["id"])
        self.assertEqual(response["body"], stream.getvalue())
        self.ns["async_get_image"].return_value = SimpleNamespace(content=b"<svg/>")
        self.assertEqual((await view.get(req, cap["id"]))["status"], 415)
        async def changed(*args):
            self.hass.states.values["image.car"].state = "2026-01-01T10:01:00+00:00"
            return SimpleNamespace(content=stream.getvalue())
        self.ns["async_get_image"].side_effect = changed
        self.assertEqual((await view.get(req, cap["id"]))["status"], 409)

    async def test_door_transition_updates_dynamic_image_without_changing_identity(self):
        self.entry.options["vehicles"] = [{"id": "car", "label": "Car", "card_profile": True,
            "image_entity": "image.car", "sources": {}}]
        self.hass.states.values["image.car"] = state("image.car", "2026-01-01T10:00:00+00:00")
        self.hass.states.values["binary_sensor.door"] = state("binary_sensor.door", "off")
        pictures = {}
        for door, color in (("off", "blue"), ("on", "red")):
            stream = BytesIO()
            Image.new("RGB", (2, 2), color).save(stream, format="PNG")
            pictures[door] = stream.getvalue()
        async def native_image(*args):
            return SimpleNamespace(content=pictures[self.hass.states.values["binary_sensor.door"].state])
        self.ns["async_get_image"].side_effect = native_image
        token, _ = await self.pair()
        view = self.ns["VehicleImageView"](self.hass)
        first = (await self.snapshot_view.get(request(token=token)))["payload"]
        first_cap = next(cap for cap in first["capabilities"] if cap["kind"] == "vehicle.image")
        response = await view.get(request(token=token, query={"revision": first["revision"]}), first_cap["id"])
        self.assertEqual(response["body"], pictures["off"])
        self.hass.states.values["binary_sensor.door"].state = "on"
        self.hass.states.values["image.car"].state = "2026-01-01T10:01:00+00:00"
        second = (await self.snapshot_view.get(request(token=token)))["payload"]
        second_cap = next(cap for cap in second["capabilities"] if cap["kind"] == "vehicle.image")
        self.assertEqual(first["revision"], second["revision"])
        self.assertEqual(first_cap["id"], second_cap["id"])
        self.assertEqual(first_cap["attributes"]["pictureIndex"], second_cap["attributes"]["pictureIndex"])
        self.assertNotEqual(first_cap["observedAt"], second_cap["observedAt"])
        response = await view.get(request(token=token, query={"revision": second["revision"]}), second_cap["id"])
        self.assertEqual(response["body"], pictures["on"])

    async def test_history_includes_recorded_stationary_position_at_window_start(self):
        self.entry.options["vehicles"] = [{"id": "car", "label": "Car", "card_profile": True,
            "history_enabled": True, "card_slots": {"location": "device_tracker.car"}, "sources": {}}]
        self.hass.states.values["device_tracker.car"] = state("device_tracker.car", "home", latitude=20, longitude=30)
        self.hass.config.components = {"recorder"}
        old = state("device_tracker.car", "home", latitude=50, longitude=10)
        old.last_updated = datetime.now(timezone.utc) - timedelta(days=2)
        future = state("device_tracker.car", "home", latitude=70, longitude=20)
        future.last_updated = datetime.now(timezone.utc) + timedelta(days=1)
        naive = state("device_tracker.car", "home", latitude=60, longitude=15)
        naive.last_updated = datetime.now().replace(tzinfo=None)
        recorder = AsyncMock(return_value={"device_tracker.car": [old, future, naive]})
        self.hass.recorder = SimpleNamespace(async_add_executor_job=recorder)
        token, _ = await self.pair()
        snapshot, _ = self.ns["build_snapshot"](self.hass, self.entry)
        cap = next(cap for cap in snapshot["capabilities"] if cap["kind"] == "vehicle.location")
        req = request(token=token, query={"revision": snapshot["revision"]})
        response = await self.ns["VehicleHistoryView"](self.hass).get(req, cap["id"])
        self.assertEqual(response["status"], 200)
        payload = response["payload"]
        self.assertEqual(payload["samples"], [{"observedAt": payload["from"], "latitude": 50, "longitude": 10}])
        self.assertEqual(recorder.call_args.args[5:10], (None, True, False, False, False))
        old.state = "unavailable"
        self.assertEqual((await self.ns["VehicleHistoryView"](self.hass).get(req, cap["id"]))["status"], 503)
        recorder.return_value = {}
        self.assertEqual((await self.ns["VehicleHistoryView"](self.hass).get(req, cap["id"]))["status"], 503)

    async def test_location_history_requires_opt_in_and_rechecks_after_query(self):
        self.entry.options["vehicles"] = [{"id": "car", "label": "Car", "card_profile": True,
            "history_enabled": True, "card_slots": {"location": "device_tracker.car"}, "sources": {}}]
        self.hass.states.values["device_tracker.car"] = state("device_tracker.car", "home")
        self.hass.config.components = {"recorder"}
        points = [state("device_tracker.car", "home", latitude=50, longitude=10) for _ in range(310)]
        for index, point in enumerate(points):
            point.last_updated -= timedelta(seconds=310-index)
        self.hass.recorder = SimpleNamespace(async_add_executor_job=AsyncMock(
            return_value={"device_tracker.car": points}))
        token, _ = await self.pair()
        snapshot, _ = self.ns["build_snapshot"](self.hass, self.entry)
        cap = next(cap for cap in snapshot["capabilities"] if cap["kind"] == "vehicle.location")
        req = request(token=token, query={"revision": snapshot["revision"]})
        view = self.ns["VehicleHistoryView"](self.hass)
        self.assertEqual((await view.get(request(), cap["id"]))["status"], 401)
        response = await view.get(req, cap["id"])
        self.assertEqual(len(response["payload"]["samples"]), 300)
        self.assertEqual(response["payload"]["samples"][0]["observedAt"], points[0].last_updated.isoformat())
        self.assertEqual(response["payload"]["samples"][-1]["observedAt"], points[-1].last_updated.isoformat())
        async def revoke(*args):
            self.entry.options["vehicles"][0]["history_enabled"] = False
            return {"device_tracker.car": points}
        self.hass.recorder.async_add_executor_job.side_effect = revoke
        self.assertEqual((await view.get(req, cap["id"]))["status"], 409)

    async def test_number_and_select_dispatch_rechecks_live_metadata(self):
        self.entry.options.update({
            "vehicles": [{"id": "car", "label": "Car", "card_profile": True, "sources": {},
                "card_slots": {"charge_target": "number.target", "charge_mode_select": "select.mode"}}],
            "controls": {"set_value": ["number.target"], "select_option": ["select.mode"]},
        })
        self.hass.states.values["number.target"] = state("number.target", "80", min=20, max=100, step=5)
        self.hass.states.values["select.mode"] = state("select.mode", "manual", options=["manual", "timer"])
        token, _ = await self.pair()
        snapshot, _ = self.ns["build_snapshot"](self.hass, self.entry)
        caps = {cap["attributes"].get("cardSlot"): cap for cap in snapshot["capabilities"]}
        body = {"capabilityId": caps["charge_target"]["id"], "action": "set_value",
                "parameters": {"value": 80}, "expectedRevision": snapshot["revision"]}
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 200)
        self.hass.services.async_call.assert_awaited_with("number", "set_value",
            {"entity_id": "number.target", "value": 80}, blocking=True)
        self.hass.states.values["number.target"].attributes["max"] = 70
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 400)
        body.update(capabilityId=caps["charge_mode_select"]["id"], action="select_option", parameters={"option": "timer"})
        self.hass.states.values["select.mode"].attributes["options"] = ["manual"]
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 400)
        self.entry.options["controls"].pop("select_option")
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 409)

    async def test_native_commands_require_mapping_opt_in_device_and_live_schema(self):
        self.entry.options["vehicles"] = [{
            "id": "car", "label": "Car", "card_profile": True, "sources": {},
            "card_slots": {"lock": "lock.car"}, "native_anchor": "lock.car",
            "native_actions": ["start_charger", "start_climate_control_glass_seats", "refresh_cloud_data"],
            "native_cloud_refresh": False,
        }]
        self.hass.states.values["lock.car"] = state("lock.car", "locked")
        self.hass.entities["lock.car"] = SimpleNamespace(platform="audiconnect", device_id="device-private",
                                                          config_entry_id="entry-private", area_id=None)
        self.hass.devices["device-private"] = SimpleNamespace(config_entries={"entry-private"}, area_id=None)
        self.hass.config_entries.async_get_entry = lambda entry_id: SimpleNamespace(domain="audiconnect")
        schemas = {
            "execute_vehicle_action": SimpleNamespace(schema=vol.Schema({
                vol.Required("device_id"): str, vol.Required("action"): vol.In(["start_charger"])})),
            "start_climate_control": SimpleNamespace(schema=vol.Schema({
                vol.Required("device_id"): str, vol.Required("temp_c"): 21,
                vol.Required("glass_heating"): True, vol.Required("seat_fl"): True,
                vol.Required("seat_fr"): True, vol.Required("seat_rl"): True, vol.Required("seat_rr"): True})),
            "refresh_cloud_data": SimpleNamespace(schema=vol.Schema({})),
        }
        self.hass.services.async_services_for_domain = lambda domain: schemas
        token, _ = await self.pair()
        snapshot, _ = self.ns["build_snapshot"](self.hass, self.entry)
        cap = next(cap for cap in snapshot["capabilities"] if cap["attributes"].get("cardSlot") == "commands")
        self.assertEqual({item["action"] for item in cap["controls"]},
                         {"start_charger", "start_climate_control_glass_seats"})
        self.assertNotIn("device-private", json.dumps(snapshot))
        body = {"capabilityId": cap["id"], "action": "start_climate_control_glass_seats",
                "parameters": {}, "expectedRevision": snapshot["revision"]}
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 200)
        self.hass.services.async_call.assert_awaited_with("audiconnect", "start_climate_control", {
            "device_id": "device-private", "temp_c": 21, "glass_heating": True,
            "seat_fl": True, "seat_fr": True, "seat_rl": True, "seat_rr": True}, blocking=True)
        body["parameters"] = {"temp_c": 30}
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 400)
        body.update(action="start_charger", parameters={})
        schemas["execute_vehicle_action"].schema = vol.Schema({vol.Required("vin"): str})
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 400)
        schemas["execute_vehicle_action"].schema = vol.Schema({vol.Required("device_id"): str,
                                                                vol.Required("action"): str})
        self.hass.services.async_call.side_effect = RuntimeError("native rejection")
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 503)
        self.hass.services.async_call.side_effect = None
        self.entry.options["vehicles"][0]["native_cloud_refresh"] = True
        snapshot, _ = self.ns["build_snapshot"](self.hass, self.entry)
        cap = next(cap for cap in snapshot["capabilities"] if cap["attributes"].get("cardSlot") == "commands")
        body.update(capabilityId=cap["id"], action="refresh_cloud_data", expectedRevision=snapshot["revision"])
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 200)
        self.hass.services.async_call.assert_awaited_with("audiconnect", "refresh_cloud_data", {}, blocking=True)
        self.hass.entities["lock.car"].device_id = "other"
        self.assertEqual((await self.action_view.post(request(body, token)))["status"], 409)

    async def test_vehicle_image_read_authorization_revision_and_media(self):
        with TemporaryDirectory() as temp:
            www = Path(temp)
            path = www / "car.png"
            Image.new("RGB", (2, 2)).save(path)
            self.hass.config.path = lambda name: str(www)
            self.entry.options["vehicles"] = [{
                "id": "car", "label": "Car", "picture": "/local/car.png", "sources": {},
            }]
            token, _ = await self.pair()
            snapshot = (await self.snapshot_view.get(request(token=token)))["payload"]
            cap = next(cap for cap in snapshot["capabilities"] if cap["kind"] == "vehicle.image")
            view = self.ns["VehicleImageView"](self.hass)
            req = request(token=token)
            req.query = {"revision": snapshot["revision"]}
            self.assertEqual((await view.get(request(), cap["id"]))["status"], 401)
            self.assertEqual((await view.get(request(token=token), cap["id"]))["status"], 409)
            self.assertEqual((await view.get(req, "unknown"))["status"], 403)
            light = next(cap for cap in snapshot["capabilities"] if cap["kind"] == "light.member")
            self.assertEqual((await view.get(req, light["id"]))["status"], 403)
            response = await view.get(req, cap["id"])
            self.assertEqual(response["status"], 200)
            self.assertEqual(response["body"], path.read_bytes())
            self.assertEqual(response["content_type"], "image/png")
            self.assertEqual(response["headers"]["Cache-Control"], "private, no-store")
            path.unlink()
            self.assertEqual((await view.get(req, cap["id"]))["status"], 404)
            self.entry.options["vehicles"][0]["picture"] = "/local/replacement.png"
            self.assertEqual((await view.get(req, cap["id"]))["status"], 409)

    async def test_vehicle_image_rechecks_revocation_and_exposure_after_io(self):
        self.entry.options["vehicles"] = [{
            "id": "car", "label": "Car", "picture": "/local/car.png", "sources": {},
        }]
        token, _ = await self.pair()
        snapshot = (await self.snapshot_view.get(request(token=token)))["payload"]
        cap = next(cap for cap in snapshot["capabilities"] if cap["kind"] == "vehicle.image")
        view = self.ns["VehicleImageView"](self.hass)
        req = request(token=token)
        req.query = {"revision": snapshot["revision"]}
        def reconfigure(*args):
            self.entry.options["vehicles"][0]["picture"] = "/local/new.png"
            return b"not-sent", "image/png"
        self.hass.async_add_executor_job.side_effect = reconfigure
        response = await view.get(req, cap["id"])
        self.assertEqual(response["status"], 409)
        self.assertNotIn("body", response)
        self.entry.options["vehicles"][0]["picture"] = "/local/car.png"
        def revoke(*args):
            self.entry.options.pop("pairing")
            return b"not-sent", "image/png"
        self.hass.async_add_executor_job.side_effect = revoke
        response = await view.get(req, cap["id"])
        self.assertEqual(response["status"], 401)
        self.assertNotIn("body", response)


if __name__ == "__main__":
    unittest.main()
