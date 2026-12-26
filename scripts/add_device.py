#!/usr/bin/env python3
"""Manually add or update a device in CodexofLost/oplus-ota-database.

Writes the device entry to ``catalog/manual_devices.json`` (which survives
weekly upstream syncs with highest priority), immediately merges it into
``catalog/devices.json``, validates every region code against
``query_ota.REGIONS``, prints all resolved possible country variants
(``region -> productName [NVxx / server]``), and refreshes compact web indexes.

Examples:
  # List all valid region codes and suffix conventions
  python3 scripts/add_device.py --list-regions

  # Add a global device with explicit country versions
  python3 scripts/add_device.py --brand realme --model RMX5090 \
    --market-name "realme GT 7 Pro Racing" --scope global \
    --regions IN,EU,ID,SG --product-names IN:RMX5090IN,EU:RMX5090EEA

  # Add a CN-only device
  python3 scripts/add_device.py --brand oppo --model PKZ110 \
    --market-name "OPPO Find X9" --scope cn --regions CN
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import query_ota as qo  # noqa: E402
import sync_catalog as sc  # noqa: E402
import watch_otas as wo  # noqa: E402

VALID_BRANDS = ("realme", "oppo", "oneplus")
VALID_SCOPES = ("global", "cn", "both")
PRIORITY_REGIONS: tuple[str, ...] = ("IN", "EU", "GLO", "SG", "ID", "MY", "TH", "VN", "PH")
_MODEL_RE = re.compile(r"^[A-Z0-9]{4,12}$")
_LETTER_OK_RE = re.compile(r"^[A-Z]$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_region(code: str) -> str:
    r = code.strip().upper()
    if r == "GL":
        r = "GLO"
    if r not in qo.REGIONS:
        valid = ", ".join(sorted(k for k in qo.REGIONS if k != "GL"))
        raise ValueError(f"Unknown region code '{code}'. Valid codes: {valid}")
    return r


def parse_regions_spec(spec: str, scope: str) -> list[str]:
    """Parse ``auto``, ``all-global``, ``priority``, or comma-separated region codes."""
    raw = (spec or "auto").strip()
    low = raw.lower()
    if low in ("", "auto"):
        if scope == "cn":
            return ["CN"]
        if scope == "both":
            return sc.order_regions(["CN", *sc.GLOBAL_REGIONS])
        return sc.order_regions(list(sc.GLOBAL_REGIONS))
    if low == "all-global":
        regs = list(sc.GLOBAL_REGIONS)
        if scope == "both":
            regs.append("CN")
        return sc.order_regions(regs)
    if low == "priority":
        regs = list(PRIORITY_REGIONS)
        if scope == "both":
            regs.append("CN")
        return sc.order_regions(regs)

    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        raise ValueError("Regions list cannot be empty.")
    return sc.order_regions([normalize_region(p) for p in parts])


def parse_product_names_spec(spec: str) -> dict[str, str]:
    """Parse optional ``REGION:PRODUCT_NAME,...`` overrides."""
    out: dict[str, str] = {}
    if not spec or not spec.strip():
        return out
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        if ":" not in item:
            raise ValueError(
                f"Invalid product_names entry '{item}'. Expected format REGION:PRODUCT_NAME (e.g. IN:RMX3844IN)."
            )
        reg_raw, pname_raw = item.split(":", 1)
        reg = normalize_region(reg_raw)
        pname = pname_raw.strip()
        if not pname:
            raise ValueError(f"Empty product name for region '{reg}'.")
        out[reg] = pname
    return out


def parse_letters_spec(spec: str) -> list[str]:
    if not spec or not spec.strip():
        return list(sc.DEFAULT_LETTERS)
    letters: list[str] = []
    for item in spec.split(","):
        lt = item.strip().upper()
        if not lt:
            continue
        if not _LETTER_OK_RE.match(lt):
            raise ValueError(f"Invalid OTA letter '{item}'. Expected single A-Z letters (e.g. F,C,A,H,J).")
        if lt not in letters:
            letters.append(lt)
    return letters or list(sc.DEFAULT_LETTERS)


def resolve_variants(model: str, regions: list[str], product_names: dict[str, str]) -> list[dict[str, str]]:
    """Build the full table of resolved regional variants for display & verification."""
    out: list[dict[str, str]] = []
    for reg in regions:
        nv_id, server_key = qo.REGIONS[reg]
        if reg in product_names:
            pname = product_names[reg]
            origin = "override"
        else:
            suffix = qo.PRODUCT_NAME_SUFFIXES.get(reg, "")
            pname = f"{model}{suffix}"
            origin = "auto-suffix" if suffix else "bare-model"
        out.append(
            {
                "region": reg,
                "product_name": pname,
                "nv_id": nv_id,
                "server_key": server_key,
                "origin": origin,
            }
        )
    return out


def upsert_manual_device(
    root: Path,
    *,
    brand: str,
    model: str,
    market_name: str,
    scope: str,
    regions_spec: str,
    product_names_spec: str = "",
    default_letters_spec: str = "",
    notes: str = "",
    dry_run: bool = False,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    brand_l = brand.strip().lower()
    if brand_l not in VALID_BRANDS:
        raise ValueError(f"Invalid brand '{brand}'. Must be one of: {', '.join(VALID_BRANDS)}")
    model_u = model.strip().upper()
    if not _MODEL_RE.match(model_u):
        raise ValueError(f"Invalid model code '{model}'. Expected 4-12 alphanumeric characters (e.g. RMX5090).")
    name = market_name.strip()
    if not name:
        raise ValueError("market_name cannot be empty.")
    scope_l = scope.strip().lower()
    if scope_l not in VALID_SCOPES:
        raise ValueError(f"Invalid scope '{scope}'. Must be one of: {', '.join(VALID_SCOPES)}")

    regions = parse_regions_spec(regions_spec, scope_l)
    product_names = parse_product_names_spec(product_names_spec)
    default_letters = parse_letters_spec(default_letters_spec)
    for rk in product_names:
        if rk not in regions:
            regions = sc.order_regions([*regions, rk])

    entry: dict[str, Any] = {
        "brand": brand_l,
        "model": model_u,
        "market_name": name,
        "scope": scope_l,
        "regions": regions,
        "product_names": product_names,
        "default_letters": default_letters,
        "added_utc": _utc_now(),
    }
    if notes.strip():
        entry["notes"] = notes.strip()

    variants = resolve_variants(model_u, regions, product_names)
    if dry_run:
        return entry, variants

    manual_path = root / "catalog" / "manual_devices.json"
    manual_doc = wo.load_json(
        manual_path,
        {
            "schema_version": 1,
            "notes": (
                "Manually added or overridden devices. scripts/sync_catalog.py always merges "
                "these with highest priority so weekly upstream syncs never remove them or "
                "widen explicit region lists."
            ),
            "devices": [],
        },
    )
    existing = [d for d in manual_doc.get("devices", []) if str(d.get("model", "")).upper() != model_u]
    existing.append(entry)
    existing.sort(key=lambda d: (d.get("brand", ""), d.get("model", "")))
    manual_doc["devices"] = existing
    manual_path.parent.mkdir(parents=True, exist_ok=True)
    manual_path.write_text(json.dumps(manual_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    catalog_path = root / "catalog" / "devices.json"
    catalog_doc = wo.load_json(
        catalog_path,
        {
            "schema_version": 1,
            "updated_utc": _utc_now(),
            "total_devices": 0,
            "counts_by_brand": {},
            "counts_by_scope": {},
            "source_stats": {},
            "devices": [],
        },
    )
    catalog_doc = sc.apply_manual_overrides_to_catalog(catalog_doc, manual_doc["devices"])
    catalog_path.write_text(json.dumps(catalog_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    wo.regenerate_indexes(root)
    return entry, variants


def _print_regions_table() -> None:
    print("Supported region codes (from OTA-Pulse RegionData.kt):")
    print(f"{'Region':<8} {'NV ID':<8} {'Server':<8} {'Default Suffix':<16}")
    for reg in sorted(k for k in qo.REGIONS if k != "GL"):
        nv_id, srv = qo.REGIONS[reg]
        suf = qo.PRODUCT_NAME_SUFFIXES.get(reg, "(bare model)")
        print(f"{reg:<8} {nv_id:<8} {srv:<8} {suf:<16}")


def _write_summary(entry: dict[str, Any], variants: list[dict[str, str]], dry_run: bool) -> None:
    summary = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if not summary:
        return
    with Path(summary).open("a", encoding="utf-8") as fh:
        heading = "Manual Device (Dry Run)" if dry_run else "Manual Device Saved"
        fh.write(f"## {heading}: `{entry['model']}` — {entry['market_name']}\n")
        fh.write(f"- **Brand:** `{entry['brand']}` | **Scope:** `{entry['scope']}`\n")
        fh.write(f"- **OTA letters:** `{','.join(entry['default_letters'])}`\n\n")
        fh.write("| Region | Resolved `productName` | NV ID | Server | Source |\n")
        fh.write("|---|---|---|---|---|\n")
        for v in variants:
            fh.write(f"| `{v['region']}` | `{v['product_name']}` | `{v['nv_id']}` | `{v['server_key']}` | {v['origin']} |\n")
        fh.write("\n")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Add or update a device in catalog/manual_devices.json and catalog/devices.json.")
    p.add_argument("--root", default=".", help="Repository root containing catalog/ and docs/")
    p.add_argument("--list-regions", action="store_true", help="Print supported region codes and exit")
    p.add_argument("--brand", default="", help="realme, oppo, or oneplus")
    p.add_argument("--model", default="", help="Hardware model code (e.g. RMX5090)")
    p.add_argument("--market-name", default="", help="Marketing name (e.g. realme GT 7 Pro Racing)")
    p.add_argument("--scope", default="global", help="global, cn, or both")
    p.add_argument(
        "--regions",
        default="auto",
        help="auto | all-global | priority | comma-separated codes (e.g. IN,EU,ID,SG)",
    )
    p.add_argument(
        "--product-names",
        default="",
        help="Optional overrides REGION:PRODUCT_NAME,... (e.g. IN:RMX5090IN,EU:RMX5090EEA)",
    )
    p.add_argument("--default-letters", default="", help="Optional comma-separated OTA letters (default: F,C,A,H,J)")
    p.add_argument("--notes", default="", help="Optional note (chipset, launch date, etc.)")
    p.add_argument("--dry-run", action="store_true", help="Validate and print variants without writing files")
    args = p.parse_args(argv)

    if args.list_regions:
        _print_regions_table()
        return 0

    try:
        entry, variants = upsert_manual_device(
            Path(args.root).resolve(),
            brand=args.brand,
            model=args.model,
            market_name=args.market_name,
            scope=args.scope,
            regions_spec=args.regions,
            product_names_spec=args.product_names,
            default_letters_spec=args.default_letters,
            notes=args.notes,
            dry_run=args.dry_run,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    action = "Validated (dry-run)" if args.dry_run else "Saved"
    print(f"{action}: {entry['brand']} {entry['model']} ({entry['market_name']}) [scope={entry['scope']}]")
    print(f"Possible country variants ({len(variants)}):")
    for v in variants:
        print(f"  - {v['region']:<6} -> {v['product_name']:<14} [{v['nv_id']} / {v['server_key']}] ({v['origin']})")
    _write_summary(entry, variants, args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
