---
context_version: 1.0.0
synced_commit: "UNVERSIONED"
synced_at: "2026-12-26T19:40:00+05:30"
---

# Project Context: oplus-ota-database

- **Public repo:** `CodexofLost/oplus-ota-database` — metadata & permanent official Oplus `downloadCheck`/manual URLs only (zero binaries).
- **Companion repo:** private `CodexofLost/oplus-ota-extractor` pulls archived URLs from this repo via `--from-db` / `target_version`.
- **Scripts:**
  - `scripts/sync_catalog.py` — fetches `OTA-Pulse`, `KHwang9883/MobileModels`, and `androidtrackers/certified-android-devices`, filters 2021+ phones only, expands global models to 19 regions + CN models to `CN`, writes `catalog/devices.json`.
  - `scripts/query_ota.py` — `OTA-Pulse` v6.1.0 `update/v3` client (stdlib + `cryptography`).
  - `scripts/watch_otas.py` — `fast`, `discover`, `merge-shards`, `backfill-ds`, `record`, and `lookup` modes.
  - `scripts/test_db.py` — offline unit tests.
- **Workflows:** `sync-catalog.yml`, `watch-otas.yml`, `discover-sharded.yml`, `validate.yml`.
- **Concurrency:** single `oplus-ota-db-writer` group serializes all commits to `main`.
