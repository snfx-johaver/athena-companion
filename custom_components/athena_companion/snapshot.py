"""Project only user-selected sources; provider identifiers never cross the boundary."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any

from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

from .const import CARD_SLOTS, CONTROL_ROLES, ENERGY_ROLES, GROUPS, LIGHT_ATTRIBUTES, SECURITY_ROLES, VERSION
from .policy import action_service, capability_id, controls, energy_value, revision, vehicle_pictures
from .native_vehicle import NATIVE_ACTIONS, native_payload, resolve_native_device


def control_sources(options: dict) -> set[str]:
    result = set()
    for group, roles in CONTROL_ROLES.items():
        mappings = [options.get("security", {})] if group == "security" else [
            vehicle.get("sources", {}) for vehicle in options.get("vehicles", [])
        ]
        for mapping in mappings:
            for role, domains in roles.items():
                result.update(entity for entity in mapping.get(role, [])
                              if entity.split(".")[0] in domains)
        if group == "vehicles":
            for vehicle in options.get("vehicles", []):
                if vehicle.get("card_profile"):
                    for slot, entity in vehicle.get("card_slots", {}).items():
                        if slot in CARD_SLOTS and slot != "climate_entity" and isinstance(entity, str):
                            domains, role = CARD_SLOTS[slot]
                            if slot == "charging" and entity.startswith("switch."):
                                role = "switch"
                            if entity.split(".")[0] in domains and entity.split(".")[0] in roles.get(role, []):
                                result.add(entity)
    return result


def area_for(hass, entity_id: str) -> str | None:
    registry = er.async_get(hass)
    entity = registry.async_get(entity_id)
    if entity:
        if entity.area_id:
            return entity.area_id
        device = dr.async_get(hass).async_get(entity.device_id) if entity.device_id else None
        if device and device.area_id:
            return device.area_id
    return None


def members(hass, entity_id: str) -> list[str]:
    state = hass.states.get(entity_id)
    value = state.attributes.get("entity_id", []) if state else []
    return sorted(item for item in value if isinstance(item, str)) if isinstance(value, (list, tuple, set, frozenset)) else []


def scene_targets(hass, entity_id: str) -> list[str] | None:
    state = hass.states.get(entity_id)
    if state is None:
        return None
    if "entity_id" in state.attributes:
        targets = state.attributes["entity_id"]
        if not isinstance(targets, (list, tuple, set, frozenset)) or not targets:
            return None
        return sorted(set(targets)) if all(isinstance(item, str) for item in targets) else None
    registry = er.async_get(hass)
    registered = registry.async_get(entity_id)
    if registered is None or registered.platform != "hue" or not registered.config_entry_id:
        return None
    config_entry = hass.config_entries.async_get_entry(registered.config_entry_id)
    bridge = getattr(config_entry, "runtime_data", None)
    if bridge is None or getattr(bridge, "api_version", None) != 2:
        return None
    # Hue deliberately omits targets from state attributes. Read its cached
    # typed scene actions, never infer authority from a room/name match.
    resource = bridge.api.scenes.get(registered.unique_id)
    actions = getattr(resource, "actions", None)
    if not actions:
        return None
    result = []
    for action in actions:
        if action.target.rtype.value != "light":
            return None
        target = registry.async_get_entity_id("light", "hue", action.target.rid)
        if target is None:
            return None
        result.append(target)
    return sorted(set(result))


def light_targets(hass, entity_id: str, ancestors: frozenset[str] = frozenset()) -> set[str] | None:
    """Resolve light groups to leaves; unknown, mixed or cyclic targets fail closed."""
    state = hass.states.get(entity_id)
    if not entity_id.startswith("light.") or state is None or entity_id in ancestors:
        return None
    if "entity_id" not in state.attributes:
        return {entity_id}
    children = state.attributes["entity_id"]
    if not isinstance(children, (list, tuple, set, frozenset)) or not children:
        return None
    result = set()
    for child in children:
        if not isinstance(child, str):
            return None
        resolved = light_targets(hass, child, ancestors | {entity_id})
        if not resolved:
            return None
        result.update(resolved)
    return result


def verified_scene_targets(hass, entity_id: str) -> set[str] | None:
    targets = scene_targets(hass, entity_id)
    if not targets:
        return None
    result = set()
    for target in targets:
        resolved = light_targets(hass, target)
        if not resolved:
            return None
        result.update(resolved)
    return result


def light_area(hass, entity_id: str) -> str | None:
    area = area_for(hass, entity_id)
    if area:
        return area
    areas = [area_for(hass, item) for item in members(hass, entity_id)]
    return Counter(item for item in areas if item).most_common(1)[0][0] if any(areas) else None


def selected_lights(hass, config: dict) -> list[str]:
    result = set(config.get("entities", []))
    for state in hass.states.async_all("light"):
        if area_for(hass, state.entity_id) in config.get("areas", []):
            result.add(state.entity_id)
    pending = list(result)
    while pending:
        for item in members(hass, pending.pop()):
            if item.startswith("light.") and item not in result:
                result.add(item)
                pending.append(item)
    return sorted(result)


def discover_scenes(hass, lights: list[str]) -> list[str]:
    targets = set()
    for light in lights:
        targets.update(light_targets(hass, light) or set())
    result = []
    for state in hass.states.async_all("scene"):
        scene = verified_scene_targets(hass, state.entity_id)
        if scene and scene <= targets:
            result.append(state.entity_id)
    return sorted(result)


def build_snapshot(hass, entry) -> tuple[dict, dict]:
    """Return a public snapshot and private per-request dispatch table."""
    now = datetime.now(timezone.utc)
    options = dict(entry.options)
    secret = entry.data["id_secret"]
    groups: dict[str, list[str]] = {group: [] for group in GROUPS}
    capabilities: dict[str, dict] = {}
    dispatch: dict[str, dict] = {}
    selected_control_sources = control_sources(options)

    def identifier(key: str) -> str:
        return capability_id(secret, key)

    def expose(group: str, role: str, entity_id: str, *, key: str | None = None,
               metadata: dict | None = None, allow_control: bool = False, read_only: bool = False) -> dict:
        kind = f"{'vehicle' if group == 'vehicles' else 'light' if group == 'lights' else group}.{role}"
        cap_id = identifier(key or f"{kind}:{entity_id}")
        state = hass.states.get(entity_id)
        attrs = dict(state.attributes) if state else {}
        output_state = state.state if state else None
        output_unit = attrs.get("unit_of_measurement")
        available = state is not None and state.state not in {"unavailable", "unknown"} and not attrs.get("restored")
        # Scenes and buttons have no meaningful state until first activation.
        if entity_id.startswith(("scene.", "button.")) and state and not attrs.get("restored"):
            available = state.state != "unavailable"
        public_attrs: dict[str, Any] = {"role": role, "stale": False, **(metadata or {})}
        if attrs.get("device_class"):
            public_attrs["deviceClass"] = attrs["device_class"]
        if group == "lights" and not entity_id.startswith("scene."):
            public_attrs.update({name: attrs[name] for name in LIGHT_ATTRIBUTES if name in attrs})
            if "supported_color_modes" in public_attrs:
                public_attrs["supported_color_modes"] = sorted(public_attrs["supported_color_modes"])
        if group in {"home", "environment"}:
            public_attrs.update({name: attrs[name] for name in ("temperature", "current_temperature", "humidity") if name in attrs})
        if group == "vehicles" and role == "location":
            public_attrs.update({name: attrs[name] for name in ("latitude", "longitude", "gps_accuracy") if name in attrs})
        if group == "energy" and state:
            age = (now - state.last_updated).total_seconds()
            public_attrs["stale"] = age > options.get("energy", {}).get("maxAgeMinutes", 15) * 60 or age < -60
            number, unit = energy_value(state, energy, role)
            output_state, output_unit = number, unit
            valid = unit == "%" and number is not None and 0 <= number <= 100 if role == "battery_soc" else unit in {"W", "kW", "MW"} and number is not None
            if role in {"home", "solar", "ev", "solarToEv", "batteryToEv"} and number is not None and number < 0:
                valid = False
            available = bool(available and valid and not public_attrs["stale"])
            if not valid:
                public_attrs["reason"] = "Invalid measurement or incompatible unit"
        domain = entity_id.split(".")[0]
        if group == "security" and domain not in SECURITY_ROLES[role]:
            available = False
            public_attrs["reason"] = "Group member is not a supported source for this role"
        selected_actions = [
            action for action, sources in options.get("controls", {}).items()
            if entity_id in sources and entity_id in selected_control_sources
            and domain in CONTROL_ROLES.get(group, {}).get(role, [])
        ]
        descriptor = controls(domain, attrs, bool(not read_only and available and (allow_control or selected_actions)), selected_actions)
        descriptor = [item for item in descriptor
                      if hass.services.has_service(*action_service(item["action"], domain))]
        area_id = light_area(hass, entity_id) if group == "lights" else area_for(hass, entity_id)
        area = ar.async_get(hass).async_get_area(area_id) if area_id else None
        cap = {
            "id": cap_id, "kind": kind, "label": str(attrs.get("friendly_name") or role.replace("_", " ").title()),
            "available": bool(available), "observedAt": state.last_updated.isoformat() if state else None,
            "state": output_state, "unit": output_unit,
            "attributes": public_attrs, "controls": descriptor,
        }
        if area:
            cap["area"] = {"id": identifier(f"area:{area.id}"), "label": area.name}
        capabilities[cap_id] = cap
        if cap_id not in groups[group]:
            groups[group].append(cap_id)
        dispatch[cap_id] = {"entity_id": entity_id, "controls": descriptor, "available": available}
        return cap

    for entity_id in options.get("home", {}).get("entities", []):
        expose("home", entity_id.split(".")[0], entity_id)
    light_config = options.get("lights", {})
    lights = selected_lights(hass, light_config)
    light_caps = {}
    for entity_id in lights:
        role = "group" if members(hass, entity_id) else "member"
        light_caps[entity_id] = expose("lights", role, entity_id, allow_control=light_config.get("allow_controls", False))
    scene_caps = {}
    resolved_scenes = {}
    scenes = set(light_config.get("scenes", []))
    if light_config.get("auto_scenes", False):
        scenes.update(discover_scenes(hass, lights))
    scenes.difference_update(light_config.get("excluded_scenes", []))
    for entity_id in sorted(scenes):
        targets = verified_scene_targets(hass, entity_id) or set()
        resolved_scenes[entity_id] = targets
        safe = bool(targets and targets <= set(lights))
        scene_caps[entity_id] = expose("lights", "scene", entity_id,
            allow_control=safe and light_config.get("allow_controls", False),
            metadata={"targetIds": [light_caps[target]["id"] for target in sorted(targets) if target in light_caps]})
        if not safe:
            scene_caps[entity_id]["attributes"]["reason"] = "Scene targets cannot be verified within the exposed lights"
    for entity_id, cap in light_caps.items():
        related_targets = light_targets(hass, entity_id) or set()
        cap["attributes"]["memberIds"] = [light_caps[item]["id"] for item in members(hass, entity_id) if item in light_caps]
        cap["attributes"]["sceneIds"] = [
            item["id"] for scene, item in scene_caps.items()
            if resolved_scenes[scene] and resolved_scenes[scene] <= related_targets
        ]

    energy = options.get("energy", {})
    topology = {name: energy.get(name, default) for name, default in {
        "gridPositive": "import", "batteryPositive": "charge", "deriveHome": False,
        "homeBoundary": "unknown", "maxAgeMinutes": 15,
    }.items()}
    for role in ENERGY_ROLES:
        if energy.get(role):
            expose("energy", role, energy[role], metadata=topology)
        elif role in {"solar", "battery", "ev"} and energy.get(f"{role}_absent"):
            cap_id = identifier(f"energy.{role}:absent")
            capabilities[cap_id] = {
                "id": cap_id, "kind": f"energy.{role}", "label": role.title(),
                "available": True, "observedAt": now.isoformat(), "state": None, "unit": None,
                "attributes": {"role": role, "absent": True, "stale": False, **topology}, "controls": [],
            }
            groups["energy"].append(cap_id)
    for vehicle in options.get("vehicles", []):
        vehicle_id = identifier(f"vehicle:{vehicle['id']}")
        profile = {"cardProfile": "vehicle_card_v1"} if vehicle.get("card_profile") else {}
        image_entity = vehicle.get("image_entity")
        image_offset = 1 if profile else 0
        if isinstance(image_entity, str) and image_entity.startswith("image."):
            image_offset = 1
            image_state = hass.states.get(image_entity)
            image_timestamp = None
            if image_state and image_state.state not in {None, "unknown", "unavailable"}:
                try:
                    image_timestamp = datetime.fromisoformat(image_state.state.replace("Z", "+00:00"))
                except (ValueError, TypeError):
                    pass
            available = bool(image_timestamp and image_timestamp.tzinfo and not image_state.attributes.get("restored"))
            cap_id = identifier(f"vehicle:{vehicle['id']}:image_entity:{image_entity}")
            capabilities[cap_id] = {
                "id": cap_id, "kind": "vehicle.image", "label": f"{vehicle['label']} picture",
                "available": available, "observedAt": image_timestamp.isoformat() if available else None,
                "state": None, "unit": None,
                "attributes": {"role": "image", "stale": not available, "vehicleId": vehicle_id,
                               "vehicleLabel": vehicle["label"], "pictureIndex": 0, **profile}, "controls": [],
            }
            groups["vehicles"].append(cap_id)
            dispatch[cap_id] = {"entity_id": image_entity, "image_entity": image_entity,
                                "image_state": image_state.state if available else None,
                                "controls": [], "available": available}
        for picture_index, picture in enumerate(vehicle_pictures(vehicle)):
            key = f"vehicle:{vehicle['id']}:image"
            if picture != vehicle.get("picture"):
                key += f":{picture}"
            cap_id = identifier(key)
            capabilities[cap_id] = {
                "id": cap_id, "kind": "vehicle.image", "label": f"{vehicle['label']} picture",
                "available": True, "observedAt": None, "state": None, "unit": None,
                "attributes": {"role": "image", "stale": False, "vehicleId": vehicle_id,
                               "vehicleLabel": vehicle["label"], "pictureIndex": picture_index + image_offset,
                               **profile}, "controls": [],
            }
            groups["vehicles"].append(cap_id)
            dispatch[cap_id] = {"entity_id": None, "picture": picture, "controls": [], "available": True}
        for role, entity_ids in vehicle.get("sources", {}).items():
            for entity_id in entity_ids:
                expose("vehicles", role, entity_id, key=f"vehicle:{vehicle['id']}:{role}:{entity_id}",
                       metadata={"vehicleId": vehicle_id, "vehicleLabel": vehicle["label"]})
        if profile:
            for slot, entity_id in vehicle.get("card_slots", {}).items():
                if slot not in CARD_SLOTS or not isinstance(entity_id, str):
                    continue
                domains, role = CARD_SLOTS[slot]
                if entity_id.split(".")[0] not in domains:
                    continue
                if slot == "charging" and entity_id.startswith("switch."):
                    role = "switch"
                cap = expose("vehicles", role, entity_id, key=f"vehicle:{vehicle['id']}:card:{slot}:{entity_id}",
                             metadata={"vehicleId": vehicle_id, "vehicleLabel": vehicle["label"],
                                       "cardSlot": slot, **profile}, read_only=slot == "climate_entity")
                cap["label"] = slot.replace("_", " ").title()
                if slot == "location":
                    cap["attributes"]["historyEnabled"] = bool(vehicle.get("history_enabled"))
                    dispatch[cap["id"]]["history_enabled"] = bool(vehicle.get("history_enabled"))
            selected_actions = [action for action in vehicle.get("native_actions", []) if action != "refresh_cloud_data"]
            if vehicle.get("native_cloud_refresh"):
                selected_actions = [*selected_actions, "refresh_cloud_data"]
            if vehicle.get("native_anchor") or selected_actions:
                device_id = resolve_native_device(hass, vehicle)
                commands = {}
                if device_id:
                    for action in selected_actions:
                        if action in NATIVE_ACTIONS and (payload := native_payload(hass, device_id, action)):
                            commands[action] = payload
                cap_id = identifier(f"vehicle:{vehicle['id']}:native_commands")
                descriptors = [{"action": action, "parameters": {}} for action in commands]
                anchor_state = hass.states.get(vehicle.get("native_anchor")) if device_id else None
                capabilities[cap_id] = {
                    "id": cap_id, "kind": "vehicle.command", "label": "Vehicle commands",
                    "available": bool(device_id), "observedAt": anchor_state.last_updated.isoformat() if anchor_state else None,
                    "state": None, "unit": None,
                    "attributes": {"role": "command", "stale": not bool(device_id), "vehicleId": vehicle_id,
                                   "vehicleLabel": vehicle["label"], "cardSlot": "commands", **profile},
                    "controls": descriptors,
                }
                groups["vehicles"].append(cap_id)
                dispatch[cap_id] = {"entity_id": vehicle.get("native_anchor"), "available": bool(device_id),
                                    "controls": descriptors, "native_commands": commands, "native_device_id": device_id}
    for role, entity_ids in options.get("security", {}).items():
        for entity_id in entity_ids:
            pending = [entity_id]
            visited = set()
            while pending:
                target = pending.pop()
                if target in visited:
                    continue
                visited.add(target)
                cap = expose("security", role, target)
                children = members(hass, target)
                cap["attributes"]["memberIds"] = [identifier(f"security.{role}:{child}") for child in children]
                state = hass.states.get(target)
                raw_members = state.attributes.get("entity_id") if state else None
                dispatch[cap["id"]]["coverage_valid"] = bool(
                    state and ("entity_id" not in state.attributes or (
                        isinstance(raw_members, (list, tuple, set, frozenset)) and raw_members
                        and all(isinstance(child, str) for child in raw_members)
                    )))
                pending.extend(children)

    def source_coverage(cap_id: str, ancestors: frozenset[str] = frozenset()) -> tuple[set[str], bool]:
        cap = capabilities.get(cap_id)
        if cap is None or cap_id in ancestors:
            return {cap_id}, False
        children = cap["attributes"].get("memberIds", [])
        leaves = set()
        complete = cap["available"] and dispatch[cap_id]["coverage_valid"]
        for child in children:
            child_leaves, child_complete = source_coverage(child, ancestors | {cap_id})
            leaves.update(child_leaves)
            complete = complete and child_complete
        return leaves or {cap_id}, bool(complete)

    for cap_id in groups["security"]:
        leaves, complete = source_coverage(cap_id)
        capabilities[cap_id]["attributes"]["coverage"] = {
            "configured": True, "scope": "mapped_sources", "total": len(leaves),
            "available": sum(bool(capabilities.get(leaf, {}).get("available")) for leaf in leaves),
            "complete": complete,
        }
    for entity_id in options.get("environment", {}).get("entities", []):
        expose("environment", entity_id.split(".")[0], entity_id)
    coverage = {
        group: {"configured": bool(ids), "available": sum(capabilities[item]["available"] for item in ids),
                "total": len(ids), "complete": bool(ids) and all(capabilities[item]["available"] for item in ids)}
        for group, ids in groups.items()
    }
    coverage["security"]["scope"] = "mapped_sources"
    coverage["security"]["complete"] = bool(groups["security"]) and all(
        capabilities[item]["attributes"]["coverage"]["complete"] for item in groups["security"])
    coverage["security"]["roles"] = {}
    for role in SECURITY_ROLES:
        ids = [item for item in groups["security"] if capabilities[item]["attributes"]["role"] == role]
        coverage["security"]["roles"][role] = {
            "configured": bool(ids), "scope": "mapped_sources", "total": len(ids),
            "available": sum(capabilities[item]["available"] for item in ids),
            "complete": bool(ids) and all(capabilities[item]["attributes"]["coverage"]["complete"] for item in ids),
        }
    return {
        "version": 1, "companionVersion": VERSION, "generatedAt": now.isoformat(),
        "revision": revision({**options, "resolved": [
            [key, value["entity_id"], value.get("native_device_id"), capabilities[key]["attributes"].get("memberIds", []),
             capabilities[key]["attributes"].get("targetIds", [])]
            for key, value in sorted(dispatch.items())
        ]}), "capabilities": list(capabilities.values()),
        "groups": groups, "coverage": coverage,
    }, dispatch
