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


CONTROL_SERVICES = {
    "lock": {"lock": "lock", "unlock": "unlock"},
    "alarm_control_panel": {
        "arm_home": "alarm_arm_home", "arm_away": "alarm_arm_away",
        "arm_night": "alarm_arm_night", "arm_vacation": "alarm_arm_vacation",
        "arm_custom_bypass": "alarm_arm_custom_bypass", "disarm": "alarm_disarm",
    },
    "switch": {"turn_on": "turn_on", "turn_off": "turn_off"},
    "input_boolean": {"turn_on": "turn_on", "turn_off": "turn_off"},
    "climate": {"turn_on": "turn_on", "turn_off": "turn_off"},
    "button": {"press": "press"},
    "number": {"set_value": "set_value"},
    "select": {"select_option": "select_option"},
}
CONTROL_ACTIONS = tuple(dict.fromkeys(action for actions in CONTROL_SERVICES.values() for action in actions))


def finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def supported_controls(domain: str, attributes: dict[str, Any]) -> list[dict]:
    actions = list(CONTROL_SERVICES.get(domain, {}))
    features = attributes.get("supported_features", 0)
    if not isinstance(features, int) or isinstance(features, bool):
        features = 0
    if domain == "alarm_control_panel":
        modes = {"arm_home": 1, "arm_away": 2, "arm_night": 4,
                 "arm_custom_bypass": 16, "arm_vacation": 32}
        # Never send or bypass an alarm code. Unknown code requirements fail closed.
        code_free = "code_format" in attributes and attributes["code_format"] is None
        actions = [action for action in actions if (
            code_free if action == "disarm" else
            bool(features & modes[action]) and (code_free or attributes.get("code_arm_required") is False)
        )]
    if domain == "climate":
        actions = [action for action in actions if features & (256 if action == "turn_on" else 128)]
    if domain == "number":
        low, high, step = (attributes.get(key) for key in ("min", "max", "step"))
        if any(not finite_number(v) for v in (low, high, step)) or low > high or step <= 0:
            return []
        return [{"action": "set_value", "parameters": {"value": {
            "type": "number", "min": low, "max": high, "step": step}}}]
    if domain == "select":
        options = attributes.get("options")
        if not isinstance(options, list) or not options or any(not isinstance(item, str) or not item for item in options):
            return []
        return [{"action": "select_option", "parameters": {"option": {"type": "string", "options": options}}}]
    return [{"action": action, "parameters": {}} for action in actions]


def controls(domain: str, attributes: dict[str, Any], enabled: bool,
             selected_actions: list[str] | None = None) -> list[dict]:
    if not enabled:
        return []
    if domain == "scene":
        return [{"action": "activate_scene", "parameters": {}}]
    if domain != "light":
        return [item for item in supported_controls(domain, attributes)
                if item["action"] in (selected_actions or [])]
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


def action_service(action: str, domain: str) -> tuple[str, str]:
    if action == "activate_scene" and domain in {"scene", "light"}:
        return "scene", "turn_on"
    if domain == "light" and action in {
        "turn_on", "turn_off", "set_brightness", "set_rgb_color", "set_color_temperature",
    }:
        return "light", "turn_off" if action == "turn_off" else "turn_on"
    service = CONTROL_SERVICES.get(domain, {}).get(action)
    if service is None:
        raise CapabilityError("Capability domain mismatch")
    return domain, service


def validate_action(action: str, parameters: dict, allowed: list[dict],
                    domain: str = "light") -> tuple[str, str, dict]:
    descriptor = next((item for item in allowed if item["action"] == action), None)
    if descriptor is None:
        raise CapabilityError("This capability does not expose that action")
    schema = descriptor["parameters"]
    if not isinstance(parameters, dict) or set(parameters) != set(schema):
        raise CapabilityError("Unexpected or missing action parameters")
    for key, rule in schema.items():
        value = parameters[key]
        if rule["type"] == "string":
            if not isinstance(value, str) or value not in rule["options"]:
                raise CapabilityError("Action parameter is not an available option")
            continue
        if rule["type"] == "number":
            if not finite_number(value) or not rule["min"] <= value <= rule["max"]:
                raise CapabilityError("Action parameter outside supported range or step")
            try:
                position = (value - rule["min"]) / rule["step"]
            except OverflowError as err:
                raise CapabilityError("Action parameter outside supported range or step") from err
            if not math.isfinite(position) or not math.isclose(position, round(position), rel_tol=0, abs_tol=1e-8):
                raise CapabilityError("Action parameter outside supported range or step")
            continue
        values = value if rule["type"] == "array" else [value]
        if rule["type"] == "array":
            if not isinstance(value, list) or len(value) != rule["length"]:
                raise CapabilityError("RGB requires exactly three integer components")
            rule = rule["items"]
        if any(type(number) is not int or not rule["min"] <= number <= rule["max"] for number in values):
            raise CapabilityError("Action parameter outside supported range")
    target_domain, service = action_service(action, domain)
    return target_domain, service, dict(parameters)


def vehicle_pictures(vehicle: dict) -> list[str]:
    additional = vehicle.get("pictures", [])
    if not isinstance(additional, list):
        raise CapabilityError("Vehicle pictures must be a list")
    pictures = ([vehicle["picture"]] if vehicle.get("picture") else []) + additional
    if len(pictures) > 8 or any(not isinstance(path, str) or not path for path in pictures):
        raise CapabilityError("Select at most eight nonempty vehicle picture paths")
    return list(dict.fromkeys(pictures))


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
