"""Narrow, explicitly approved native vehicle operations."""

import voluptuous as vol

from homeassistant.helpers import device_registry as dr, entity_registry as er

SEATS = {"seat_fl": True, "seat_fr": True, "seat_rl": True, "seat_rr": True}
NATIVE_ACTIONS = {
    **{action: ("execute_vehicle_action", {"action": action}) for action in (
        "start_charger", "stop_charger", "start_timed_charger", "stop_climatisation",
        "start_window_heating", "stop_window_heating", "stop_preheater")},
    "refresh_vehicle_data": ("refresh_vehicle_data", {}),
    "refresh_cloud_data": ("refresh_cloud_data", {}),
    "start_climate_control": ("start_climate_control", {"temp_c": 21}),
    "start_climate_control_glass": ("start_climate_control", {"temp_c": 21, "glass_heating": True}),
    "start_climate_control_glass_seats": (
        "start_climate_control", {"temp_c": 21, "glass_heating": True, **SEATS}),
    "start_auxiliary_heating_20": ("start_auxiliary_heating", {"duration": 20}),
    "start_auxiliary_heating_40": ("start_auxiliary_heating", {"duration": 40}),
}


def resolve_native_device(hass, vehicle: dict) -> str | None:
    """Resolve an explicitly selected and mapped native Audi entity to its device."""
    entity_id = vehicle.get("native_anchor")
    selected = {source for sources in vehicle.get("sources", {}).values() for source in sources}
    selected.update(vehicle.get("card_slots", {}).values())
    if not isinstance(entity_id, str) or entity_id not in selected:
        return None
    state = hass.states.get(entity_id)
    if (state is None or state.state == "unavailable" or state.attributes.get("restored")
            or (state.state == "unknown" and not entity_id.startswith("button."))):
        return None
    registered = er.async_get(hass).async_get(entity_id)
    if not registered or registered.platform != "audiconnect" or not registered.device_id or not registered.config_entry_id:
        return None
    device = dr.async_get(hass).async_get(registered.device_id)
    entry = hass.config_entries.async_get_entry(registered.config_entry_id)
    if not device or registered.config_entry_id not in device.config_entries or not entry or entry.domain != "audiconnect":
        return None
    return registered.device_id


def native_payload(hass, device_id: str, action: str) -> tuple[str, dict] | None:
    """Allow only fixed payloads accepted by the currently registered native schema."""
    if action not in NATIVE_ACTIONS:
        return None
    service, parameters = NATIVE_ACTIONS[action]
    payload = dict(parameters)
    if action != "refresh_cloud_data":
        payload["device_id"] = device_id
    handler = hass.services.async_services_for_domain("audiconnect").get(service)
    if handler is None or not isinstance(getattr(handler, "schema", None), vol.Schema):
        return None
    try:
        handler.schema(payload)
    except vol.Invalid:
        return None
    return service, payload
