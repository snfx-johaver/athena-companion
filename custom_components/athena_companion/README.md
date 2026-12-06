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
Pairing is limited to five attempts/minute, controls to 30 actions/minute, and
history reads to 10 requests/minute.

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
exposed light. Security and vehicle controls have separate per-source,
per-action opt-in under **Configure -> Device controls**. Only directly mapped
sources are eligible; recursive group members do not inherit permission.
Existing installations gain no controls automatically. Clear a selection to
revoke it. Removing a source, changing exposure, revoking pairing, unavailable
sources, unsupported features or absent native services block execution.
Capabilities are re-resolved for every action and exposure revisions must match.
Pairing is checked again after reading an action request body.

The existing device commands are parameterless. Detailed vehicle-card number
and select sources additionally expose bounded `set_value` and `select_option`
descriptors only when each source and action is explicitly enabled.

| Kind | Eligible source domain | Semantic actions |
| --- | --- | --- |
| `security.lock` / `vehicle.lock_state` | `lock` | `lock`, `unlock` |
| `security.alarm` | `alarm_control_panel` | `arm_home`, `arm_away`, `arm_night`, `arm_vacation`, `arm_custom_bypass`, `disarm` |
| `security.camera_privacy` | `switch`, `input_boolean` | `turn_on`, `turn_off` |
| `vehicle.charging` | `switch` | `turn_on`, `turn_off` |
| `vehicle.climate` | `switch`, `climate` | `turn_on`, `turn_off` |
| `vehicle.command` | `button` | `press` |
| `vehicle.number` | `number` | `set_value` |
| `vehicle.select` | `select` | `select_option` |
| `vehicle.switch` | `switch` | `turn_on`, `turn_off` |

Alarm arm modes require the matching native supported-feature bit. Disarm is
available only when `code_format` explicitly reports no code; arm actions require
that same code-free declaration or `code_arm_required: false`. Missing code
metadata fails closed. Companion does not store, request, forward or bypass
alarm codes. Required-code actions must be performed through Home Assistant.
Climate turn-on/off requires its native TURN_ON/TURN_OFF feature respectively.
Scene and button timestamps can be unknown before their first activation without
making the source unavailable; their `observedAt` remains the source timestamp.
Native switch direction is literal: Companion never guesses whether on means
privacy enabled or disabled, charging started or stopped.

Arm/disarm maps internally to HA's fixed `alarm_arm_*` / `alarm_disarm` services;
other command names map to the same-named service on the selected domain.
No generic service proxy, raw entity target, arbitrary parameters, camera stream,
planner or agent execution path is exposed. A named vehicle button is an explicit
command; informational vehicle groups do not become commands.

Number limits and step and select choices are read from the live entity; actions
are rejected if those values change or the requested value is not permitted.
Mapping a window-heating setting switch does not enable the separate
window-heating operation, and mapping climate, charging or heating sources does
not itself authorize provider-specific service commands.

## Detailed vehicle card

Select **Configure detailed vehicle card** when saving a vehicle, then explicitly
enable the profile and map each reading, lock, switch, number, select, tracker or
button. Each field is optional. Profile mappings are distinct from the existing
general vehicle mappings and do not change existing selections. Choose
**Device controls** separately to allow the exact mapped sources and actions.
The flash-lights and vehicle-refresh fields are buttons, not switches.
The separately selected **Climatisation entity** card slot is read-only, even
when the same entity has independently enabled generic climate controls.

For the listed native Audi actions, explicitly select a mapped, available Audi
source associated with the desired device and select each action independently.
Companion checks the registered service and its live schema and sends only fixed,
allowlisted parameters. A separate **Allow refresh of all Audi accounts** option
authorizes the integration-wide cloud refresh, not a vehicle-only refresh.
Neither action nor cloud permission is enabled by default. Per-vehicle feature
introspection is not available for these services: Home Assistant may reject an
unsupported request, and service acceptance does not confirm a physical effect.

