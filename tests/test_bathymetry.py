"""Bathymetry gateways, domain/tab filtering, and stale-vantage cleanup."""

from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from status_logic import (  # noqa: E402
    apply_snapshot,
    domain_summaries,
    format_utc,
    gateway_domain,
    gateways_for_domain,
)

BATHYMETRY_IDS = (
    "gebco-wms",
    "ncei-multibeam",
    "chs-nonna",
    "emodnet-bathymetry",
    "ausseabed-bathy",
)
EO_IDS = (
    "earthdata-login",
    "cmr-stac",
    "asf-search",
    "asf-nisar",
    "obdaac-oceancolor",
    "lpdaac-s3",
    "cdse-stac",
    "planetary-computer",
    "earth-search",
    "noaa-coastwatch",
)
T0 = datetime(2026, 12, 20, 2, 0, tzinfo=timezone.utc)


def live_config() -> dict:
    return json.loads((ROOT / "config" / "gateways.json").read_text(encoding="utf-8"))


class ConfigTests(unittest.TestCase):
    def test_five_unauthenticated_bathymetry_gateways(self):
        live = live_config()
        domains = {item["id"] for item in live["domains"]}
        self.assertEqual(domains, {"eo", "bathymetry"})
        by_id = {gateway["id"]: gateway for gateway in live["gateways"]}
        self.assertEqual([gateway["id"] for gateway in live["gateways"][:10]], list(EO_IDS))
        self.assertEqual([gateway["id"] for gateway in live["gateways"][10:]], list(BATHYMETRY_IDS))
        for gateway_id in EO_IDS:
            self.assertEqual(by_id[gateway_id]["domain"], "eo")
        for gateway_id in BATHYMETRY_IDS:
            gateway = by_id[gateway_id]
            self.assertEqual(gateway["domain"], "bathymetry")
            self.assertEqual(gateway["group"], "bathymetry")
            self.assertTrue(gateway["url"].startswith("https://"), gateway_id)
            self.assertNotIn("token", gateway["url"].lower())
            self.assertNotIn("api_key", gateway["url"].lower())
            self.assertEqual(gateway["expected_statuses"], [200])
        self.assertFalse(by_id["gebco-wms"]["expect_json"])
        self.assertTrue(by_id["ncei-multibeam"]["expect_json"])
        self.assertFalse(by_id["chs-nonna"]["expect_json"])
        self.assertFalse(by_id["emodnet-bathymetry"]["expect_json"])
        self.assertTrue(by_id["ausseabed-bathy"]["expect_json"])
        self.assertIn("GetCapabilities", by_id["gebco-wms"]["url"])
        self.assertIn("f=json", by_id["ncei-multibeam"]["url"])
        self.assertIn("GetCapabilities", by_id["chs-nonna"]["url"])
        self.assertIn("GetCapabilities", by_id["emodnet-bathymetry"]["url"])
        self.assertIn("f=json", by_id["ausseabed-bathy"]["url"])


