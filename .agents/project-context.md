---
context_version: 1.1.0
synced_commit: "UNVERSIONED"
synced_at: "2026-12-26T21:42:00+05:30"
---

# Project Context: oplus-ota-database

- **Public repo:** `CodexofLost/oplus-ota-database` — metadata & permanent official Oplus `downloadCheck`/manual URLs only (zero binaries).
- **Web UI:** GitHub Pages serves `docs/index.html` + compact `docs/data/{all,devices}.json` (`docs/.nojekyll`). `index/models.csv` holds the tiny 1-row-per-device GitHub-searchable summary.
- **Companion repo:** private `CodexofLost/oplus-ota-extractor` pulls archived URLs from this repo via `--from-db` / `target_version`.
- **Catalog overrides:** `catalog/manual_devices.json` is merged with highest priority by `scripts/sync_catalog.py` (explicit `regions` never widened; bypasses 2021+ heuristic filter).
- **Scripts:**
  - `scripts/sync_catalog.py` — fetches `OTA-Pulse`, `KHwang9883/MobileModels`, and `androidtrackers/certified-android-devices`, overlays `catalog/manual_devices.json`, writes `catalog/devices.json`.
  - `scripts/add_device.py` — validates brand/model/scope/regions/`product_names`, persists to `catalog/manual_devices.json`, updates `catalog/devices.json`, refreshes indexes offline.
  - `scripts/query_ota.py` — `OTA-Pulse` v6.1.0 `update/v3` client (stdlib + `cryptography`).
  - `scripts/watch_otas.py` — `fast`, `discover`, `merge-shards`, `backfill-ds`, `record`, `reindex`, and `lookup` modes; writes `history/`, `state.json`, `index/models.csv`, `docs/data/{all,devices}.json`, and `README.md` stats.
  - `scripts/test_db.py` — offline unit tests.
- **Workflows:** `add-device.yml`, `sync-catalog.yml`, `watch-otas.yml`, `discover-sharded.yml`, `validate.yml` (`paths:`-scoped so data pushes rebuild GitHub Pages without re-running CI lint).
- **Concurrency:** single `oplus-ota-db-writer` group serializes all commits to `main` (all writers use `ref: main` + `git pull --rebase`).