Profile capabilities use `attributes.cardProfile: "vehicle_card_v1"` and the
configured semantic `cardSlot`; neither entity IDs nor service targets are
published. The vehicle location field may separately enable **Share recorded
location history**. This reveals up to 12 hours of recorded coordinates to paired
ATHENA and requires Home Assistant recorder to be running and to record the
selected tracker. Recording history may be incomplete due to retention or
configuration; an empty history is not replaced with the current position.
The recorder's last state at the start of the window is included when available;
an earlier recorded timestamp is represented at the window start. If no usable
recorded positions exist, the history endpoint reports unavailable rather than
substituting current location. Sparse retained samples do not prove complete coverage.

`GET /api/athena_companion/v1/vehicle-history/{capability_id}?revision=...`
requires the paired credential and current snapshot revision. The response is
`{version, capabilityId, revision, from, to, samples, zone}`; timestamps are
RFC3339, samples contain `{observedAt, latitude, longitude}`, and at most 300
are returned in chronological order. Excluded recording or unavailable recorder
returns an error. Permission and exposure are rechecked after the recorder read.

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
not every possible entry point. `coverage.security.scope` is `mapped_sources`;
`complete` means all mapped sources and their verified members are available,
not whole-property security. Optional unmapped categories do not make configured,
complete sources partial. `coverage.security.roles` provides
`{configured, scope, total, available, complete}` for each role; unconfigured
roles remain unknown (`configured: false`, `complete: false`).
Each security capability's `attributes.coverage` has the same fields, with total
and available counting unique recursively mapped leaves. Group and per-role
totals count exposed capabilities, including containers. Missing, restored,
unavailable, malformed, cyclic or unsupported members make coverage incomplete.
Smoke/water/motion binary detection states are forwarded literally (on/off).
Alarm disarmed never means the property is secure.

## Vehicle pictures

Optionally select a Home Assistant `image` entity under **Dynamic vehicle image
entity**. Its native image-entity API supplies the first picture; static pictures
follow it. In the detailed card profile, the dynamic picture is always slot 0
and static pictures start at slot 1, even if the dynamic picture is not selected.
Legacy vehicles without the profile retain their existing static picture order.
The selected entity is never exposed by ID or URL and the client
cannot choose URLs. The entity's timestamp is used as the image `observedAt`;
missing, restored or invalid timestamps make it unavailable. A changed image
state during retrieval returns a conflict. State timestamps indicate HA's image
update, not independent proof that its underlying bytes changed. Native image
providers control how they obtain images; Companion validates returned bytes as
a bounded raster before serving them. Static selections remain compatible.

Configure an optional **First vehicle picture** and **Additional vehicle pictures**
for each vehicle in Configure -> Vehicles (at most eight total).
Use a `/local/...` path to an existing PNG, JPEG, WebP or GIF under Home Assistant's
`www` directory, for example `/local/vehicles/car.png`. The form verifies the file
before saving. Additional pictures are separate native text-list entries in
swipe order. Clear the relevant field/list to remove pictures; readings and
other vehicle settings are preserved. No provider `entity_picture` URLs are forwarded.

Only regular, nonlinked files inside the resolved `www` directory are accepted.
External URLs, traversal, encoded paths, query strings, fragments and tokens are
rejected. Files are limited to 5 MiB and 25 million pixels and verified as raster
images rather than trusted by extension. **Files in `www` may also be publicly
accessible through Home Assistant's `/local` route**; do not put sensitive images
there. The Companion image endpoint itself always requires its paired credential.

A configured picture adds its own `vehicle.image` capability with opaque `id`,
`attributes.vehicleId`, `attributes.vehicleLabel`, `attributes.role: "image"`,
`attributes.pictureIndex` (zero-based configured order), `state: null`,
`unit: null` and `controls: []`, listed in `groups.vehicles`.
`available: true` means a picture is configured, not that disk contents are
continuously checked. No raw image path or URL appears in the snapshot.
The legacy first image ID remains scoped to the vehicle. Additional image IDs
are scoped to the vehicle and selected path, without exposing that path; reordering
preserves their IDs and changes `pictureIndex`. Duplicate paths are exposed once.
Changing/removing/reordering pictures changes the snapshot revision.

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
