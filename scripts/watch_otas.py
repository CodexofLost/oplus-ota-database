#!/usr/bin/env python3
"""Two-speed OTA link history watcher for CodexofLost/oplus-ota-database.

Modes:
- ``fast``        Daily check: sends 1 update/v3 request per active (model, region)
                  using cached last_ota_version + winning mode/product_name.
- ``discover``    Sharded discovery: runs full multi-letter x 4-mode matrix on
                  pending or stale checked_empty pairs only (polite concurrency).
- ``backfill-ds`` Seeds historical builds from roms.danielspringer.at/api/ota.php
                  for supported models without duplicates.
- ``merge-shards`` Merges partial shard output JSON files from parallel CI jobs.
- ``record``      Appends a single externally-discovered OTA JSON record (used by
                  oplus-ota-extractor when OTA_DB_TOKEN is configured).
- ``reindex``     Regenerates ``index/models.csv``, ``docs/data/all.json``,
                  ``docs/data/devices.json``, and ``README.md`` stats offline.
- ``lookup``      Prints matching historical records from local history/ JSON files.

Every mode preserves permanent ``downloadCheck`` / manual URLs only — never
downloads firmware binaries.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import query_ota as qo  # noqa: E402

DS_API = "https://roms.danielspringer.at/api/ota.php?model={model}"
EOL_DAYS = 365
RECHECK_EMPTY_DAYS = 30
MAX_FAST_WORKERS = 6
MAX_DISCOVER_WORKERS = 6


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(ts: str) -> float:
    if not ts:
        return 0.0
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


def append_history_record(
    history_root: Path,
    *,
    brand: str,
    model: str,
    market_name: str,
    region: str,
    record: dict[str, Any],
    source: str,
) -> bool:
    """Append one OTA build to ``history/<brand>/<model>.json`` if not already present.

    Deduplication key: ``(region, ota_version)`` (or ``(region, url)`` if missing).
    Returns ``True`` when a new record was added.
    """
    brand_dir = history_root / brand.lower()
    path = brand_dir / f"{model.upper()}.json"
    doc = load_json(
        path,
        {"brand": brand.lower(), "model": model.upper(), "market_name": market_name, "builds": []},
    )
    if market_name and (not doc.get("market_name") or doc["market_name"].upper() == model.upper()):
        doc["market_name"] = market_name

    ota_ver = str(record.get("ota_version") or "").strip()
    url = str(record.get("manual_url") or record.get("url") or "").strip()
    if not url:
        return False
    reg = region.strip().upper()
    existing_keys = {
        (b.get("region", "").upper(), b.get("ota_version") or b.get("url", ""))
        for b in doc["builds"]
    }
    key = (reg, ota_ver or url)
    if key in existing_keys:
        return False

    doc["builds"].append(
        {
            "region": reg,
            "version_name": str(record.get("version_name") or ""),
            "ota_version": ota_ver,
            "android_version": str(record.get("android_version") or ""),
            "os_version": str(record.get("os_version") or ""),
            "security_patch": str(record.get("security_patch") or ""),
            "size_bytes": int(record.get("size_bytes") or 0),
            "md5": str(record.get("md5") or ""),
            "matched_mode": str(record.get("matched_mode") or ""),
            "source": source,
            "first_seen_utc": _utc_now(),
            "url": url,
        }
    )
    doc["builds"].sort(
        key=lambda b: (b.get("region", ""), b.get("ota_version", ""), b.get("version_name", "")),
        reverse=True,
    )
    save_json(path, doc)
    return True


def regenerate_indexes(root: Path) -> dict[str, int]:
    """Rebuild compact searchable indexes and ``README.md`` live stats block.

    Emits:
    - ``index/models.csv``      1 row per device with archived links (stays tiny
                                and always searchable in GitHub's CSV viewer).
    - ``docs/data/all.json``    Compact array-of-arrays payload for GitHub Pages
                                (gzip-served; scales smoothly to 50,000+ rows).
    - ``docs/data/devices.json`` Compact array-of-arrays catalog listing all
                                tracked devices, regions, sources, and build count.
    """
    history_root = root / "history"
    rows: list[list[Any]] = []
    model_rows: list[list[Any]] = []
    build_count_by_model: dict[str, int] = {}
    models_with_history = 0
    by_brand: dict[str, int] = {}

    if history_root.is_dir():
        for p in sorted(history_root.rglob("*.json")):
            doc = load_json(p, {})
            builds = doc.get("builds") or []
            if not builds:
                continue
            models_with_history += 1
            brand = doc.get("brand", p.parent.name)
            model = doc.get("model", p.stem)
            market_name = doc.get("market_name", "")
            by_brand[brand] = by_brand.get(brand, 0) + len(builds)
            build_count_by_model[model.upper()] = len(builds)

            newest = max(
                builds,
                key=lambda b: (
                    str(b.get("security_patch") or ""),
                    str(b.get("ota_version") or ""),
                    str(b.get("version_name") or ""),
                ),
            )
            model_rows.append(
                [
                    brand,
                    model,
                    market_name,
                    len(builds),
                    newest.get("version_name", ""),
                    newest.get("ota_version", ""),
                    newest.get("region", ""),
                    newest.get("security_patch", ""),
                    f"history/{brand}/{model}.json",
                ]
            )

            for b in builds:
                rows.append(
                    [
                        brand,
                        model,
                        market_name,
                        b.get("region", ""),
                        b.get("version_name", ""),
                        b.get("ota_version", ""),
                        b.get("android_version", ""),
                        b.get("os_version", ""),
                        b.get("security_patch", ""),
                        b.get("size_bytes", 0),
                        b.get("source", ""),
                        b.get("first_seen_utc", ""),
                        b.get("url", ""),
                    ]
                )

    rows.sort(key=lambda r: (r[0], r[1], r[3], r[5]), reverse=False)
    model_rows.sort(key=lambda r: (r[0], r[1]))

    index_dir = root / "index"
    index_dir.mkdir(parents=True, exist_ok=True)
    models_csv_path = index_dir / "models.csv"
    with models_csv_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "brand", "model", "market_name", "build_count",
                "latest_version", "latest_ota_version", "latest_region",
                "last_patch", "json_path",
            ]
        )
        w.writerows(model_rows)

    updated_utc = _utc_now()
    cat = load_json(root / "catalog" / "devices.json", {})
    docs_data_dir = root / "docs" / "data"
    docs_data_dir.mkdir(parents=True, exist_ok=True)

    all_payload = {
        "updated_utc": updated_utc,
        "total_devices": int(cat.get("total_devices", 0)),
        "models_with_history": models_with_history,
        "total_builds": len(rows),
        "by_brand": dict(sorted(by_brand.items())),
        "cols": [
            "brand", "model", "market_name", "region", "version_name",
            "ota_version", "android_version", "os_version", "security_patch",
            "size_bytes", "source", "first_seen_utc", "url",
        ],
        "rows": rows,
    }
    (docs_data_dir / "all.json").write_text(
        json.dumps(all_payload, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )

    device_rows = [
        [
            d.get("brand", ""),
            d.get("model", ""),
            d.get("market_name", ""),
            d.get("scope", ""),
            d.get("regions", []),
            d.get("sources", []),
            build_count_by_model.get(str(d.get("model", "")).upper(), 0),
        ]
        for d in (cat.get("devices") or [])
    ]
    devices_payload = {
        "updated_utc": updated_utc,
        "total_devices": len(device_rows),
        "counts_by_brand": cat.get("counts_by_brand", {}),
        "cols": ["brand", "model", "market_name", "scope", "regions", "sources", "build_count"],
        "rows": device_rows,
    }
    (docs_data_dir / "devices.json").write_text(
        json.dumps(devices_payload, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )

    stats = {
        "models_with_history": models_with_history,
        "total_builds": len(rows),
        "by_brand": dict(sorted(by_brand.items())),
        "updated_utc": updated_utc,
    }
    _update_readme_stats(root / "README.md", root / "catalog" / "devices.json", stats)
    return stats


def _update_readme_stats(readme_p: Path, catalog_p: Path, stats: dict[str, Any]) -> None:
    if not readme_p.is_file():
        return
    cat = load_json(catalog_p, {})
    block = "\n".join(
        [
            "<!-- STATS:START -->",
            f"- **Updated (UTC):** `{stats['updated_utc']}`",
            f"- **Tracked Phone Models (~2021–2026):** `{cat.get('total_devices', 0)}` ({cat.get('counts_by_brand', {})})",
            f"- **Models with Archived Links:** `{stats['models_with_history']}`",
            f"- **Total Archived OTA Links:** `{stats['total_builds']}` ({stats['by_brand']})",
            "<!-- STATS:END -->",
        ]
    )
    txt = readme_p.read_text(encoding="utf-8")
    start_tag, end_tag = "<!-- STATS:START -->", "<!-- STATS:END -->"
    if start_tag in txt and end_tag in txt:
        pre = txt.split(start_tag, 1)[0]
        post = txt.split(end_tag, 1)[1]
        readme_p.write_text(pre + block + post, encoding="utf-8")


def parse_ds_releases(raw_json: str) -> list[dict[str, Any]]:
    """Parse ``roms.danielspringer.at/api/ota.php`` JSON response."""
    data = json.loads(raw_json)
    out: list[dict[str, Any]] = []
    for rel in data.get("releases") or []:
        if not isinstance(rel, dict):
            continue
        url = str(rel.get("source_url") or "").strip()
        if not url:
            continue
        out.append(
            {
                "region": str(rel.get("region") or "GLO").strip().upper(),
                "version_name": str(rel.get("version") or ""),
                "ota_version": str(rel.get("ota_version") or ""),
                "android_version": "",
                "os_version": "",
                "security_patch": str(rel.get("security_patch") or ""),
                "size_bytes": int(rel.get("size") or 0),
                "md5": str(rel.get("md5") or ""),
                "matched_mode": "danielspringer",
                "manual_url": url,
            }
        )
    return out


def _pair_key(model: str, region: str) -> str:
    return f"{model.upper()}:{region.upper()}"


def _filter_devices(devices: list[dict[str, Any]], brand: str, models_csv: str) -> list[dict[str, Any]]:
    wanted_models = {x.strip().upper() for x in models_csv.split(",") if x.strip()}
    out = []
    for d in devices:
        if brand != "all" and d.get("brand") != brand:
            continue
        if wanted_models and d.get("model", "").upper() not in wanted_models:
            continue
        out.append(d)
    return out


def run_fast(root: Path, brand: str, models_csv: str, max_workers: int) -> tuple[int, list[str]]:
    cat = load_json(root / "catalog" / "devices.json", {"devices": []})
    state_p = root / "state.json"
    state: dict[str, dict[str, Any]] = load_json(state_p, {})
    now_ts = time.time()
    dev_map = {d["model"].upper(): d for d in _filter_devices(cat.get("devices", []), brand, models_csv)}

    jobs: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []
    for pk, st in state.items():
        if st.get("status") != "active" or not st.get("last_ota_version"):
            continue
        model, region = pk.split(":", 1)
        dev = dev_map.get(model)
        if not dev:
            continue
        if st.get("eol") and (now_ts - _parse_utc(st.get("last_checked_utc", ""))) < 30 * 86400:
            continue
        jobs.append((model, region, dev, st))

    print(f"[fast] checking {len(jobs)} active pair(s)...", flush=True)
    new_hits: list[str] = []
    done_cnt = 0

    def _check(item: tuple[str, str, dict[str, Any], dict[str, Any]]) -> tuple[str, str, list[dict[str, Any]]]:
        model, region, _dev, st = item
        chain: list[dict[str, Any]] = []
        seen: set[str] = set()
        cur_ota = str(st["last_ota_version"])
        rui = 6
        for _hop in range(5):
            if not cur_ota or cur_ota in seen:
                break
            seen.add(cur_ota)
            hit = qo.query_single(
                model_field=st["product_name"],
                ota_version=cur_ota,
                server_key=st["server_key"],
                nvid=st["nv_id"],
                req_mode=st.get("matched_mode", "manual"),
                rui_version=rui,
                timeout_sec=12,
            )
            if not hit:
                break
            chain.append(hit)
            nxt = str(hit.get("ota_version") or "").strip()
            if not nxt or nxt in seen:
                break
            cur_ota = nxt
            if "17" in str(hit.get("android_version") or ""):
                rui = 7
        return model, region, chain

    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        for fut in as_completed([pool.submit(_check, j) for j in jobs]):
            model, region, hits = fut.result()
            done_cnt += 1
            if done_cnt % 25 == 0 or done_cnt == len(jobs) or hits:
                status_str = (
                    f"NEW ({len(hits)}) -> {hits[-1].get('version_name') or hits[-1].get('ota_version')}"
                    if hits
                    else "unchanged"
                )
                print(f"  [fast {done_cnt}/{len(jobs)}] {model} ({region}): {status_str}", flush=True)
            pk = _pair_key(model, region)
            st = state[pk]
            st["last_checked_utc"] = _utc_now()
            if hits:
                dev = dev_map[model]
                for hit in hits:
                    added = append_history_record(
                        root / "history",
                        brand=dev["brand"],
                        model=model,
                        market_name=dev.get("market_name", ""),
                        region=region,
                        record=hit,
                        source="update-v3:fast",
                    )
                    if hit.get("ota_version"):
                        st["last_ota_version"] = hit["ota_version"]
                    if added:
                        new_hits.append(f"{model} ({region}) -> {hit.get('version_name') or hit.get('ota_version')}")
                st["last_hit_utc"] = _utc_now()
                st["eol"] = False
            else:
                last_hit = _parse_utc(st.get("last_hit_utc", ""))
                if last_hit and (now_ts - last_hit) > EOL_DAYS * 86400:
                    st["eol"] = True

    save_json(state_p, state)
    return len(new_hits), new_hits


def run_discover(
    root: Path,
    brand: str,
    models_csv: str,
    shard: str,
    max_pairs: int,
    max_workers: int,
    shard_out: str,
) -> tuple[int, list[dict[str, Any]]]:
    cat = load_json(root / "catalog" / "devices.json", {"devices": []})
    state_p = root / "state.json"
    state: dict[str, dict[str, Any]] = load_json(state_p, {})
    now_ts = time.time()
    devices = _filter_devices(cat.get("devices", []), brand, models_csv)

    candidates: list[tuple[dict[str, Any], str]] = []
    for d in devices:
        model = d["model"].upper()
        for region in d.get("regions", []):
            pk = _pair_key(model, region)
            st = state.get(pk)
            if st and st.get("status") == "active":
                continue
            if st and st.get("status") == "checked_empty":
                age = now_ts - _parse_utc(st.get("last_checked_utc", ""))
                if age < RECHECK_EMPTY_DAYS * 86400:
                    continue
            candidates.append((d, region))

    shard_idx, shard_total = 0, 1
    if "/" in shard:
        a, b = shard.split("/", 1)
        shard_idx, shard_total = int(a), int(b)
    selected = [c for i, c in enumerate(candidates) if i % shard_total == shard_idx]
    if max_pairs > 0:
        selected = selected[:max_pairs]

    print(f"[discover shard {shard_idx}/{shard_total}] scanning {len(selected)} of {len(candidates)} pending pair(s)...", flush=True)
    events: list[dict[str, Any]] = []
    new_count = 0

    for idx, (d, region) in enumerate(selected, 1):
        model = d["model"].upper()
        pname_override = (d.get("product_names") or {}).get(region, "")
        try:
            hits = qo.scan_ota(
                model=model,
                region=region,
                product_name=pname_override,
                ota_group="auto",
                req_mode="auto",
                max_workers=max_workers,
                timeout_sec=12,
            )
        except Exception as exc:
            print(f"  [{idx}/{len(selected)}] {model} ({region}) -> ERROR: {exc}", flush=True)
            continue

        if hits:
            best = hits[0]
            print(
                f"  [{idx}/{len(selected)}] {model} ({region}) -> {len(hits)} hit(s) "
                f"(latest: {best.get('version_name') or best.get('ota_version')})",
                flush=True,
            )
            nv_id, server_key = qo.REGIONS.get(region.upper(), ("NV1B", "IN"))
            ev = {
                "pair_key": _pair_key(model, region),
                "brand": d["brand"],
                "model": model,
                "market_name": d.get("market_name", ""),
                "region": region,
                "status": "active",
                "nv_id": nv_id,
                "server_key": server_key,
                "product_name": best.get("matched_product_name", pname_override or model),
                "matched_mode": best.get("matched_mode", "manual"),
                "last_ota_version": best.get("ota_version", ""),
                "hits": hits,
            }
            new_count += len(hits)
        else:
            print(f"  [{idx}/{len(selected)}] {model} ({region}) -> empty", flush=True)
            ev = {
                "pair_key": _pair_key(model, region),
                "brand": d["brand"],
                "model": model,
                "market_name": d.get("market_name", ""),
                "region": region,
                "status": "checked_empty",
                "hits": [],
            }
        events.append(ev)

    if shard_out:
        save_json(Path(shard_out), {"events": events})
    else:
        _apply_events(root, events)
    return new_count, events


def _apply_events(root: Path, events: list[dict[str, Any]]) -> int:
    state_p = root / "state.json"
    state: dict[str, dict[str, Any]] = load_json(state_p, {})
    added_total = 0
    for ev in events:
        pk = ev["pair_key"]
        if ev["status"] == "active":
            for h in ev.get("hits", []):
                if append_history_record(
                    root / "history",
                    brand=ev["brand"],
                    model=ev["model"],
                    market_name=ev.get("market_name", ""),
                    region=ev["region"],
                    record=h,
                    source="update-v3:discover",
                ):
                    added_total += 1
            state[pk] = {
                "status": "active",
                "nv_id": ev["nv_id"],
                "server_key": ev["server_key"],
                "product_name": ev["product_name"],
                "matched_mode": ev["matched_mode"],
                "last_ota_version": ev["last_ota_version"],
                "last_checked_utc": _utc_now(),
                "last_hit_utc": _utc_now(),
                "eol": False,
            }
        else:
            state[pk] = {
                "status": "checked_empty",
                "last_checked_utc": _utc_now(),
            }
    save_json(state_p, state)
    return added_total


def run_merge_shards(root: Path, shards_dir: Path) -> int:
    all_events: list[dict[str, Any]] = []
    for p in sorted(shards_dir.rglob("*.json")):
        doc = load_json(p, {})
        all_events.extend(doc.get("events") or [])
    added = _apply_events(root, all_events)
    print(f"[merge-shards] merged {len(all_events)} event(s), added {added} new build(s)")
    return added


def run_backfill_ds(root: Path, brand: str, models_csv: str, max_models: int) -> int:
    cat = load_json(root / "catalog" / "devices.json", {"devices": []})
    devices = _filter_devices(cat.get("devices", []), brand, models_csv)
    if max_models > 0:
        devices = devices[:max_models]
    added_total = 0
    for idx, d in enumerate(devices, 1):
        model = d["model"].upper()
        try:
            req = urllib.request.Request(
                DS_API.format(model=model),
                headers={"User-Agent": "oplus-ota-database/1.0"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            rels = parse_ds_releases(raw)
        except Exception as exc:
            print(f"  [backfill-ds {idx}/{len(devices)}] {model} -> ERROR: {exc}", flush=True)
            continue
        model_added = 0
        for rel in rels:
            if append_history_record(
                root / "history",
                brand=d["brand"],
                model=model,
                market_name=d.get("market_name", ""),
                region=rel["region"],
                record=rel,
                source="danielspringer",
            ):
                model_added += 1
        if model_added or idx % 20 == 0 or idx == len(devices):
            print(f"  [backfill-ds {idx}/{len(devices)}] {model}: +{model_added} build(s)", flush=True)
        added_total += model_added
        time.sleep(0.2)
    return added_total


def run_lookup(root: Path, model: str, region: str, version: str) -> int:
    model_u = model.strip().upper()
    hits = []
    for p in sorted((root / "history").rglob(f"{model_u}.json")):
        doc = load_json(p, {})
        for b in doc.get("builds") or []:
            if region and b.get("region", "").upper() != region.strip().upper():
                continue
            if version:
                v_l = version.strip().lower()
                if v_l not in b.get("version_name", "").lower() and v_l not in b.get("ota_version", "").lower():
                    continue
            hits.append({**b, "brand": doc.get("brand"), "model": doc.get("model"), "market_name": doc.get("market_name")})
    if not hits:
        print(f"No archived builds found for {model_u} (region={region or 'any'}, version={version or 'any'}).", file=sys.stderr)
        return 2
    print(json.dumps(hits, indent=2, ensure_ascii=False))
    return 0


def _write_summary(title: str, lines: list[str]) -> None:
    summary = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if not summary:
        return
    with Path(summary).open("a", encoding="utf-8") as fh:
        fh.write(f"## {title}\n")
        for ln in lines:
            fh.write(f"- {ln}\n")
        fh.write("\n")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Maintain permanent OPPO/realme/OnePlus OTA link database.")
    p.add_argument("--root", default=".", help="Repository root containing catalog/, history/, state.json")
    p.add_argument("--mode", required=True, choices=("fast", "discover", "backfill-ds", "merge-shards", "record", "reindex", "lookup"))
    p.add_argument("--brand", default="all", choices=("all", "realme", "oppo", "oneplus"))
    p.add_argument("--models", default="", help="Optional comma-separated model filter (e.g. RMX3844,RMX5210)")
    p.add_argument("--shard", default="0/1", help="Shard spec I/N for discover mode")
    p.add_argument("--max-pairs", type=int, default=0, help="Limit pairs scanned in discover mode")
    p.add_argument("--max-models", type=int, default=0, help="Limit models checked in backfill-ds mode")
    p.add_argument("--workers", type=int, default=0, help="Worker thread count override")
    p.add_argument("--shard-out", default="", help="Write discover events to this JSON instead of mutating state")
    p.add_argument("--shards-dir", default="", help="Directory of shard JSONs for merge-shards")
    p.add_argument("--record-json", default="", help="Path to single record JSON for record mode")
    p.add_argument("--region", default="")
    p.add_argument("--version", default="")
    args = p.parse_args(argv)

    root = Path(args.root).resolve()
    if args.mode == "lookup":
        if not args.models:
            print("ERROR: --models <MODEL> is required for lookup mode", file=sys.stderr)
            return 1
        return run_lookup(root, args.models.split(",")[0], args.region, args.version)

    if args.mode == "fast":
        cnt, hits = run_fast(root, args.brand, args.models, args.workers or MAX_FAST_WORKERS)
        stats = regenerate_indexes(root)
        _write_summary("OTA Fast Watch", [f"New links: `{cnt}`", f"Total archived: `{stats['total_builds']}`"] + hits[:20])
        print(f"New links: {cnt} | Total archived: {stats['total_builds']}")
        return 0

    if args.mode == "discover":
        cnt, _events = run_discover(
            root, args.brand, args.models, args.shard, args.max_pairs, args.workers or MAX_DISCOVER_WORKERS, args.shard_out
        )
        if not args.shard_out:
            stats = regenerate_indexes(root)
            _write_summary("OTA Discovery", [f"Shard `{args.shard}` hits: `{cnt}`", f"Total archived: `{stats['total_builds']}`"])
        return 0

    if args.mode == "merge-shards":
        if not args.shards_dir:
            print("ERROR: --shards-dir is required", file=sys.stderr)
            return 1
        added = run_merge_shards(root, Path(args.shards_dir))
        stats = regenerate_indexes(root)
        _write_summary("OTA Discovery Merge", [f"New links added: `{added}`", f"Total archived: `{stats['total_builds']}`"])
        return 0

    if args.mode == "backfill-ds":
        added = run_backfill_ds(root, args.brand, args.models, args.max_models)
        stats = regenerate_indexes(root)
        _write_summary("danielspringer.at Backfill", [f"New links added: `{added}`", f"Total archived: `{stats['total_builds']}`"])
        print(f"Backfill added: {added} | Total archived: {stats['total_builds']}")
        return 0

    if args.mode == "reindex":
        stats = regenerate_indexes(root)
        print(f"Reindexed: {stats['models_with_history']} model(s), {stats['total_builds']} build(s)")
        return 0

    if args.mode == "record":
        rec = load_json(Path(args.record_json), {})
        added = append_history_record(
            root / "history",
            brand=rec.get("brand", "realme"),
            model=rec.get("model", ""),
            market_name=rec.get("market_name", ""),
            region=rec.get("region", "IN"),
            record=rec,
            source=rec.get("source", "extractor"),
        )
        regenerate_indexes(root)
        print(f"Recorded (added={added})")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
