# oplus-ota-database

Public, metadata-only catalog and permanent official OTA link database for **OPPO, realme, and OnePlus** phones (~2021–2026) across **China (`CN`) + all 19 international regions** (`IN`, `EU`, `GLO`, `SG`, `ID`, `MY`, `TH`, `VN`, `PH`, `TW`, `LK`, `MEA`, `SA`, `TR`, `RU`, `LATAM`, `BR`, `KZ`, `OCA`).

> **Zero firmware binaries are hosted here.** Only device metadata and permanent official Oplus `downloadCheck` / `gauss-componentotamanual` URLs.

## Browse & Search (Fast, Scales to 50,000+ Links)
- **Live Web UI (GitHub Pages):** https://codexoflost.github.io/oplus-ota-database/
  - Instant search by model, device name, version, OTA build, patch, or region
  - Filter by brand/region/source, paginated for mobile speed, 1-click **Copy URL** and **Copy `gh workflow run`** CLI
  - **Tracked Devices** tab lists all catalog devices, possible country versions, and `manual` overrides
- **Compact Model Summary CSV (GitHub-searchable):** [`index/models.csv`](index/models.csv) — 1 row per device
- **Canonical Per-Device JSON:** `history/<brand>/<model>.json`

## Live Stats
<!-- STATS:START -->
- **Updated (UTC):** `2026-12-30T12:14:47Z`
- **Tracked Phone Models (~2021–2026):** `649` ({'oneplus': 125, 'oppo': 273, 'realme': 251})
- **Models with Archived Links:** `110`
- **Total Archived OTA Links:** `1477` ({'oneplus': 714, 'oppo': 627, 'realme': 136})
<!-- STATS:END -->

## Manually Add a Device (with Country Versions)
1. **Via GitHub Actions (recommended):** open [Add Device (Manual)](https://github.com/CodexofLost/oplus-ota-database/actions/workflows/add-device.yml) → **Run workflow**, enter `brand`, `model`, `market_name`, `scope` (`global`/`cn`/`both`), `regions` (`auto`, `all-global`, `priority`, or e.g. `IN,EU,ID,SG`), optional `product_names` (`IN:RMX5090IN,EU:RMX5090EEA`), and toggle `probe_now` to immediately scan those country versions.
2. **Via CLI:**
   ```bash
   python3 scripts/add_device.py --list-regions
   python3 scripts/add_device.py --brand realme --model RMX5090 \
     --market-name "realme GT 7 Pro Racing" --scope global \
     --regions IN,EU,ID,SG --product-names IN:RMX5090IN,EU:RMX5090EEA
   ```
Entries persist in `catalog/manual_devices.json` and always override weekly upstream syncs (explicit `regions` are never widened).

## Upstream Device Sources (fetched directly, no forks)
- [`RemuruSama/OTA-Pulse`](https://github.com/RemuruSama/OTA-Pulse) — exact `productName`, regions, and `firmwareGroups` (realme & OnePlus)
- [`KHwang9883/MobileModels`](https://github.com/KHwang9883/MobileModels) — Global + CN phone lists across all 3 brands
- [`androidtrackers/certified-android-devices`](https://github.com/androidtrackers/certified-android-devices) — daily Google Play certified models
- [`roms.danielspringer.at`](https://roms.danielspringer.at/) — initial historical backfill for supported models

## Repository Layout
- `catalog/devices.json` — consolidated device catalog
- `catalog/manual_devices.json` — persistent manual devices & country overrides (highest merge priority)
- `history/<brand>/<model>.json` — append-only permanent OTA links per device
- `index/models.csv` — 1-row-per-device GitHub-searchable summary CSV
- `docs/index.html` + `docs/data/{all,devices}.json` — GitHub Pages static search UI and compact gzip payloads
- `state.json` — cached active pairs (`last_ota_version`, winning `mode`/`product_name`) + `checked_empty` cooldowns

## Quick Lookup
```bash
python3 scripts/watch_otas.py --mode lookup --models RMX5210 --region IN
python3 scripts/watch_otas.py --mode lookup --models RMX3844 --version 16.0.5
```

## Workflows
- `add-device.yml` (manual dispatch) — add/update a device with exact country versions and optional immediate probe
- `sync-catalog.yml` (weekly Sunday) — pulls newly launched devices while preserving `catalog/manual_devices.json`
- `discover-sharded.yml` (weekly Monday, 4 shards) — discovers active `(model, region)` feeds safely with rate-limit guards
- `watch-otas.yml` (daily) — 1-request-per-active-pair check appending every new build forever
- `validate.yml` — compile, unit tests, and YAML lint (scoped via `paths:`)
