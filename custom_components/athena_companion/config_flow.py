"""Native, explicit source selection and revocable application pairing."""

from __future__ import annotations

from pathlib import Path
import secrets

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import DOMAIN, ENERGY_ROLES, HOME_DOMAINS, SECURITY_ROLES, VEHICLE_ROLES
from .policy import CONTROL_ACTIONS, CapabilityError, action_service, supported_controls, validate_energy, vehicle_pictures
from .snapshot import control_sources
from .vehicle_image import VehicleImageError, read_vehicle_image


def _entities(domains: list[str], multiple: bool = True):
    return selector.EntitySelector(selector.EntitySelectorConfig(domain=domains, multiple=multiple))


class CompanionConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            return self.async_create_entry(title="ATHENA Companion", data={"id_secret": secrets.token_hex(32)})
        return self.async_show_form(step_id="user", data_schema=vol.Schema({}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return CompanionOptionsFlow()


class CompanionOptionsFlow(config_entries.OptionsFlow):
    def __init__(self):
        self._vehicle_id = None
        self._pair_code = None
        self._lights = None
        self._energy = None

    def _save(self, group: str, values):
        options = dict(self.config_entry.options)
        options[group] = values
        return self.async_create_entry(title="", data=options)

    async def async_step_init(self, user_input=None):
        return self.async_show_menu(step_id="init", menu_options=[
            "lights", "home", "environment", "energy", "vehicles", "security", "controls", "pair", "revoke",
        ])

    async def async_step_home(self, user_input=None):
        if user_input is not None:
            return self._save("home", user_input)
        current = self.config_entry.options.get("home", {})
        return self.async_show_form(step_id="home", data_schema=vol.Schema({
            vol.Optional("entities", default=current.get("entities", [])): _entities(HOME_DOMAINS),
        }))

    async def async_step_environment(self, user_input=None):
        if user_input is not None:
            return self._save("environment", user_input)
        current = self.config_entry.options.get("environment", {})
        return self.async_show_form(step_id="environment", data_schema=vol.Schema({
            vol.Optional("entities", default=current.get("entities", [])): _entities(["sensor", "binary_sensor", "climate", "weather"]),
        }))

    async def async_step_lights(self, user_input=None):
        if user_input is not None:
            self._lights = {**self.config_entry.options.get("lights", {}), **user_input}
            if self._lights.pop("configure_scenes", False):
                return await self.async_step_light_scenes()
            return self._save("lights", self._lights)
        current = self._lights if self._lights is not None else self.config_entry.options.get("lights", {})
        return self.async_show_form(step_id="lights", data_schema=vol.Schema({
            vol.Optional("areas", default=current.get("areas", [])): selector.AreaSelector(selector.AreaSelectorConfig(multiple=True)),
            vol.Optional("entities", default=current.get("entities", [])): _entities(["light"]),
            vol.Optional("auto_scenes", default=current.get("auto_scenes", True)): bool,
            vol.Optional("allow_controls", default=current.get("allow_controls", False)): bool,
            vol.Optional("configure_scenes", default=False): bool,
        }))

    async def async_step_light_scenes(self, user_input=None):
        if self._lights is None:
            return await self.async_step_lights()
        if user_input is not None:
            return self._save("lights", {**self._lights, **user_input})
        return self.async_show_form(step_id="light_scenes", data_schema=vol.Schema({
            vol.Optional("scenes", default=self._lights.get("scenes", [])): _entities(["scene"]),
            vol.Optional("excluded_scenes", default=self._lights.get("excluded_scenes", [])): _entities(["scene"]),
        }))

    async def async_step_energy(self, user_input=None):
        errors = {}
        current = self._energy if self._energy is not None else self.config_entry.options.get("energy", {})
        basic_roles = ("home", "grid", "solar", "battery", "battery_soc", "ev")
        if user_input is not None:
            current = {key: value for key, value in current.items() if key not in basic_roles}
            current.update(user_input)
            configure_advanced = current.pop("configure_advanced", False)
            self._energy = current
            if configure_advanced:
                return await self.async_step_energy_advanced()
            try:
                validate_energy(current, {state.entity_id: state for state in self.hass.states.async_all("sensor")})
            except CapabilityError:
                errors["base"] = "invalid_energy"
            else:
                return self._save("energy", current)
        schema = {
            vol.Optional(role, **({"default": current[role]} if current.get(role) else {})): _entities(["sensor"], False)
            for role in basic_roles
        }
        for field, choices, default in (
            ("gridPositive", ["import", "export"], "import"),
            ("batteryPositive", ["charge", "discharge"], "charge"),
        ):
            schema[vol.Required(field, default=current.get(field, default))] = selector.SelectSelector(
                selector.SelectSelectorConfig(options=choices, translation_key=field))
        for role in ("solar", "battery", "ev"):
            schema[vol.Required(f"{role}_absent", default=current.get(f"{role}_absent", False))] = bool
        schema[vol.Optional("configure_advanced", default=False)] = bool
        return self.async_show_form(step_id="energy", data_schema=vol.Schema(schema), errors=errors)

    async def async_step_energy_advanced(self, user_input=None):
        if self._energy is None:
            return await self.async_step_energy()
        errors = {}
        current = self._energy
        if user_input is not None:
            current = {key: value for key, value in current.items() if key not in ("solarToEv", "batteryToEv")}
            current.update(user_input)
            self._energy = current
            try:
                validate_energy(current, {state.entity_id: state for state in self.hass.states.async_all("sensor")})
            except CapabilityError:
                errors["base"] = "invalid_energy"
            else:
                return self._save("energy", current)
        schema = {
            vol.Optional(role, **({"default": current[role]} if current.get(role) else {})): _entities(["sensor"], False)
            for role in ("solarToEv", "batteryToEv")
        }
        for role in ENERGY_ROLES:
            schema[vol.Optional(f"{role}_field", default=current.get(f"{role}_field", ""))] = str
            schema[vol.Optional(f"{role}_unit", default=current.get(f"{role}_unit", ""))] = selector.SelectSelector(
                selector.SelectSelectorConfig(options=["", "%"] if role == "battery_soc" else ["", "W", "kW", "MW"]))
        schema.update({
            vol.Required("deriveHome", default=current.get("deriveHome", False)): bool,
            vol.Required("homeBoundary", default=current.get("homeBoundary", "unknown")): selector.SelectSelector(
                selector.SelectSelectorConfig(options=["unknown", "excludes_battery_charging"], translation_key="homeBoundary")),
            vol.Required("maxAgeMinutes", default=current.get("maxAgeMinutes", 15)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=1440, step=1, mode=selector.NumberSelectorMode.BOX)),
        })
        return self.async_show_form(step_id="energy_advanced", data_schema=vol.Schema(schema), errors=errors)

    async def async_step_security(self, user_input=None):
        if user_input is not None:
            return self._save("security", user_input)
        current = self.config_entry.options.get("security", {})
        return self.async_show_form(step_id="security", data_schema=vol.Schema({
            vol.Optional(role, default=current.get(role, [])): _entities(domains)
            for role, domains in SECURITY_ROLES.items()
        }))

    async def async_step_controls(self, user_input=None):
        candidates = {action: [] for action in CONTROL_ACTIONS}
        for entity_id in sorted(control_sources(self.config_entry.options)):
            state = self.hass.states.get(entity_id)
            if state is None:
                continue
            domain = entity_id.split(".")[0]
            for item in supported_controls(domain, dict(state.attributes)):
                if self.hass.services.has_service(*action_service(item["action"], domain)):
                    candidates[item["action"]].append(entity_id)
        current = self.config_entry.options.get("controls", {})
        errors = {}
        if user_input is not None:
            if (set(user_input) - set(candidates) or any(
                not isinstance(sources, list) or any(source not in candidates[action] for source in sources)
                for action, sources in user_input.items() if action in candidates
            )):
                errors["base"] = "invalid_controls"
            else:
                return self._save("controls", {action: list(dict.fromkeys(sources))
                                               for action, sources in user_input.items() if sources})
        return self.async_show_form(step_id="controls", data_schema=vol.Schema({
            vol.Optional(action, default=[source for source in current.get(action, []) if source in sources]):
                selector.EntitySelector(selector.EntitySelectorConfig(include_entities=sources, multiple=True))
            for action, sources in candidates.items() if sources
        }), errors=errors)

    async def async_step_vehicles(self, user_input=None):
        vehicles = self.config_entry.options.get("vehicles", [])
        if user_input is not None:
            self._vehicle_id = user_input["vehicle"]
            return await self.async_step_vehicle()
        return self.async_show_form(step_id="vehicles", data_schema=vol.Schema({
            vol.Required("vehicle", default="new"): selector.SelectSelector(selector.SelectSelectorConfig(
                options=[{"value": "new", "label": "Add vehicle"}] + [
                    {"value": vehicle["id"], "label": vehicle["label"]} for vehicle in vehicles
                ])),
        }))

    async def async_step_vehicle(self, user_input=None):
        vehicles = list(self.config_entry.options.get("vehicles", []))
        current = next((vehicle for vehicle in vehicles if vehicle["id"] == self._vehicle_id), {})
        errors = {}
        if user_input is not None:
            user_input = dict(user_input)
            picture = user_input.get("picture", current.get("picture", ""))
            pictures = user_input.get("pictures", current.get("pictures", []))
            if not user_input.get("remove", False):
                try:
                    for path in vehicle_pictures({"picture": picture, "pictures": pictures}):
                        await self.hass.async_add_executor_job(
                            read_vehicle_image, Path(self.hass.config.path("www")), path)
                except (VehicleImageError, CapabilityError):
                    errors["picture"] = "invalid_vehicle_image"
            if errors:
                current = {**current, "label": user_input.get("label", ""), "picture": picture, "pictures": pictures,
                           "sources": {**current.get("sources", {}), **{
                               key: value for key, value in user_input.items() if key in VEHICLE_ROLES}}}
            else:
                vehicles = [vehicle for vehicle in vehicles if vehicle["id"] != self._vehicle_id]
                if not user_input.pop("remove", False):
                    picture = user_input.pop("picture", current.get("picture", ""))
                    pictures = user_input.pop("pictures", current.get("pictures", []))
                    vehicles.append({
                        **current, "id": current.get("id", secrets.token_hex(8)),
                        "label": user_input.pop("label"), "picture": picture, "pictures": pictures,
                        "sources": {**current.get("sources", {}), **user_input},
                    })
                return self._save("vehicles", vehicles)
        schema = {vol.Required("label", default=current.get("label", "")): str}
        schema[vol.Optional("picture", default=current.get("picture", ""))] = str
        schema[vol.Optional("pictures", default=current.get("pictures", []))] = selector.TextSelector(
            selector.TextSelectorConfig(multiple=True))
        schema.update({
            vol.Optional(role, default=current.get("sources", {}).get(role, [])): _entities(domains)
            for role, domains in VEHICLE_ROLES.items()
        })
        schema[vol.Required("remove", default=False)] = bool
        return self.async_show_form(step_id="vehicle", data_schema=vol.Schema(schema), errors=errors)

    async def async_step_pair(self, user_input=None):
        runtime = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        if runtime is None:
            return self.async_abort(reason="not_loaded")
        if user_input is not None:
            return self.async_create_entry(title="", data=dict(self.config_entry.options))
        if self._pair_code is None:
            self._pair_code = runtime.create_pairing_code()
        return self.async_show_form(step_id="pair", data_schema=vol.Schema({}),
                                    description_placeholders={"code": self._pair_code})

    async def async_step_revoke(self, user_input=None):
        if user_input is not None:
            options = dict(self.config_entry.options)
            options.pop("pairing", None)
            runtime = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
            if runtime:
                runtime.pair_code_hash = None
            return self.async_create_entry(title="", data=options)
        return self.async_show_form(step_id="revoke", data_schema=vol.Schema({}))