class DomainFilterTests(unittest.TestCase):
    def test_missing_domain_defaults_to_earth_observation(self):
        self.assertEqual(gateway_domain({}), "eo")
        self.assertEqual(gateway_domain({"domain": "Bathymetry"}), "bathymetry")
        gateways = [
            {"id": "edl", "status": "operational"},
            {"id": "gebco-wms", "domain": "bathymetry", "status": "down"},
        ]
        self.assertEqual([item["id"] for item in gateways_for_domain(gateways, "eo")], ["edl"])
        self.assertEqual(
            [item["id"] for item in gateways_for_domain(gateways, "bathymetry")],
            ["gebco-wms"],
        )
        summaries = domain_summaries(
            gateways,
            [{"id": "eo", "title": "Earth Observation"}, {"id": "bathymetry", "title": "Bathymetry"}],
        )
        self.assertEqual(summaries["eo"]["status"], "operational")
        self.assertEqual(summaries["bathymetry"]["status"], "down")
        self.assertEqual(summaries["bathymetry"]["down"], 1)

    def test_snapshot_publishes_domain_and_tab_summaries(self):
        config = {
            "cadence_minutes": 15,
            "history_limit_per_vantage": 5,
            "spark_points": 3,
            "page_url": "https://example.test/eo/",
            "feed_url": "https://example.test/eo/rss.xml",
            "domains": [
                {"id": "eo", "title": "Earth Observation"},
                {"id": "bathymetry", "title": "Bathymetry"},
            ],
            "groups": [
                {"id": "nasa", "title": "NASA", "domain": "eo"},
                {"id": "bathymetry", "title": "Seafloor mapping", "domain": "bathymetry"},
            ],
            "gateways": [
                {
                    "id": "edl",
                    "name": "NASA Earthdata Login",
                    "group": "nasa",
                    "domain": "eo",
                    "provider": "NASA Earthdata",
                    "url": "https://urs.earthdata.nasa.gov/",
                    "expected_statuses": [200],
                },
                {
                    "id": "gebco-wms",
                    "name": "GEBCO / Seabed 2030 WMS",
                    "group": "bathymetry",
                    "domain": "bathymetry",
                    "provider": "GEBCO",
                    "url": "https://wms.gebco.net/mapserv?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0",
                    "expected_statuses": [200],
                },
            ],
        }
        snapshot = {
            "vantage": {
                "id": "us-github-actions",
                "label": "US (GitHub Actions)",
                "region": "us",
                "country": "US",
            },
            "checked_at": format_utc(T0),
            "results": [
                {
                    "id": "edl",
                    "classification": "ok",
                    "http_status": 200,
                    "latency_ms": 20,
                    "error": None,
                },
                {
                    "id": "gebco-wms",
                    "classification": "gateway_error",
                    "http_status": 502,
                    "latency_ms": 40,
                    "error": None,
                },
            ],
        }
        status, _, _, changed = apply_snapshot(None, {"gateways": {}}, snapshot, config, now=T0)
        self.assertTrue(changed)
        by_id = {gateway["id"]: gateway for gateway in status["gateways"]}
        self.assertEqual(by_id["edl"]["domain"], "eo")
        self.assertEqual(by_id["gebco-wms"]["domain"], "bathymetry")
        self.assertEqual(status["overall_by_domain"]["eo"]["status"], "operational")
        self.assertEqual(status["overall_by_domain"]["bathymetry"]["status"], "degraded")
        self.assertEqual(
            [gateway["id"] for gateway in gateways_for_domain(status["gateways"], "bathymetry")],
            ["gebco-wms"],
        )


class CommittedDataTests(unittest.TestCase):
    def test_stale_us_east_vantage_is_gone_and_real_vantage_remains(self):
        status = json.loads((ROOT / "data" / "status.json").read_text(encoding="utf-8"))
        history = json.loads((ROOT / "data" / "history.json").read_text(encoding="utf-8"))
        self.assertNotIn("us-east", status.get("vantages") or {})
        self.assertIn("us-github-actions", status.get("vantages") or {})
        self.assertNotIn("us-east", json.dumps(status))
        self.assertNotIn("us-east", json.dumps(history))
        for gateway in status["gateways"]:
            self.assertNotIn("us-east", gateway.get("vantages") or {})
        for gateway_id, vantages in (history.get("gateways") or {}).items():
            self.assertNotIn("us-east", vantages, gateway_id)
            self.assertIn("us-github-actions", vantages, gateway_id)

    def test_committed_status_keeps_existing_fields_and_adds_domain(self):
        status = json.loads((ROOT / "data" / "status.json").read_text(encoding="utf-8"))
        live = live_config()
        self.assertEqual(status["schema_version"], 1)
        self.assertIn("overall", status)
        self.assertIn("freshness", status)
        self.assertEqual({item["id"] for item in status["domains"]}, {"eo", "bathymetry"})
        by_id = {gateway["id"]: gateway for gateway in status["gateways"]}
        for gateway in live["gateways"]:
            published = by_id[gateway["id"]]
            self.assertEqual(published["domain"], gateway["domain"])
            for field in ("id", "name", "group", "provider", "url", "status", "summary", "vantages"):
                self.assertIn(field, published)
        eo_ids = [gateway["id"] for gateway in status["gateways"] if gateway.get("domain") == "eo"]
        bathymetry_ids = [
            gateway["id"] for gateway in status["gateways"] if gateway.get("domain") == "bathymetry"
        ]
        self.assertEqual(eo_ids, list(EO_IDS))
        self.assertEqual(bathymetry_ids, list(BATHYMETRY_IDS))
        self.assertIn("overall_by_domain", status)


class FrontendTabTests(unittest.TestCase):
    def test_page_has_clickable_tabs_hash_links_and_badges(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn('href="#eo"', html)
        self.assertIn('href="#bathymetry"', html)
        self.assertIn("Earth Observation", html)
        self.assertIn("Bathymetry", html)
        self.assertIn('data-tab-dot="eo"', html)
        self.assertIn('data-tab-dot="bathymetry"', html)
        self.assertIn('data-tab-count="bathymetry"', html)
        self.assertIn('role="tablist"', html)
        self.assertIn("tabFromHash", js)
        self.assertIn("gatewaysForTab", js)
        self.assertIn("hashchange", js)
        self.assertIn("`#${activeTab}`", js)
        self.assertIn("overall_by_domain", js)
        self.assertIn('activeTab !== "eo"', js)


if __name__ == "__main__":
    unittest.main()
