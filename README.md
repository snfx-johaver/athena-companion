# ATHENA Companion

A custom Home Assistant integration that shares selected dashboard data with
ATHENA through a separate, revocable connection.

Choose rooms or light groups and matching scenes are linked automatically from
verified Home Assistant targets, not guessed names. Lighting controls are opt-in;
scenes outside your selected lights cannot be activated. Home overview, energy,
vehicles, security and environment data are optional. Security and vehicle
commands require separate, explicit per-source selection in **Device controls**;
other categories remain read-only.

## Installation

1. Download this repository's source ZIP.
2. Copy `custom_components/athena_companion` into your Home Assistant
   configuration's `custom_components` directory.
3. Restart Home Assistant, then add **ATHENA Companion** in
   **Settings -> Devices & services**.
4. Open **Configure -> Lights and scenes**, select your rooms or light groups,
   and save. No manual scene mapping is needed.
5. Configure any other categories you need, then select **Connect or reconnect
   ATHENA**. Enter the single-use code into ATHENA's authenticated administration
   page, not into chat.

Installation shares nothing until you choose sources and pair ATHENA. Existing
Home Assistant MCP and other integrations are unaffected. Scenes without verified
target metadata are not included automatically; Hue v2 cached targets and HA scene
entity lists are supported. Existing installations retain manual scene selections;
save the lighting options with automatic matching enabled to opt in.

Vehicles can optionally use a PNG, JPEG, WebP or GIF already stored in Home
Assistant's `www` directory. Choose its `/local/...` path in the vehicle options
(maximum 5 MiB). Companion publishes only an opaque image capability and serves
verified bytes through a paired, revision-checked endpoint, not provider URLs.
Add additional paths in swipe order (at most eight pictures total). Remember
that Home Assistant's own `/local` route may publicly serve files in `www`;
do not store sensitive pictures there. Vehicle commands stay disabled until
you select the exact mapped sources and actions in **Device controls**.
Alternatively, explicitly select a Home Assistant image entity for a dynamic
first picture. Enable and map the detailed vehicle card separately; location
history requires its own opt-in. These options do not enable any controls.

See the [integration guide](custom_components/athena_companion/README.md) for
configuration, target verification, connection/API details and rollback.

## Development

Python 3.13 or later is recommended for the focused checks:

```shell
python -m pip install -r requirements-test.txt
python -m unittest discover -s scripts -p test_athena_companion.py
```

Tests use Home Assistant boundary doubles and do not require a Home Assistant
installation. They do not replace real Home Assistant runtime/UI validation.
GitHub Actions runs build checks on pushes and non-draft pull requests, except
for documentation-only changes. The test workflow runs only when manually
dispatched.

## License

No open-source license has been granted yet. Public visibility alone does not
grant permission to reuse, modify or redistribute this code.
