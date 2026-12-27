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

import add_device as ad  # noqa: E402
import query_ota as qo  # noqa: E402
import sync_catalog as sc  # noqa: E402
import watch_otas as wo  # noqa: E402
from unittest import mock  # noqa: E402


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


    def test_manual_override_priority_and_exact_regions(self) -> None:
        upstream = [
            {
                "brand": "realme",
                "model": "RMX3844",
                "market_name": "RMX3844",
                "scope": "global",
                "regions": ["IN"],
                "product_names": {"IN": "RMX3844OLD"},
                "sources": ["ota-pulse"],
            }
        ]
        manual = [
            {
                "brand": "realme",
                "model": "RMX3844",
                "market_name": "realme P1 Pro 5G",
                "scope": "global",
                "regions": ["IN", "ID"],
                "product_names": {"IN": "RMX3844IN"},
                "default_letters": ["F", "C"],
            },
            {
                "brand": "oppo",
                "model": "NEWX99",
                "market_name": "OPPO Concept X",
                "scope": "cn",
                "regions": ["CN"],
                "product_names": {"CN": "NEWX99CN"},
            },
        ]
        merged = sc.merge_entries(upstream, expand_all_regions=True, manual_devices=manual)
        by_m = {d["model"]: d for d in merged}
        self.assertEqual(by_m["RMX3844"]["regions"], ["IN", "ID"])
        self.assertEqual(by_m["RMX3844"]["product_names"]["IN"], "RMX3844IN")
        self.assertEqual(by_m["RMX3844"]["market_name"], "realme P1 Pro 5G")
        self.assertEqual(by_m["RMX3844"]["default_letters"], ["F", "C"])
        self.assertIn("manual", by_m["RMX3844"]["sources"])
        self.assertIn("ota-pulse", by_m["RMX3844"]["sources"])
        # Custom naming scheme bypassed 2021+ heuristic filter
        self.assertIn("NEWX99", by_m)
        self.assertEqual(by_m["NEWX99"]["regions"], ["CN"])
        self.assertEqual(by_m["NEWX99"]["sources"], ["manual"])


class TestAddDevice(unittest.TestCase):
    def test_regions_and_product_names_parsing(self) -> None:
        self.assertEqual(ad.parse_regions_spec("auto", "cn"), ["CN"])
        self.assertIn("IN", ad.parse_regions_spec("auto", "global"))
        self.assertNotIn("CN", ad.parse_regions_spec("auto", "global"))
        self.assertIn("CN", ad.parse_regions_spec("auto", "both"))
        self.assertEqual(ad.parse_regions_spec("gl,in,eu", "global"), ["IN", "EU", "GLO"])
        with self.assertRaises(ValueError):
            ad.parse_regions_spec("IN,MARS", "global")
        self.assertEqual(
            ad.parse_product_names_spec("in:RMX5090IN, gl:RMX5090GL"),
            {"IN": "RMX5090IN", "GLO": "RMX5090GL"},
        )
        with self.assertRaises(ValueError):
            ad.parse_product_names_spec("BADFORMAT")

    def test_resolve_variants_and_upsert(self) -> None:
        variants = ad.resolve_variants("RMX5090", ["IN", "EU", "SG"], {"SG": "RMX5090SG"})
        by_r = {v["region"]: v for v in variants}
        self.assertEqual(by_r["IN"]["product_name"], "RMX5090IN")
        self.assertEqual(by_r["IN"]["origin"], "auto-suffix")
        self.assertEqual(by_r["EU"]["product_name"], "RMX5090EEA")
        self.assertEqual(by_r["SG"]["product_name"], "RMX5090SG")
        self.assertEqual(by_r["SG"]["origin"], "override")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "catalog").mkdir()
            (root / "catalog" / "devices.json").write_text(
                json.dumps({"schema_version": 1, "devices": []}),
                encoding="utf-8",
            )
            entry, _ = ad.upsert_manual_device(
                root,
                brand="realme",
                model="rmx5090",
                market_name="realme GT 7 Pro Racing",
                scope="global",
                regions_spec="IN,EU,ID",
                product_names_spec="IN:RMX5090IN",
                notes="test entry",
            )
            self.assertEqual(entry["model"], "RMX5090")
            manual_doc = json.loads((root / "catalog" / "manual_devices.json").read_text(encoding="utf-8"))
            self.assertEqual(len(manual_doc["devices"]), 1)
            cat_doc = json.loads((root / "catalog" / "devices.json").read_text(encoding="utf-8"))
            self.assertEqual(cat_doc["total_devices"], 1)
            self.assertEqual(cat_doc["devices"][0]["regions"], ["IN", "EU", "ID"])
            dev_idx = json.loads((root / "docs" / "data" / "devices.json").read_text(encoding="utf-8"))
            self.assertEqual(dev_idx["total_devices"], 1)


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
            self.assertFalse((root / "history_index.csv").exists())
            models_csv = (root / "index" / "models.csv").read_text(encoding="utf-8")
            self.assertIn("RMX3844_16.0.5.1301(EX01)", models_csv)
            self.assertIn("history/realme/RMX3844.json", models_csv)
            all_json = json.loads((root / "docs" / "data" / "all.json").read_text(encoding="utf-8"))
            self.assertEqual(all_json["total_builds"], 1)
            self.assertEqual(all_json["rows"][0][4], "RMX3844_16.0.5.1301(EX01)")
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


    def test_follow_upgrade_chain_and_cycle_guard(self) -> None:
        a16 = {
            "ota_version": "CPH2825_11.A.30_0300_202609211822",
            "version_name": "CPH2825_16.0.10.600(EX01)",
            "android_version": "Android 16",
            "matched_product_name": "CPH2825IN",
            "matched_mode": "manual",
            "manual_url": "https://example.com/a16",
        }
        a17 = {
            "ota_version": "CPH2825_11.C.45_1450_202611031838",
            "version_name": "CPH2825_17.0.0.102(EX01)",
            "android_version": "Android 17",
            "matched_product_name": "CPH2825IN",
            "matched_mode": "manual",
            "manual_url": "https://example.com/a17",
        }
        calls = []

        def fake_query_single(**kw):
            calls.append((kw["ota_version"], kw["req_mode"], kw["rui_version"]))
            if kw["ota_version"] == a16["ota_version"]:
                return dict(a17)
            if kw["ota_version"] == a17["ota_version"]:
                # Cycle attempt must stop cleanly
                return dict(a16)
            return None

        with mock.patch.object(qo, "query_single", side_effect=fake_query_single):
            out = qo._follow_upgrade_chain([a16], server_key="IN", nvid="NV1B", rui_version=6, gray=0, timeout_sec=5)
        self.assertEqual([h["ota_version"] for h in out], [a17["ota_version"], a16["ota_version"]])
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
