# oplus-ota-database

Public, metadata-only catalog and permanent official OTA link database for **OPPO, realme, and OnePlus** phones (~2021–2026) across **China (`CN`) + all 19 international regions** (`IN`, `EU`, `GLO`, `SG`, `ID`, `MY`, `TH`, `VN`, `PH`, `TW`, `LK`, `MEA`, `SA`, `TR`, `RU`, `LATAM`, `BR`, `KZ`, `OCA`).

> **Zero firmware binaries are hosted here.** Only device metadata and permanent official Oplus `downloadCheck` / `gauss-componentotamanual` URLs.

## Live Stats
<!-- STATS:START -->
- **Updated (UTC):** `2026-12-26T14:45:56Z`
- **Tracked Phone Models (~2021–2026):** `641` ({'oneplus': 118, 'oppo': 273, 'realme': 250})
- **Models with Archived Links:** `93`
- **Total Archived OTA Links:** `1212` ({'oneplus': 663, 'oppo': 449, 'realme': 100})
<!-- STATS:END -->

## Upstream Device Sources (fetched directly, no forks)
- [`RemuruSama/OTA-Pulse`](https://github.com/RemuruSama/OTA-Pulse) — exact `productName`, regions, and `firmwareGroups` (realme & OnePlus)
- [`KHwang9883/MobileModels`](https://github.com/KHwang9883/MobileModels) — Global + CN phone lists across all 3 brands
- [`androidtrackers/certified-android-devices`](https://github.com/androidtrackers/certified-android-devices) — daily Google Play certified models
- [`roms.danielspringer.at`](https://roms.danielspringer.at/) — initial historical backfill for supported models

## Repository Layout
- `catalog/devices.json` — deduplicated ~2021–2026 phone catalog
- `history/<brand>/<model>.json` — append-only permanent OTA links per device
- `history_index.csv` — flat searchable index across all devices & regions
- `state.json` — cached active pairs (`last_ota_version`, winning `mode`/`product_name`) + `checked_empty` cooldowns

## Quick Lookup
```bash
python3 scripts/watch_otas.py --mode lookup --models RMX5210 --region IN
python3 scripts/watch_otas.py --mode lookup --models RMX3844 --version 16.0.5
```

## Workflows
- `sync-catalog.yml` (weekly Sunday) — pulls newly launched devices from upstream repos
- `discover-sharded.yml` (weekly Monday, 4 shards) — discovers active `(model, region)` feeds safely with rate-limit guards
- `watch-otas.yml` (daily) — 1-request-per-active-pair check appending every new build forever
- `validate.yml` — compile, unit tests, and YAML lint
