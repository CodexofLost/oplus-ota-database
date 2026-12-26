#!/usr/bin/env python3
"""Offline unit tests for oplus-ota-database helpers."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import sync_catalog as sc  # noqa: E402
import watch_otas as wo  # noqa: E402


class TestSyncCatalog(unittest.TestCase):
    def test_phone_filter_2021_plus(self) -> None:
        self.assertTrue(sc.is_phone_model_2021_plus("RMX3844", "realme P1 Pro 5G"))
        self.assertTrue(sc.is_phone_model_2021_plus("CPH2743", "OPPO Reno14 F 5G"))
        self.assertTrue(sc.is_phone_model_2021_plus("LE2121", "OnePlus 9 Pro"))
        self.assertTrue(sc.is_phone_model_2021_plus("PKX110", "OPPO Find X8"))
        # Excluded: pre-2021, watches, pads, TVs
        self.assertFalse(sc.is_phone_model_2021_plus("CPH2025", "OPPO Find X2 Pro"))
        self.assertFalse(sc.is_phone_model_2021_plus("RMX2020", "realme C3"))
        self.assertFalse(sc.is_phone_model_2021_plus("OWW261", "OPPO Watch X3"))
        self.assertFalse(sc.is_phone_model_2021_plus("OPWWE251", "OnePlus Watch 3"))
        self.assertFalse(sc.is_phone_model_2021_plus("RMP2501", "realme Pad 3 5G"))
        self.assertFalse(sc.is_phone_model_2021_plus("CPH9999", "4K Google TV Stick"))

    def test_parse_mobile_models_skips_strikethrough_and_kddi(self) -> None:
        md = "\n".join(
            [
                "## Series",
                "**OPPO Find X8:**",
                "`CPH2651` `CPH2652`: OPPO Find X8",
                "~`PKB110`: Unreleased~",
                "`OPG03`: OPPO Find X3 Pro (KDDI)",
                "`RMX3843`: realme 12 Pro CN",
            ]
        )
        recs = sc.parse_mobile_models_md("oppo", "global", md)
        models = {r["model"]: r for r in recs}
        self.assertIn("CPH2651", models)
        self.assertIn("CPH2652", models)
        self.assertIn("RMX3843", models)
        self.assertEqual(models["RMX3843"]["brand"], "realme")
        self.assertNotIn("PKB110", models)
        self.assertNotIn("OPG03", models)

    def test_parse_certified_merges_realme_casings(self) -> None:
        raw = json.dumps(
            {
                "Realme": [{"device": "RMX3844", "name": "P1 Pro", "model": "RMX3844"}],
                "realme": [
                    {"device": "RMX3870", "name": "P1 5G", "model": "RMX3870"},
                    {"device": "YYT", "name": "4K Google TV Stick", "model": "4K Google TV Stick"},
                ],
                "Oppo": [{"device": "CPH2743", "name": "Reno14 F", "model": "CPH2743"}],
            }
        )
        recs = sc.parse_certified_devices_json(raw)
        models = {r["model"] for r in recs}
        self.assertEqual(models, {"RMX3844", "RMX3870", "CPH2743"})

    def test_merge_entries_expands_global_and_keeps_cn_scoped(self) -> None:
        merged = sc.merge_entries(
            [
                {
                    "brand": "realme",
                    "model": "RMX3844",
                    "market_name": "realme P1 Pro 5G",
                    "scope": "global",
                    "regions": ["IN"],
                    "product_names": {"IN": "RMX3844IN"},
                    "sources": ["ota-pulse"],
                },
                {
                    "brand": "realme",
                    "model": "RMX3843",
                    "market_name": "真我 12 Pro",
                    "scope": "cn",
                    "regions": ["CN"],
                    "product_names": {},
                    "sources": ["mobilemodels"],
                },
                {
                    "brand": "realme",
                    "model": "RMX3843",
                    "market_name": "RMX3843",
                    "scope": "global",
                    "regions": [],
                    "product_names": {},
                    "sources": ["certified"],
                },
            ],
            expand_all_regions=True,
        )
        by_m = {d["model"]: d for d in merged}
        self.assertEqual(by_m["RMX3843"]["regions"], ["CN"])
        self.assertIn("IN", by_m["RMX3844"]["regions"])
        self.assertIn("ID", by_m["RMX3844"]["regions"])
        self.assertIn("EU", by_m["RMX3844"]["regions"])
        self.assertEqual(by_m["RMX3844"]["product_names"]["IN"], "RMX3844IN")


class TestWatchOtas(unittest.TestCase):
    def test_append_history_dedup_and_index(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "README.md").write_text("# DB\n<!-- STATS:START -->\nold\n<!-- STATS:END -->\n", encoding="utf-8")
            rec = {
                "ota_version": "RMX3844_11.F.48_2480_202611110039",
                "version_name": "RMX3844_16.0.5.1301(EX01)",
                "android_version": "Android 16",
                "os_version": "ColorOS 16.0.0",
                "security_patch": "2026-11-01",
                "size_bytes": 8471166202,
                "manual_url": "https://component-ota-in.allawnos.com/downloadCheck?id=1",
            }
            self.assertTrue(
                wo.append_history_record(
                    root / "history",
                    brand="realme",
                    model="RMX3844",
                    market_name="realme P1 Pro 5G",
                    region="IN",
                    record=rec,
                    source="test",
                )
            )
            # Duplicate same (region, ota_version) must return False
            self.assertFalse(
                wo.append_history_record(
                    root / "history",
                    brand="realme",
                    model="RMX3844",
                    market_name="realme P1 Pro 5G",
                    region="IN",
                    record=rec,
                    source="test",
                )
            )
            stats = wo.regenerate_indexes(root)
            self.assertEqual(stats["models_with_history"], 1)
            self.assertEqual(stats["total_builds"], 1)
            csv_txt = (root / "history_index.csv").read_text(encoding="utf-8")
            self.assertIn("RMX3844_16.0.5.1301(EX01)", csv_txt)
            self.assertIn("Total Archived OTA Links:** `1`", (root / "README.md").read_text(encoding="utf-8"))

    def test_parse_ds_releases(self) -> None:
        raw = json.dumps(
            {
                "releases": [
                    {
                        "region": "IN",
                        "version": "RMX5210_16.0.9.404(EX01)",
                        "ota_version": "RMX5210_11.A.74_0740_202609081712",
                        "security_patch": "2026-08-01",
                        "source_url": "https://component-ota-in.allawnos.com/downloadCheck?id=x",
                        "md5": "abc",
                        "size": 123,
                    }
                ]
            }
        )
        out = wo.parse_ds_releases(raw)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["region"], "IN")
        self.assertEqual(out[0]["manual_url"], "https://component-ota-in.allawnos.com/downloadCheck?id=x")


if __name__ == "__main__":
    unittest.main()
