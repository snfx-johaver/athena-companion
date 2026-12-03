"""Pure validation shared by HTTP handling and focused regression tests."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
from typing import Any


class CapabilityError(ValueError):
    """A rejected deterministic action."""


def capability_id(secret: str, key: str) -> str:
    return hmac.new(secret.encode(), key.encode(), hashlib.sha256).hexdigest()[:32]


def revision(options: dict[str, Any]) -> str:
    exposed = {key: value for key, value in options.items() if key != "pairing"}
    return hashlib.sha256(json.dumps(exposed, sort_keys=True).encode()).hexdigest()[:24]


def controls(domain: str, attributes: dict[str, Any], enabled: bool) -> list[dict]:
    if not enabled:
        return []
    if domain == "scene":
        return [{"action": "activate_scene", "parameters": {}}]
    if domain != "light":
        return []
    result = [{"action": action, "parameters": {}} for action in ("turn_on", "turn_off")]
    modes = set(attributes.get("supported_color_modes", []))
    if modes - {"onoff", "unknown"}:
        result.append({"action": "set_brightness", "parameters": {
            "brightness": {"type": "integer", "min": 0, "max": 255},
        }})
    if modes & {"rgb", "rgbw", "rgbww", "hs", "xy"}:
        result.append({"action": "set_rgb_color", "parameters": {
            "rgb_color": {"type": "array", "length": 3, "items": {"type": "integer", "min": 0, "max": 255}},
        }})
    low, high = attributes.get("min_color_temp_kelvin"), attributes.get("max_color_temp_kelvin")
    if "color_temp" in modes and isinstance(low, int) and isinstance(high, int) and 0 < low <= high:
        result.append({"action": "set_color_temperature", "parameters": {
            "color_temp_kelvin": {"type": "integer", "min": low, "max": high},
        }})
    return result


def validate_action(action: str, parameters: dict, allowed: list[dict]) -> tuple[str, str, dict]:
    descriptor = next((item for item in allowed if item["action"] == action), None)
    if descriptor is None:
        raise CapabilityError("This capability does not expose that action")
    schema = descriptor["parameters"]
    if not isinstance(parameters, dict) or set(parameters) != set(schema):
        raise CapabilityError("Unexpected or missing action parameters")
    for key, rule in schema.items():
        value = parameters[key]
        values = value if rule["type"] == "array" else [value]
        if rule["type"] == "array":
            if not isinstance(value, list) or len(value) != rule["length"]:
                raise CapabilityError("RGB requires exactly three integer components")
            rule = rule["items"]
        if any(type(number) is not int or not rule["min"] <= number <= rule["max"] for number in values):
            raise CapabilityError("Action parameter outside supported range")
    if action == "activate_scene":
        return "scene", "turn_on", {}
    return "light", "turn_off" if action == "turn_off" else "turn_on", dict(parameters)


def validate_energy(config: dict, states: dict[str, Any]) -> None:
    if config.get("gridPositive") not in {"import", "export"}:
        raise CapabilityError("Explicit grid direction is required")
    if config.get("batteryPositive") not in {"charge", "discharge"}:
        raise CapabilityError("Explicit battery direction is required")
    if config.get("deriveHome") and config.get("homeBoundary") != "excludes_battery_charging":
        raise CapabilityError("Calculated home power requires an explicit measurement boundary")
    if config.get("deriveHome") and config.get("home"):
        raise CapabilityError("Choose measured or calculated home power, not both")
    for role in ("solar", "battery", "ev"):
        if config.get(role) and config.get(f"{role}_absent"):
            raise CapabilityError("A source cannot be both exposed and declared absent")
    for route, equipment in (("solarToEv", "solar"), ("batteryToEv", "battery")):
        if config.get(route) and (config.get(f"{equipment}_absent") or config.get("ev_absent")):
            raise CapabilityError("Dedicated EV flows cannot connect absent equipment")
    for role, entity in config.items():
        if role not in {"home", "grid", "solar", "battery", "battery_soc", "ev", "solarToEv", "batteryToEv"} or not entity:
            continue
        state = states.get(entity)
        if state is None:
            raise CapabilityError("A selected energy source no longer exists")
        expected = {"%"} if role == "battery_soc" else {"W", "kW", "MW"}
        if (config.get(f"{role}_unit") or state.attributes.get("unit_of_measurement")) not in expected:
            raise CapabilityError("Power sources must use W, kW or MW; battery state of charge must use %")
        path = config.get(f"{role}_field", "")
        if not isinstance(path, str) or (path and any(not part for part in path.split("."))):
            raise CapabilityError("Select a dotted attributes path")


def energy_value(state, config: dict, role: str) -> tuple[float | None, str | None]:
    value = state.state
    if path := config.get(f"{role}_field"):
        value = state.attributes
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
    return numeric_state(value), config.get(f"{role}_unit") or state.attributes.get("unit_of_measurement")


def numeric_state(value: str) -> float | None:
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return number if math.isfinite(number) else None
