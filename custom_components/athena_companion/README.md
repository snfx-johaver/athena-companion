# ATHENA Companion

Optional Home Assistant UI-data integration, independent of HA MCP/OpenClaw.
Add **ATHENA Companion** in Devices & services, then configure its Options.
Installation exposes nothing. Select sources using native entity/area selectors;
configure each vehicle separately. Vehicle location is an explicit tracker selection.
Removing or disabling the entry stops Companion access, not MCP access.

## Install

Download the source ZIP from the standalone
[ATHENA Companion repository](https://github.com/snfx-johaver/athena-companion).
Copy only `custom_components/athena_companion` into your Home Assistant
configuration's `custom_components` directory. Restart Home Assistant to discover
the integration, then add **ATHENA Companion** in **Settings -> Devices & services**.
No YAML configuration or changes to other integrations are needed.

Open **Configure -> Lights and scenes**, choose rooms/areas or light groups, and
save. Matching scenes are automatic by default when saving this screen. Lighting
controls are off by default. **Customize scenes** is optional: it lets you hide
matches or retain additional manually selected scenes without a long scene picker
in the normal setup path.

Configure other categories only if you need them. Each saves independently.
**Energy and power** asks for common readings first; enable **Advanced measurements
and settings** only for attribute paths, unit overrides, dedicated EV flows,
calculated home power or freshness settings. Existing advanced settings are kept
when saving the simpler form. Blank readings mean unknown, not zero.

## Connection

Configure -> Connect or reconnect ATHENA creates a random, single-use 10-minute code. Enter it in the
authenticated ATHENA administration page. Successful pairing rotates the previous
Companion credential; HA stores only its SHA-256 hash. Configure -> Disconnect invalidates
the app connection immediately. Pending pairing codes do not survive restart.
Treat pairing codes and app tokens as secrets. Use HTTPS across untrusted networks.

Versioned HTTP endpoints under `/api/athena_companion/v1`:

* `POST /pair`: `{code, client_name:"ATHENA"}`.
* `GET /snapshot`: Companion bearer credential required.
* `POST /actions`: `{capabilityId, action, parameters, expectedRevision}`.
* `DELETE /pair`: revoke the authenticated connection; returns `{version:1,success:true}`.

All responses are JSON and marked `no-store`. No HA bearer credential is issued.
Capabilities and area/vehicle identifiers are opaque HMAC IDs. Source entity IDs,
entity-picture URLs, alarm codes and credentials are not projected.
Pairing is limited to five attempts/minute and lighting to 30 actions/minute.

## Exposure and controls

Area exposure includes the area's lights (using entity or device area assignments);
group exposure includes nested members. Automatic scenes require a nonempty set
of verified light targets entirely within those selected lights. Group targets
are expanded recursively. Scene targets come from HA's `entity_id` metadata or
Hue v2's cached typed light actions. Other scene providers without target metadata
are not guessed by name or area; they can be displayed via Additional scenes but
cannot be activated until their targets can be verified.

Scenes are linked to each selected light/group whose resolved lights contain all
their targets. Mixed-domain, cyclic, missing and malformed target groups fail
closed. **Scenes to hide** takes precedence over automatic and manual selections.
Relationships use `memberIds`, `sceneIds` and `targetIds`; labels never establish
associations. Newly matching scenes follow changes to HA areas, groups and targets
without manual remapping.

Existing installations retain their saved scenes, source selections, connection
and control setting. Automatic inclusion does not silently expand an old saved
configuration: open Lights and scenes and save with automatic matching enabled
to opt in. Disable it for manual-only behavior; saved manual scenes are kept.

Lighting controls must be enabled explicitly. Device capabilities bound brightness,
RGB and Kelvin controls. Scenes are controllable only when every target is an
exposed light. There is no generic service proxy, unlock/disarm, vehicle control,
camera transport, planner or agent execution path. Capabilities are re-resolved
for every action and exposure revisions must match.

Energy sources are explicitly assigned measured roles. Only W/kW/MW and battery
state-of-charge % are accepted; optional dotted attribute paths and unit overrides
are native form fields. Power readings preserve the selected source's units and
signs; `gridPositive`, `batteryPositive`, `deriveHome` and `homeBoundary` describe
normalization/derivation for ATHENA. No home-load boundary is inferred. EV and
dedicated EV routes must never be subtracted from or added to home load.
Unknown sources remain unknown; only explicitly uninstalled equipment is absent.
Energy freshness uses `last_updated` (15 minutes by default, configurable), with
future timestamps over 60 seconds rejected. Unchanged lights are not stale merely
because they have not changed recently.

Security coverage counts selected sources and recursively selected group members,
not every possible entry point. Missing members make coverage incomplete.
Alarm disarmed never means the property is secure.

## Vehicle pictures

Configure an optional **Vehicle picture** for each vehicle in Configure -> Vehicles.
Use a `/local/...` path to an existing PNG, JPEG, WebP or GIF under Home Assistant's
`www` directory, for example `/local/vehicles/car.png`. The form verifies the file
before saving. Leave the field empty to remove it; readings and other vehicle
settings are preserved. No provider `entity_picture` URLs are forwarded.

Only regular, nonlinked files inside the resolved `www` directory are accepted.
External URLs, traversal, encoded paths, query strings, fragments and tokens are
rejected. Files are limited to 5 MiB and 25 million pixels and verified as raster
images rather than trusted by extension. **Files in `www` may also be publicly
accessible through Home Assistant's `/local` route**; do not put sensitive images
there. The Companion image endpoint itself always requires its paired credential.

A configured picture adds one `vehicle.image` capability with opaque `id`,
`attributes.vehicleId`, `attributes.vehicleLabel`, `attributes.role: "image"`,
`state: null`, `unit: null` and `controls: []`, listed in `groups.vehicles`.
`available: true` means a picture is configured, not that disk contents are
continuously checked. No raw image path or URL appears in the snapshot.
The stable image capability ID is scoped to the vehicle; changing/removing its
picture changes the snapshot revision. Vehicles remain entirely read-only.

Fetch bytes with
`GET /api/athena_companion/v1/vehicle-images/{capability_id}?revision={snapshot_revision}`
and the same `Authorization: Bearer ...` credential as snapshots. Responses have
verified `image/png`, `image/jpeg`, `image/webp` or `image/gif` MIME types,
`Cache-Control: private, no-store` and `X-Content-Type-Options: nosniff`.
Authorization, current vehicle-image exposure and revision are checked again
after the file read; reconnecting or editing exposure during I/O cannot release
bytes from the old configuration.

Errors use the usual JSON envelope: 401 unauthorized, 409 missing/stale revision
(or a file changed during reading), 403 unknown/non-image capability, 404 missing
file, 400 unsafe path, 413 too large, 415 invalid/unsupported raster, or 503
unreadable file/integration not configured. Clients should refresh snapshots on
409 and must not treat a failed image request as vehicle telemetry failure.

## Update and rollback

Back up the installed component directory before replacing it with a new version.
Restart Home Assistant after changing component code. Native UI options apply
immediately without restart. Do not edit `.storage` directly.
To roll back access, revoke or disable/remove the Companion entry first. Removing
this component after the entry is removed leaves all other integrations intact.
Restore the previous component directory and restart to roll back the code.

## Development

Install the test dependencies with `python -m pip install -r requirements-test.txt`, then run
`python -m unittest discover -s scripts -p test_athena_companion.py`.
These focused tests execute the real projection, policy, protocol and options
definitions with Home Assistant boundary doubles; they do not install HA or
replace testing in a real Home Assistant instance.

## License

No open-source license has been granted yet. Public visibility alone does not
grant permission to reuse, modify or redistribute this code.
