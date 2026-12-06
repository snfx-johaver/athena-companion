"""ATHENA's explicitly exposed, deterministic Companion contract."""

DOMAIN = "athena_companion"
VERSION = "0.0.4"
BASE_URL = "/api/athena_companion/v1"
GROUPS = ("home", "lights", "energy", "vehicles", "security", "environment")
ENERGY_ROLES = ("home", "grid", "solar", "battery", "battery_soc", "ev", "solarToEv", "batteryToEv")
VEHICLE_ROLES = {
    "battery": ["sensor"],
    "range": ["sensor"],
    "charging": ["sensor", "binary_sensor", "switch"],
    "charging_time": ["sensor"],
    "mileage": ["sensor"],
    "movement": ["binary_sensor", "sensor"],
    "lock_state": ["lock", "binary_sensor", "sensor"],
    "opening": ["binary_sensor", "sensor"],
    "climate": ["climate", "sensor", "binary_sensor", "switch"],
    "location": ["device_tracker"],
    "indicator": ["sensor", "binary_sensor"],
    "command": ["button"],
}
CARD_SLOTS = {
    **{slot: (["sensor", "binary_sensor"], "reading") for slot in (
        "battery_soc", "range", "charge_state", "charge_mode", "charge_power", "charge_rate",
        "charge_remaining", "charge_completion", "plug_state", "plug_lock", "external_power",
        "charge_led", "climate_state", "climate_remaining", "opening_doors", "opening_windows",
        "opening_hood", "opening_trunk", "parking_lights", "door_front_left", "door_front_right",
        "door_rear_left", "door_rear_right", "window_front_left", "window_front_right",
        "window_rear_left", "window_rear_right", "location_updated", "mileage", "inspection",
        "car_type", "engine_type", "engine_range", "last_updated", "liability", "recall",
        "inspection_expiry", "registration", "movement")},
    "charging": (["sensor", "binary_sensor", "switch"], "reading"),
    "lock": (["lock", "sensor", "binary_sensor"], "lock"),
    "charge_target": (["number"], "number"),
    "charge_mode_select": (["select"], "select"),
    "climate_entity": (["climate"], "climate"),
    "location": (["device_tracker"], "location"),
    "flash_lights": (["button"], "command"),
    "refresh_vehicle_data": (["button"], "command"),
    **{slot: (["switch"], "switch") for slot in (
        "climate_at_unlock", "seat_front_left", "seat_front_right", "seat_rear_left",
        "seat_rear_right", "window_heating", "preheater")},
}
CONTROL_ROLES = {
    "security": {"alarm": ["alarm_control_panel"], "lock": ["lock"],
                 "camera_privacy": ["switch", "input_boolean"]},
    "vehicles": {"lock_state": ["lock"], "charging": ["switch"],
                 "climate": ["climate", "switch"], "command": ["button"],
                 "lock": ["lock"], "switch": ["switch"], "number": ["number"], "select": ["select"]},
}
SECURITY_ROLES = {
    "alarm": ["alarm_control_panel"],
    "lock": ["lock"],
    "opening": ["binary_sensor", "sensor"],
    "motion": ["binary_sensor"],
    "camera_privacy": ["switch", "binary_sensor", "input_boolean"],
    "smoke": ["binary_sensor"],
    "water": ["binary_sensor"],
}
HOME_DOMAINS = ["sensor", "binary_sensor", "input_boolean", "climate", "weather", "media_player", "person", "light"]
LIGHT_ATTRIBUTES = (
    "brightness", "rgb_color", "color_temp_kelvin", "supported_color_modes",
    "min_color_temp_kelvin", "max_color_temp_kelvin",
)
