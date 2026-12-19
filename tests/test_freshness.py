"""Freshness parsing, future-timestamp filtering, thresholds, JSON, and RSS."""

from __future__ import annotations

import json
import sys
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from freshness import (  # noqa: E402
    classify_age,
    freshness_rss_event,
    parse_cmr_granules,
    parse_freshness_body,
    parse_stac_features,
)
from status_logic import apply_snapshot, format_utc, render_rss  # noqa: E402

NOW = datetime(2026, 12, 19, 23, 40, tzinfo=timezone.utc)


def iso(hours_ago: float) -> str:
    return format_utc(NOW - timedelta(hours=hours_ago))


def future(hours: float = 6) -> str:
    return format_utc(NOW + timedelta(hours=hours))


class ParseTests(unittest.TestCase):
    def test_stac_prefers_datetime_and_records_published(self):
        payload = {
            "type": "FeatureCollection",
            "features": [
                {
                    "id": "S2B_OLD",
                    "properties": {
                        "datetime": iso(10),
                        "published": iso(8),
                        "updated": iso(7),
                    },
                },
                {
                    "id": "S2B_NEW",
                    "properties": {
                        "datetime": iso(2),
                        "start_datetime": iso(2),
                        "published": iso(1),
                        "updated": iso(1),
                    },
                },
            ],
        }
        newest = parse_stac_features(payload, NOW)
        self.assertEqual(newest["granule_id"], "S2B_NEW")
        self.assertEqual(newest["latest_datetime"], iso(2))
        self.assertEqual(newest["published"], iso(1))
        self.assertEqual(newest["updated"], iso(1))

    def test_stac_falls_back_to_start_datetime(self):
        payload = {
            "features": [
                {
                    "id": "tile-1",
                    "properties": {"start_datetime": iso(4), "created": iso(3)},
                }
            ]
        }
        newest = parse_stac_features(payload, NOW)
        self.assertEqual(newest["latest_datetime"], iso(4))
        self.assertEqual(newest["published"], iso(3))

    def test_future_stac_timestamps_are_ignored(self):
        payload = {
            "features": [
                {
                    "id": "future-anomaly",
                    "properties": {
                        "datetime": future(12),
                        "published": future(1),
                        "updated": future(1),
                    },
                },
                {
                    "id": "real-newest",
                    "properties": {
                        "datetime": iso(3),
                        "published": future(2),
                        "updated": iso(1),
                    },
                },
            ]
        }
        newest = parse_stac_features(payload, NOW)
        self.assertEqual(newest["granule_id"], "real-newest")
        self.assertEqual(newest["latest_datetime"], iso(3))
        self.assertIsNone(newest["published"])
        self.assertEqual(newest["updated"], iso(1))

    def test_cmr_uses_time_start_and_skips_future_granules(self):
        payload = {
            "feed": {
                "entry": [
                    {
                        "producer_granule_id": "FUTURE",
                        "time_start": future(4),
                        "updated": iso(1),
                    },
                    {
                        "producer_granule_id": "VJ109GA.A2026352.h11v01.002",
                        "time_start": iso(47.7),
                        "updated": iso(17),
                    },
                ]
            }
        }
        newest = parse_cmr_granules(payload, NOW)
        self.assertEqual(newest["granule_id"], "VJ109GA.A2026352.h11v01.002")
        self.assertEqual(newest["latest_datetime"], iso(47.7))
        self.assertEqual(newest["updated"], iso(17))

    def test_all_future_or_empty_returns_none(self):
        self.assertIsNone(
            parse_stac_features(
                {"features": [{"id": "x", "properties": {"datetime": future()}}]},
                NOW,
            )
        )
        self.assertIsNone(parse_cmr_granules({"feed": {"entry": []}}, NOW))

    def test_parser_rejects_non_json(self):
        with self.assertRaises(ValueError):
            parse_freshness_body("stac", b"<html>nope</html>", NOW)


