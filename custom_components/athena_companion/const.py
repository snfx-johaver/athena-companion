"""ATHENA's explicitly exposed, deterministic Companion contract."""

DOMAIN = "athena_companion"
VERSION = "0.0.3"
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
CONTROL_ROLES = {
    "security": {"alarm": ["alarm_control_panel"], "lock": ["lock"],
                 "camera_privacy": ["switch", "input_boolean"]},
    "vehicles": {"lock_state": ["lock"], "charging": ["switch"],
                 "climate": ["climate", "switch"], "command": ["button"]},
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
