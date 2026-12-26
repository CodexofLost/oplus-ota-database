#!/usr/bin/env python3
"""Merge OPPO, realme, and OnePlus phone catalogs (~2021–2026, Global/IN + CN).

Upstream sources (fetched directly via HTTPS raw URLs — no forks needed):
1. RemuruSama/OTA-Pulse      -> devices/{realme,oneplus,oppo}.json
2. KHwang9883/MobileModels   -> brands/{oppo_global_en,oppo_cn,oneplus_en,realme_global_en,realme_cn}.md
3. androidtrackers/certified-android-devices -> by_brand.json

Filters out TV sticks, watches (OWW*/OPWW*/W*), tablets/pads (RMP*/OPD*),
and pre-2021 model ranges (CPH1xxx, RMX1xxx, RMX2xxx).

Writes ``catalog/devices.json`` with normalized entries:
  {
    "brand": "realme" | "oppo" | "oneplus",
    "model": "RMX3844",
    "market_name": "realme P1 Pro 5G",
    "scope": "global" | "cn" | "both",
    "regions": ["IN", "EU", ...],
    "product_names": {"IN": "RMX3844IN", ...},
    "default_letters": ["F", "C", "A", "H", "J"],
    "sources": ["ota-pulse", "mobilemodels", "certified"]
  }
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

OTA_PULSE_URLS: dict[str, str] = {
    "realme": "https://raw.githubusercontent.com/RemuruSama/OTA-Pulse/main/devices/realme.json",
    "oneplus": "https://raw.githubusercontent.com/RemuruSama/OTA-Pulse/main/devices/oneplus.json",
    "oppo": "https://raw.githubusercontent.com/RemuruSama/OTA-Pulse/main/devices/oppo.json",
}

MOBILE_MODELS_URLS: list[tuple[str, str, str]] = [
    ("oppo", "global", "https://raw.githubusercontent.com/KHwang9883/MobileModels/master/brands/oppo_global_en.md"),
    ("oppo", "cn", "https://raw.githubusercontent.com/KHwang9883/MobileModels/master/brands/oppo_cn.md"),
    ("oneplus", "both", "https://raw.githubusercontent.com/KHwang9883/MobileModels/master/brands/oneplus_en.md"),
    ("realme", "global", "https://raw.githubusercontent.com/KHwang9883/MobileModels/master/brands/realme_global_en.md"),
    ("realme", "cn", "https://raw.githubusercontent.com/KHwang9883/MobileModels/master/brands/realme_cn.md"),
]

CERTIFIED_URL = "https://raw.githubusercontent.com/androidtrackers/certified-android-devices/master/by_brand.json"

# All 19 international regions supported by OTA-Pulse RegionData.kt
GLOBAL_REGIONS: tuple[str, ...] = (
    "IN", "EU", "GLO", "SG", "ID", "MY", "TH", "VN", "PH",
    "TW", "LK", "MEA", "SA", "TR", "RU", "LATAM", "BR", "KZ", "OCA",
)
DEFAULT_LETTERS: tuple[str, ...] = ("F", "C", "A", "H", "J")

_MM_LINE_RE = re.compile(r"^((?:`[A-Z0-9_-]+`\s*)+):\s*(.+?)\s*$")
_MM_CODE_RE = re.compile(r"`([A-Z0-9_-]+)`")
_NOISE_NAME_RE = re.compile(
    r"\b(watch|band|pad|tablet|tv|stick|buds|earphone|air\s*glass|router|speaker|power\s*bank)\b",
    re.IGNORECASE,
)
_EXCLUDED_MODEL_RE = re.compile(r"^(?:OWW|OPWW|OPWE|OPD|RMP|W\d|OPG\d|SOG\d|SCG\d|A\d{3}OP|A\d{3}RM)")
_CPH_RE = re.compile(r"^CPH(\d{4})$")
_RMX_RE = re.compile(r"^RMX(\d{4})$")
_ONEPLUS_PHONE_RE = re.compile(r"^(?:LE2\d{3}|MT2\d{3}|NE2\d{3}|DN2\d{3}|KB2\d{3}|DE2\d{3}|IV2\d{3}|GN2\d{3})$")
# Modern CN 5G/flagship OPPO/OnePlus/realme codes (~2021-2026)
_CN_P_CODE_RE = re.compile(r"^P(?:D|E|F|G|H|J|K|L|M|N)[A-Z0-9]{2}\d{2}$")
_CN_MODERN_P_RE = re.compile(r"^P(?:F|G|H|J|K|L|M|N)[A-Z0-9]{2}\d{2}$")
_CERT_BRAND_MAP = {"oppo": "oppo", "oneplus": "oneplus", "realme": "realme"}


def _fetch_text(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "oplus-ota-database/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def is_phone_model_2021_plus(model: str, market_name: str = "") -> bool:
    """Return True if ``model`` looks like a 2021+ OPPO/realme/OnePlus phone."""
    m = (model or "").strip().upper()
    if not m or len(m) < 5 or len(m) > 10:
        return False
    if _EXCLUDED_MODEL_RE.match(m):
        return False
    if market_name and _NOISE_NAME_RE.search(market_name):
        return False

    cph = _CPH_RE.match(m)
    if cph:
        return int(cph.group(1)) >= 2200
    rmx = _RMX_RE.match(m)
    if rmx:
        return int(rmx.group(1)) >= 3000
    if _ONEPLUS_PHONE_RE.match(m):
        return True
    if _CN_MODERN_P_RE.match(m):
        return True
    return False


def _infer_scope_from_entry(model: str, name: str, file_scope: str) -> str:
    if file_scope == "cn":
        return "cn"
    if file_scope == "global":
        return "global"
    name_l = name.lower()
    if "china" in name_l or _CN_P_CODE_RE.match(model):
        return "cn"
    return "global"


def _normalize_brand(model: str, fallback: str) -> str:
    m = model.upper()
    if m.startswith("RMX"):
        return "realme"
    return fallback


def parse_ota_pulse_json(brand: str, raw_json: str) -> list[dict[str, Any]]:
    """Parse one OTA-Pulse ``devices/<brand>.json`` payload."""
    data = json.loads(raw_json)
    items = data if isinstance(data, list) else data.get("devices", [])
    out: list[dict[str, Any]] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        variants = entry.get("variants") or []
        by_model: dict[str, dict[str, Any]] = {}
        for v in variants:
            if not isinstance(v, dict):
                continue
            model = str(v.get("productModel") or v.get("model") or "").strip().upper()
            if not is_phone_model_2021_plus(model, name):
                continue
            region = str(v.get("displayName") or v.get("region") or "").strip().upper()
            if region == "GL":
                region = "GLO"
            if region == "GENSHIN IMPACT":
                region = "CN"
            pname = str(v.get("productName") or "").strip()
            rec = by_model.setdefault(
                model,
                {
                    "brand": _normalize_brand(model, brand),
                    "model": model,
                    "market_name": name,
                    "regions": set(),
                    "product_names": {},
                    "scope": "cn" if region == "CN" else "global",
                    "sources": {"ota-pulse"},
                },
            )
            if region:
                rec["regions"].add(region)
                if pname:
                    rec["product_names"][region] = pname
                if region == "CN" and len(rec["regions"]) > 1:
                    rec["scope"] = "both"
                elif region != "CN" and rec["scope"] == "cn":
                    rec["scope"] = "both"
        for rec in by_model.values():
            rec["regions"] = sorted(rec["regions"])
            rec["sources"] = sorted(rec["sources"])
            out.append(rec)
    return out


def parse_mobile_models_md(brand: str, file_scope: str, md_text: str) -> list[dict[str, Any]]:
    """Parse ``KHwang9883/MobileModels`` markdown lines (`` `MODEL`: Name ``)."""
    out: list[dict[str, Any]] = []
    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("~") or line.startswith("#") or line.startswith("-"):
            continue
        m = _MM_LINE_RE.match(line)
        if not m:
            continue
        codes_part, name = m.group(1), m.group(2).strip()
        if "(" in name and "kddi" in name.lower():
            continue
        for code in _MM_CODE_RE.findall(codes_part):
            model = code.upper()
            if not is_phone_model_2021_plus(model, name):
                continue
            scope = _infer_scope_from_entry(model, name, file_scope)
            out.append(
                {
                    "brand": _normalize_brand(model, brand),
                    "model": model,
                    "market_name": name,
                    "scope": scope,
                    "regions": ["CN"] if scope == "cn" else [],
                    "product_names": {},
                    "sources": ["mobilemodels"],
                }
            )
    return out


def parse_certified_devices_json(raw_json: str) -> list[dict[str, Any]]:
    """Parse ``androidtrackers/certified-android-devices/by_brand.json``."""
    data = json.loads(raw_json)
    out: list[dict[str, Any]] = []
    for brand_key, entries in data.items():
        norm_brand = _CERT_BRAND_MAP.get(brand_key.lower())
        if not norm_brand or not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            model = str(entry.get("model") or "").strip().upper()
            name = str(entry.get("name") or "").strip()
            if not is_phone_model_2021_plus(model, name):
                continue
            # Certified Play list only contains international/global models
            out.append(
                {
                    "brand": _normalize_brand(model, norm_brand),
                    "model": model,
                    "market_name": name,
                    "scope": "global",
                    "regions": [],
                    "product_names": {},
                    "sources": ["certified"],
                }
            )
    return out


def order_regions(regions: list[str] | set[str]) -> list[str]:
    """Deduplicate and sort regions with priority markets first."""
    priority = {r: i for i, r in enumerate(("IN", "CN", "EU", "GLO", "SG", "ID") + GLOBAL_REGIONS)}
    return sorted({str(r).strip().upper() for r in regions if str(r).strip()}, key=lambda r: (priority.get(r, 999), r))


def load_manual_devices(path: Path | None) -> list[dict[str, Any]]:
    """Load persistent user-managed entries from ``catalog/manual_devices.json``."""
    if path is None or not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return [d for d in data if isinstance(d, dict) and d.get("model")]
    return [d for d in (data.get("devices") or []) if isinstance(d, dict) and d.get("model")]


def _apply_manual_to_device_list(
    devices: list[dict[str, Any]],
    manual_devices: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Overlay manual entries onto a normalized device list with highest priority.

    - Explicit ``regions`` on a manual entry replace (never widen) upstream regions.
    - Explicit ``product_names`` override upstream values per region.
    - Manual entries bypass the 2021+ heuristic filter so new naming schemes work.
    """
    by_model = {d["model"].upper(): dict(d) for d in devices}
    for m in manual_devices:
        model = str(m.get("model") or "").strip().upper()
        if not model:
            continue
        existing = by_model.get(model)
        brand = str(m.get("brand") or (existing or {}).get("brand") or _normalize_brand(model, "oppo")).strip().lower()
        name = str(m.get("market_name") or (existing or {}).get("market_name") or model).strip()
        scope = str(m.get("scope") or (existing or {}).get("scope") or "global").strip().lower()
        if m.get("regions"):
            regions = order_regions(m["regions"])
        elif existing and existing.get("regions"):
            regions = order_regions(existing["regions"])
        elif scope == "cn":
            regions = ["CN"]
        elif scope == "both":
            regions = order_regions(["CN", *GLOBAL_REGIONS])
        else:
            regions = order_regions(list(GLOBAL_REGIONS))

        pnames = dict((existing or {}).get("product_names") or {})
        for rk, rv in (m.get("product_names") or {}).items():
            if rv:
                pnames[str(rk).strip().upper()] = str(rv).strip()

        letters = [str(x).strip().upper() for x in (m.get("default_letters") or (existing or {}).get("default_letters") or DEFAULT_LETTERS) if str(x).strip()]
        sources = sorted(set((existing or {}).get("sources") or []) | {"manual"})

        entry: dict[str, Any] = {
            "brand": brand,
            "model": model,
            "market_name": name,
            "scope": scope,
            "regions": regions,
            "product_names": pnames,
            "default_letters": letters,
            "sources": sources,
        }
        if m.get("notes"):
            entry["notes"] = str(m["notes"]).strip()
        by_model[model] = entry

    return [by_model[k] for k in sorted(by_model)]