class ThresholdTests(unittest.TestCase):
    def test_sentinel_and_hls_windows(self):
        self.assertEqual(classify_age(4.2, 36, 72), "fresh")
        self.assertEqual(classify_age(36, 36, 72), "fresh")
        self.assertEqual(classify_age(36.1, 36, 72), "delayed")
        self.assertEqual(classify_age(72, 36, 72), "delayed")
        self.assertEqual(classify_age(72.1, 36, 72), "stale")
        self.assertEqual(classify_age(48, 72, 144), "fresh")
        self.assertEqual(classify_age(80, 72, 144), "delayed")
        self.assertEqual(classify_age(150, 72, 144), "stale")
        self.assertEqual(classify_age(None, 36, 72), "error")

    def test_rss_only_for_stale_and_recovery(self):
        self.assertIsNone(freshness_rss_event(None, "stale"))
        self.assertIsNone(freshness_rss_event("fresh", "delayed"))
        self.assertEqual(freshness_rss_event("delayed", "stale"), "stale")
        self.assertEqual(freshness_rss_event("stale", "fresh"), "freshness_recovered")
        self.assertEqual(freshness_rss_event("stale", "delayed"), "freshness_recovered")
        self.assertIsNone(freshness_rss_event("stale", "error"))


def freshness_config() -> dict:
    return {
        "cadence_minutes": 15,
        "history_limit_per_vantage": 5,
        "spark_points": 3,
        "page_url": "https://example.test/eo/",
        "feed_url": "https://example.test/eo/rss.xml",
        "groups": [{"id": "copernicus", "title": "Copernicus"}],
        "gateways": [
            {
                "id": "cdse-stac",
                "name": "Copernicus Data Space Ecosystem STAC",
                "group": "copernicus",
                "provider": "Copernicus",
                "url": "https://catalogue.dataspace.copernicus.eu/stac",
                "expected_statuses": [200],
                "expect_json": True,
                "description": "catalog",
            }
        ],
        "freshness": [
            {
                "id": "cdse-s2-l2a",
                "name": "Sentinel-2 L2A",
                "provider": "Copernicus CDSE",
                "collection": "sentinel-2-l2a",
                "parser": "stac",
                "url": "https://example.test/stac",
                "source_url": "https://example.test/collection",
                "fresh_hours": 36,
                "stale_hours": 72,
            }
        ],
    }


def gateway_ok() -> dict:
    return {
        "id": "cdse-stac",
        "classification": "ok",
        "http_status": 200,
        "latency_ms": 20,
        "error": None,
    }


def freshness_obs(hours_ago: float | None, error: str | None = None) -> dict:
    stamp = None if hours_ago is None else iso(hours_ago)
    return {
        "id": "cdse-s2-l2a",
        "http_status": 200 if error is None else 503,
        "latency_ms": 40,
        "granule_id": None if stamp is None else "S2B_TEST",
        "latest_datetime": stamp,
        "published": None if stamp is None else iso(max(hours_ago - 1, 0)),
        "updated": None if stamp is None else iso(max(hours_ago - 1, 0)),
        "error": error,
    }


def snap(minutes: int, hours_ago: float | None, error: str | None = None) -> dict:
    checked = format_utc(NOW + timedelta(minutes=minutes))
    return {
        "vantage": {
            "id": "us-github-actions",
            "label": "US (GitHub Actions)",
            "region": "us",
            "country": "US",
        },
        "checked_at": checked,
        "results": [gateway_ok()],
        "freshness": [freshness_obs(hours_ago, error)],
    }


