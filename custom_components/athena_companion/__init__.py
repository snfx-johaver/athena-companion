"""ATHENA Companion: explicitly selected UI data, independent of HA MCP."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import logging
import math
from pathlib import Path
import secrets
from time import monotonic

from aiohttp import web
from sqlalchemy.exc import SQLAlchemyError

from homeassistant.components.http import HomeAssistantView
from homeassistant.components.image import async_get_image
from homeassistant.components.recorder import get_instance as recorder_instance, history, is_entity_recorded
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv

from .const import BASE_URL, DOMAIN, VERSION
from .policy import CapabilityError, validate_action
from .snapshot import build_snapshot
from .vehicle_image import VehicleImageError, read_vehicle_image, validate_image

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
_LOGGER = logging.getLogger(__name__)


@dataclass
class CompanionRuntime:
    entry: ConfigEntry
    pair_code_hash: str | None = None
    pair_deadline: float = 0
    pair_attempts: deque = field(default_factory=deque)
    action_attempts: deque = field(default_factory=deque)
    history_attempts: deque = field(default_factory=deque)

    def create_pairing_code(self) -> str:
        code = secrets.token_urlsafe(24)
        self.pair_code_hash = hashlib.sha256(code.encode()).hexdigest()
        self.pair_deadline = monotonic() + 600
        return code


def _limited(attempts: deque, limit: int) -> bool:
    now = monotonic()
    while attempts and attempts[0] < now - 60:
        attempts.popleft()
    if len(attempts) >= limit:
        return True
    attempts.append(now)
    return False


def _response(payload: dict, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })


def _error(code: str, message: str, status: int) -> web.Response:
    return _response({"version": 1, "error": {"code": code, "message": message}}, status)


async def _body(request: web.Request) -> dict:
    if request.content_type != "application/json":
        raise CapabilityError("Expected application/json")
    raw = bytearray()
    async for chunk in request.content.iter_chunked(4096):
        raw.extend(chunk)
        if len(raw) > 16384:
            raise CapabilityError("Request body exceeds limit")
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as err:
        raise CapabilityError("Invalid JSON") from err
    if not isinstance(body, dict):
        raise CapabilityError("Expected a JSON object")
    return body


class CompanionView(HomeAssistantView):
    requires_auth = False

    def __init__(self, hass: HomeAssistant, resource: str) -> None:
        self.hass = hass
        self.url = f"{BASE_URL}/{resource}"
        self.name = f"api:{DOMAIN}:{resource}"
        self.resource = resource

    def runtime(self) -> CompanionRuntime | None:
        return next(iter(self.hass.data.get(DOMAIN, {}).values()), None)

    def authorized(self, request: web.Request, runtime: CompanionRuntime) -> bool:
        auth = request.headers.get("Authorization", "")
        stored = runtime.entry.options.get("pairing", {}).get("token_hash", "")
        if not stored or not auth.startswith("Bearer ") or len(auth) > 256:
            return False
        return hmac.compare_digest(hashlib.sha256(auth[7:].encode()).hexdigest(), stored)

    async def get(self, request: web.Request) -> web.Response:
        if self.resource != "snapshot":
            return _error("not_found", "Unknown operation", 404)
        runtime = self.runtime()
        if runtime is None:
            return _error("not_configured", "Companion is not configured", 503)
        if not self.authorized(request, runtime):
            return _error("unauthorized", "Invalid Companion credential", 401)
        snapshot, _ = build_snapshot(self.hass, runtime.entry)
        return _response(snapshot)

    async def post(self, request: web.Request) -> web.Response:
        runtime = self.runtime()
        if runtime is None:
            return _error("not_configured", "Companion is not configured", 503)
        if self.resource == "pair":
            return await self.pair(request, runtime)
        if self.resource != "actions":
            return _error("not_found", "Unknown operation", 404)
        if not self.authorized(request, runtime):
            return _error("unauthorized", "Invalid Companion credential", 401)
        if _limited(runtime.action_attempts, 30):
            return _error("rate_limited", "Too many control requests", 429)
        try:
            body = await _body(request)
            if self.runtime() is not runtime or not self.authorized(request, runtime):
                return _error("unauthorized", "Companion connection changed", 401)
            if set(body) != {"capabilityId", "action", "parameters", "expectedRevision"}:
                raise CapabilityError("Unexpected or missing action fields")
            snapshot, dispatch = build_snapshot(self.hass, runtime.entry)
            if body["expectedRevision"] != snapshot["revision"]:
                return _error("revision_conflict", "Refresh capabilities before controlling", 409)
            if not isinstance(body["capabilityId"], str) or not isinstance(body["action"], str):
                raise CapabilityError("Invalid capability or action")
            target = dispatch.get(body["capabilityId"])
            if target is None:
                return _error("not_exposed", "Capability is not exposed", 403)
            if not target["available"]:
                return _error("unavailable", "Selected source is unavailable", 503)
            if "native_commands" in target:
                if body["parameters"] != {} or body["action"] not in target["native_commands"]:
                    raise CapabilityError("This capability does not expose that action or parameters")
                service, parameters = target["native_commands"][body["action"]]
                await self.hass.services.async_call("audiconnect", service, parameters, blocking=True)
                return _response({"version": 1, "success": True, "capabilityId": body["capabilityId"],
                                  "action": body["action"], "revision": snapshot["revision"]})
            domain, service, parameters = validate_action(
                body["action"], body["parameters"], target["controls"], (target["entity_id"] or "").split(".")[0])
            if target["entity_id"].split(".")[0] != domain:
                raise CapabilityError("Capability domain mismatch")
            await self.hass.services.async_call(domain, service,
                {"entity_id": target["entity_id"], **parameters}, blocking=True)
            return _response({"version": 1, "success": True, "capabilityId": body["capabilityId"],
                              "action": body["action"], "revision": snapshot["revision"]})
        except CapabilityError as err:
            return _error("invalid_action", str(err), 400)
        except (HomeAssistantError, TimeoutError):
            _LOGGER.warning("ATHENA Companion control failed", exc_info=True)
            return _error("control_failed", "Home Assistant could not complete the selected action", 503)

    async def pair(self, request: web.Request, runtime: CompanionRuntime) -> web.Response:
        if _limited(runtime.pair_attempts, 5):
            return _error("rate_limited", "Too many pairing attempts", 429)
        try:
            body = await _body(request)
            if set(body) != {"code", "client_name"} or not isinstance(body["code"], str):
                raise CapabilityError("A pairing code and client name are required")
            if not isinstance(body["client_name"], str) or not 1 <= len(body["client_name"]) <= 64:
                raise CapabilityError("Invalid client name")
        except CapabilityError as err:
            return _error("invalid_request", str(err), 400)
        if (
            runtime.pair_code_hash is None or monotonic() > runtime.pair_deadline
            or not hmac.compare_digest(hashlib.sha256(body["code"].encode()).hexdigest(), runtime.pair_code_hash)
        ):
            return _error("invalid_pairing", "Pairing code is invalid or expired", 401)
        runtime.pair_code_hash = None
        token = secrets.token_urlsafe(48)
        connection_id = secrets.token_hex(16)
        options = dict(runtime.entry.options)
        options["pairing"] = {
            "token_hash": hashlib.sha256(token.encode()).hexdigest(),
            "connection_id": connection_id, "client_name": body["client_name"],
        }
        self.hass.config_entries.async_update_entry(runtime.entry, options=options)
        return _response({"version": 1, "token": token, "connection_id": connection_id, "companionVersion": VERSION})

    async def delete(self, request: web.Request) -> web.Response:
        runtime = self.runtime()
        if self.resource != "pair" or runtime is None:
            return _error("not_found", "Unknown connection", 404)
        if not self.authorized(request, runtime):
            return _error("unauthorized", "Invalid Companion credential", 401)
        options = dict(runtime.entry.options)
        options.pop("pairing", None)
        self.hass.config_entries.async_update_entry(runtime.entry, options=options)
        runtime.pair_code_hash = None
        return _response({"version": 1, "success": True})


class VehicleImageView(CompanionView):
    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(hass, "vehicle-images")
        self.url = f"{BASE_URL}/vehicle-images/{{capability_id}}"

    async def get(self, request: web.Request, capability_id: str) -> web.Response:
        runtime = self.runtime()
        if runtime is None:
            return _error("not_configured", "Companion is not configured", 503)
        if not self.authorized(request, runtime):
            return _error("unauthorized", "Invalid Companion credential", 401)
        expected = request.query.get("revision")
        snapshot, dispatch = build_snapshot(self.hass, runtime.entry)
        if expected != snapshot["revision"]:
            return _error("revision_conflict", "Refresh capabilities before reading images", 409)
        target = dispatch.get(capability_id)
        if target is None or not ({"picture", "image_entity"} & target.keys()) or capability_id not in snapshot["groups"]["vehicles"]:
            return _error("not_exposed", "Vehicle image is not exposed", 403)
        if not target["available"]:
            return _error("unavailable", "Selected image is unavailable", 503)
        try:
            if "image_entity" in target:
                image = await async_get_image(self.hass, target["image_entity"])
                data, media = await self.hass.async_add_executor_job(validate_image, image.content)
            else:
                data, media = await self.hass.async_add_executor_job(
                    read_vehicle_image, Path(self.hass.config.path("www")), target["picture"])
        except VehicleImageError as err:
            return _error(err.code, str(err), err.status)
        except (HomeAssistantError, TimeoutError):
            _LOGGER.warning("ATHENA Companion image retrieval failed", exc_info=True)
            return _error("image_unavailable", "Selected image cannot be read", 503)
        if self.runtime() is not runtime or not self.authorized(request, runtime):
            return _error("unauthorized", "Companion connection changed", 401)
        current, current_dispatch = build_snapshot(self.hass, runtime.entry)
        if current["revision"] != expected:
            return _error("revision_conflict", "Refresh capabilities before reading images", 409)
        if current_dispatch.get(capability_id) != target:
            return _error("revision_conflict", "Vehicle image changed during reading", 409)
        return web.Response(body=data, content_type=media, headers={
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        })


class VehicleHistoryView(CompanionView):
    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(hass, "vehicle-history")
        self.url = f"{BASE_URL}/vehicle-history/{{capability_id}}"

    async def get(self, request: web.Request, capability_id: str) -> web.Response:
        runtime = self.runtime()
        if runtime is None:
            return _error("not_configured", "Companion is not configured", 503)
        if not self.authorized(request, runtime):
            return _error("unauthorized", "Invalid Companion credential", 401)
        if _limited(runtime.history_attempts, 10):
            return _error("rate_limited", "Too many history requests", 429)
        expected = request.query.get("revision")
        snapshot, dispatch = build_snapshot(self.hass, runtime.entry)
        if expected != snapshot["revision"]:
            return _error("revision_conflict", "Refresh capabilities before reading history", 409)
        target = dispatch.get(capability_id)
        if not target or not target.get("history_enabled") or capability_id not in snapshot["groups"]["vehicles"]:
            return _error("not_exposed", "Vehicle location history is not exposed", 403)
        if not target["available"]:
            return _error("unavailable", "Selected location is unavailable", 503)
        if "recorder" not in self.hass.config.components:
            return _error("history_unavailable", "Home Assistant recorder is unavailable", 503)
        if not is_entity_recorded(self.hass, target["entity_id"]):
            return _error("history_unavailable", "Selected location is excluded from recording", 503)
        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=12)
        try:
            result = await recorder_instance(self.hass).async_add_executor_job(
                history.get_significant_states, self.hass, start, end, [target["entity_id"]],
                None, True, False, False, False)
        except (HomeAssistantError, SQLAlchemyError):
            _LOGGER.warning("ATHENA Companion history retrieval failed", exc_info=True)
            return _error("history_unavailable", "Home Assistant history is unavailable", 503)
        if self.runtime() is not runtime or not self.authorized(request, runtime):
            return _error("unauthorized", "Companion connection changed", 401)
        current, current_dispatch = build_snapshot(self.hass, runtime.entry)
        if current["revision"] != expected or current_dispatch.get(capability_id) != target:
            return _error("revision_conflict", "Refresh capabilities before reading history", 409)
        events = []
        for item in result.get(target["entity_id"], []):
            timestamp = item.last_updated
            if not isinstance(timestamp, datetime) or timestamp.tzinfo is None or timestamp.utcoffset() is None:
                continue
            timestamp = timestamp.astimezone(timezone.utc)
            if timestamp <= end:
                events.append((timestamp, item))
        events.sort(key=lambda event: event[0])
        before = [event for event in events if event[0] < start]
        events = [event for event in events if event[0] >= start]
        if before and (not events or events[0][0] > start):
            events.insert(0, (start, before[-1][1]))
        samples = []
        for timestamp, item in events:
            if item.state in {"unknown", "unavailable"} or item.attributes.get("restored"):
                continue
            lat, lon = item.attributes.get("latitude"), item.attributes.get("longitude")
            if (isinstance(lat, bool) or isinstance(lon, bool) or not isinstance(lat, (int, float))
                    or not isinstance(lon, (int, float)) or not -90 <= lat <= 90 or not -180 <= lon <= 180
                    or not math.isfinite(lat) or not math.isfinite(lon)):
                continue
            samples.append({"observedAt": timestamp.isoformat(), "latitude": lat, "longitude": lon})
        if not samples:
            return _error("history_unavailable", "No recorded location history is available", 503)
        if len(samples) > 300:
            samples = [samples[round(index * (len(samples) - 1) / 299)] for index in range(300)]
        state = self.hass.states.get(target["entity_id"])
        zone = state.state if state and state.state not in {"not_home", "unknown", "unavailable"} else None
        return _response({"version": 1, "capabilityId": capability_id, "revision": expected,
                          "from": start.isoformat(), "to": end.isoformat(), "samples": samples, "zone": zone})


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    hass.data.setdefault(DOMAIN, {})
    for resource in ("pair", "snapshot", "actions"):
        hass.http.register_view(CompanionView(hass, resource))
    hass.http.register_view(VehicleImageView(hass))
    hass.http.register_view(VehicleHistoryView(hass))
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = CompanionRuntime(entry)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return True