def apply_manual_overrides_to_catalog(
    catalog_doc: dict[str, Any],
    manual_devices: list[dict[str, Any]],
) -> dict[str, Any]:
    """Re-apply ``manual_devices`` onto an existing catalog JSON document in place."""
    devices = _apply_manual_to_device_list(catalog_doc.get("devices") or [], manual_devices)
    by_brand: dict[str, int] = {}
    by_scope: dict[str, int] = {}
    for d in devices:
        by_brand[d["brand"]] = by_brand.get(d["brand"], 0) + 1
        by_scope[d["scope"]] = by_scope.get(d["scope"], 0) + 1
    source_stats = dict(catalog_doc.get("source_stats") or {})
    source_stats["manual"] = len(manual_devices)
    return {
        "schema_version": 1,
        "updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "total_devices": len(devices),
        "counts_by_brand": dict(sorted(by_brand.items())),
        "counts_by_scope": dict(sorted(by_scope.items())),
        "source_stats": source_stats,
        "devices": devices,
    }


def merge_entries(
    records: list[dict[str, Any]],
    *,
    expand_all_regions: bool = True,
    manual_devices: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Deduplicate by ``model``, union sources/regions/product_names, and expand regions."""
    merged: dict[str, dict[str, Any]] = {}
    for rec in records:
        model = rec["model"].upper()
        cur = merged.get(model)
        if cur is None:
            merged[model] = {
                "brand": rec["brand"],
                "model": model,
                "market_name": rec.get("market_name", ""),
                "scope": rec.get("scope", "global"),
                "regions": set(rec.get("regions") or []),
                "product_names": dict(rec.get("product_names") or {}),
                "default_letters": list(DEFAULT_LETTERS),
                "sources": set(rec.get("sources") or []),
            }
            continue
        # Prefer richer/non-model market_name (e.g. from OTA-Pulse or MobileModels)
        new_name = str(rec.get("market_name") or "").strip()
        old_name = str(cur.get("market_name") or "").strip()
        if new_name and (not old_name or old_name.upper() == model or ("ota-pulse" in rec.get("sources", []) and "ota-pulse" not in cur["sources"])):
            cur["market_name"] = new_name
        cur["regions"].update(rec.get("regions") or [])
        for rk, rv in (rec.get("product_names") or {}).items():
            cur["product_names"].setdefault(rk, rv)
        cur["sources"].update(rec.get("sources") or [])
        s_old, s_new = cur["scope"], rec.get("scope", "global")
        if s_old != s_new:
            # Don't let Google's Play-certified list alone widen CN-only phones to 19 global regions.
            if s_old == "cn" and rec.get("sources") == ["certified"]:
                pass
            elif s_new == "cn" and cur["sources"] == {"certified"}:
                cur["scope"] = "cn"
            else:
                cur["scope"] = "both"

    final: list[dict[str, Any]] = []
    for model in sorted(merged):
        cur = merged[model]
        scope = cur["scope"]
        regions: set[str] = set(cur["regions"])
        if scope == "cn":
            regions.add("CN")
        elif expand_all_regions:
            regions.update(GLOBAL_REGIONS)
            if scope == "both":
                regions.add("CN")
        elif not regions:
            regions.update(("IN", "EU", "GLO", "SG", "ID"))

        ordered_regions = order_regions(regions)
        final.append(
            {
                "brand": cur["brand"],
                "model": cur["model"],
                "market_name": cur["market_name"],
                "scope": scope,
                "regions": ordered_regions,
                "product_names": cur["product_names"],
                "default_letters": cur["default_letters"],
                "sources": sorted(cur["sources"]),
            }
        )
    if manual_devices:
        final = _apply_manual_to_device_list(final, manual_devices)
    return final


def build_catalog(*, expand_all_regions: bool = True, manual_path: Path | None = None) -> dict[str, Any]:
    """Fetch all 3 upstream sources, overlay manual devices, and build the catalog."""
    records: list[dict[str, Any]] = []
    source_stats: dict[str, int] = {}

    for brand, url in OTA_PULSE_URLS.items():
        try:
            recs = parse_ota_pulse_json(brand, _fetch_text(url))
            records.extend(recs)
            source_stats[f"ota-pulse:{brand}"] = len(recs)
        except Exception as exc:
            print(f"WARN: failed fetching OTA-Pulse {brand}: {exc}", file=sys.stderr)

    for brand, file_scope, url in MOBILE_MODELS_URLS:
        try:
            recs = parse_mobile_models_md(brand, file_scope, _fetch_text(url))
            records.extend(recs)
            source_stats[f"mobilemodels:{brand}:{file_scope}"] = len(recs)
        except Exception as exc:
            print(f"WARN: failed fetching MobileModels {brand} ({file_scope}): {exc}", file=sys.stderr)

    try:
        recs = parse_certified_devices_json(_fetch_text(CERTIFIED_URL))
        records.extend(recs)
        source_stats["certified"] = len(recs)
    except Exception as exc:
        print(f"WARN: failed fetching certified-android-devices: {exc}", file=sys.stderr)

    manual_devices = load_manual_devices(manual_path)
    if manual_devices:
        source_stats["manual"] = len(manual_devices)

    devices = merge_entries(records, expand_all_regions=expand_all_regions, manual_devices=manual_devices)
    by_brand: dict[str, int] = {}
    by_scope: dict[str, int] = {}
    for d in devices:
        by_brand[d["brand"]] = by_brand.get(d["brand"], 0) + 1
        by_scope[d["scope"]] = by_scope.get(d["scope"], 0) + 1

    return {
        "schema_version": 1,
        "updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "total_devices": len(devices),
        "counts_by_brand": dict(sorted(by_brand.items())),
        "counts_by_scope": dict(sorted(by_scope.items())),
        "source_stats": source_stats,
        "devices": devices,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Sync 2021+ OPPO/realme/OnePlus device catalog.")
    p.add_argument("--out", default="catalog/devices.json", help="Output catalog JSON path")
    p.add_argument("--manual", default="catalog/manual_devices.json", help="Persistent manual overrides JSON path")
    p.add_argument("--dry-run", action="store_true", help="Print summary without writing file")
    p.add_argument("--no-expand-regions", action="store_true", help="Only keep explicit OTA-Pulse/default regions")
    args = p.parse_args(argv)

    catalog = build_catalog(expand_all_regions=not args.no_expand_regions, manual_path=Path(args.manual))
    print(f"Total 2021+ phone models: {catalog['total_devices']}")
    print(f"By brand: {catalog['counts_by_brand']}")
    print(f"By scope: {catalog['counts_by_scope']}")
    print(f"Sources:  {catalog['source_stats']}")

    if not args.dry_run:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Wrote {out_p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