class StatusFeedTests(unittest.TestCase):
    def apply(self, status, history, snapshot, minutes):
        return apply_snapshot(
            status,
            history,
            snapshot,
            freshness_config(),
            now=NOW + timedelta(minutes=minutes),
        )

    def test_status_json_keeps_gateway_fields_and_adds_freshness(self):
        history: dict = {"gateways": {}}
        status, history, transitions, changed = self.apply(None, history, snap(0, 4.2), 0)
        self.assertTrue(changed)
        self.assertEqual(status["gateways"][0]["status"], "operational")
        self.assertIn("vantages", status["gateways"][0])
        stream = status["freshness"]["streams"][0]
        self.assertEqual(stream["status"], "fresh")
        self.assertEqual(stream["age_hours"], 4.2)
        self.assertEqual(stream["latest_datetime"], iso(4.2))
        self.assertEqual(history["freshness"]["cdse-s2-l2a"][0]["status"], "fresh")
        self.assertEqual(transitions, [])

        status, history, transitions, _ = self.apply(status, history, snap(15, 40), 15)
        self.assertEqual(status["freshness"]["streams"][0]["status"], "delayed")
        self.assertTrue(all(item["rss"] is False for item in transitions))

        status, history, transitions, _ = self.apply(status, history, snap(30, 80), 30)
        stream = status["freshness"]["streams"][0]
        self.assertEqual(stream["status"], "stale")
        self.assertEqual(transitions[0]["kind"], "stale")
        self.assertTrue(transitions[0]["rss"])

        status, history, transitions, _ = self.apply(status, history, snap(45, 5), 45)
        self.assertEqual(status["freshness"]["streams"][0]["status"], "fresh")
        self.assertEqual(transitions[0]["kind"], "freshness_recovered")
        self.assertTrue(transitions[0]["rss"])

        feed = render_rss(
            status,
            page_url="https://example.test/eo/",
            feed_url="https://example.test/eo/rss.xml",
        )
        titles = [item.findtext("title") for item in ET.fromstring(feed).find("channel").findall("item")]
        self.assertEqual(
            titles,
            [
                "Freshness recovered: Sentinel-2 L2A (Copernicus CDSE)",
                "Data stale: Sentinel-2 L2A (Copernicus CDSE)",
            ],
        )
        self.assertIn("data stream becomes stale", feed)

    def test_gateway_only_snapshot_preserves_freshness(self):
        history: dict = {"gateways": {}}
        status, history, _, _ = self.apply(None, history, snap(0, 4.2), 0)
        gateway_only = snap(15, 4.2)
        del gateway_only["freshness"]
        status, history, transitions, changed = self.apply(status, history, gateway_only, 15)
        self.assertTrue(changed)
        self.assertEqual(status["freshness"]["streams"][0]["status"], "fresh")
        self.assertEqual(len(history["freshness"]["cdse-s2-l2a"]), 1)
        self.assertEqual(transitions, [])

    def test_future_observation_is_an_error_not_fresh(self):
        history: dict = {"gateways": {}}
        observation = freshness_obs(1)
        observation["latest_datetime"] = future(3)
        snapshot = snap(0, 1)
        snapshot["freshness"] = [observation]
        status, _, _, _ = self.apply(None, history, snapshot, 0)
        stream = status["freshness"]["streams"][0]
        self.assertEqual(stream["status"], "error")
        self.assertIn("future", stream["error"])

    def test_live_config_lists_unauthenticated_https_streams(self):
        live = json.loads((ROOT / "config" / "gateways.json").read_text(encoding="utf-8"))
        streams = live["freshness"]
        self.assertGreaterEqual(len(streams), 5)
        self.assertLessEqual(len(streams), 6)
        ids = [stream["id"] for stream in streams]
        self.assertEqual(len(ids), len(set(ids)))
        for stream in streams:
            self.assertTrue(stream["url"].startswith("https://"), stream["id"])
            self.assertNotIn("token", stream["url"].lower())
            self.assertIn(stream["parser"], {"stac", "cmr"})
            self.assertLess(stream["fresh_hours"], stream["stale_hours"])
            self.assertTrue(stream["source_url"].startswith("https://"))


if __name__ == "__main__":
    unittest.main()
