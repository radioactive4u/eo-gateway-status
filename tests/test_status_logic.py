"""State machine, classification, vantage rollup, and RSS tests."""

from __future__ import annotations

import json
import sys
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from status_logic import (  # noqa: E402
    apply_snapshot,
    classify_result,
    ecosystem_summary,
    format_utc,
    is_healthy,
    normalize_vantage,
    redact,
    render_rss,
    rollup_vantage_statuses,
    rss_event,
    status_from_failures,
)

T0 = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


def at(minutes: int) -> str:
    return format_utc(T0 + timedelta(minutes=minutes))


def moment(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


def config() -> dict:
    return {
        "cadence_minutes": 15,
        "history_limit_per_vantage": 5,
        "spark_points": 3,
        "page_url": "https://example.test/eo/",
        "feed_url": "https://example.test/eo/rss.xml",
        "groups": [{"id": "nasa", "title": "NASA Earthdata / DAACs"}],
        "gateways": [
            {
                "id": "edl",
                "name": "NASA Earthdata Login",
                "group": "nasa",
                "provider": "NASA Earthdata",
                "url": "https://urs.earthdata.nasa.gov/",
                "expected_statuses": [200],
                "expect_json": False,
                "description": "login",
            },
            {
                "id": "nisar",
                "name": "NISAR <gateway>",
                "group": "nasa",
                "provider": "ASF DAAC",
                "url": "https://nisar.asf.earthdatacloud.nasa.gov/s3credentials",
                "expected_statuses": [200, 302, 307],
                "auth_redirect_hosts": ["urs.earthdata.nasa.gov"],
                "expect_json": False,
                "description": "protected",
            },
        ],
    }


def snap(results: list[dict], vantage: str = "us-github-actions", minutes: int = 0) -> dict:
    labels = {
        "us-github-actions": "US (GitHub Actions)",
        "ca-cron": "Canada (external cron)",
        "eu-worker": "EU (worker)",
    }
    return {
        "vantage": {
            "id": vantage,
            "label": labels.get(vantage, vantage),
            "region": vantage.split("-")[0],
            "country": vantage.split("-")[0].upper(),
        },
        "checked_at": at(minutes),
        "results": results,
    }


def observation(
    gateway_id: str,
    classification: str,
    http_status: int | None = 200,
    latency: int = 25,
) -> dict:
    return {
        "id": gateway_id,
        "classification": classification,
        "http_status": http_status,
        "latency_ms": latency,
        "error": None,
    }


def both(classification: str, http_status: int | None = 200) -> list[dict]:
    return [
        observation("edl", classification, http_status),
        observation("nisar", classification, http_status),
    ]


class ClassificationTests(unittest.TestCase):
    def test_status_thresholds(self):
        self.assertEqual(status_from_failures(0), "operational")
        self.assertEqual(status_from_failures(1), "degraded")
        self.assertEqual(status_from_failures(2), "down")
        self.assertEqual(status_from_failures(5), "down")

    def test_auth_redirect_to_earthdata_login_is_healthy(self):
        gateway = config()["gateways"][1]
        classification = classify_result(
            http_status=302,
            location="https://urs.earthdata.nasa.gov/oauth/authorize?client_id=abc",
            content_type="application/json",
            body=b"",
            error_kind=None,
            gateway=gateway,
        )
        self.assertEqual(classification, "auth_redirect")
        self.assertTrue(is_healthy(classification))
        moved = classify_result(
            http_status=307,
            location="https://urs.earthdata.nasa.gov/oauth/authorize?client_id=abc",
            content_type="text/plain",
            body=b"Temporary Redirect",
            error_kind=None,
            gateway=gateway,
        )
        self.assertEqual(moved, "auth_redirect")

    def test_redirect_to_another_host_is_not_healthy(self):
        gateway = config()["gateways"][1]
        classification = classify_result(
            http_status=302,
            location="https://example.invalid/login",
            content_type="text/plain",
            body=b"",
            error_kind=None,
            gateway=gateway,
        )
        self.assertEqual(classification, "unexpected_status")
        self.assertFalse(is_healthy(classification))

    def test_gateway_5xx_is_an_outage_class(self):
        gateway = config()["gateways"][1]
        for code in (500, 502, 503, 504):
            classification = classify_result(
                http_status=code,
                location=None,
                content_type="text/plain",
                body=b"unavailable",
                error_kind=None,
                gateway=gateway,
            )
            self.assertEqual(classification, "gateway_error", code)
            self.assertFalse(is_healthy(classification))

    def test_rate_limit_timeout_and_tls_stay_distinct(self):
        gateway = config()["gateways"][0]
        self.assertEqual(
            classify_result(
                http_status=429,
                location=None,
                content_type="text/plain",
                body=b"",
                error_kind=None,
                gateway=gateway,
            ),
            "rate_limited",
        )
        self.assertEqual(
            classify_result(
                http_status=None,
                location=None,
                content_type=None,
                body=b"",
                error_kind="timeout",
                gateway=gateway,
            ),
            "timeout",
        )
        self.assertEqual(
            classify_result(
                http_status=None,
                location=None,
                content_type=None,
                body=b"",
                error_kind="tls_error",
                gateway=gateway,
            ),
            "tls_error",
        )

    def test_expected_json_rejects_html(self):
        gateway = {
            "expected_statuses": [200],
            "expect_json": True,
        }
        self.assertEqual(
            classify_result(
                http_status=200,
                location=None,
                content_type="text/html",
                body=b"<html>nope</html>",
                error_kind=None,
                gateway=gateway,
            ),
            "unexpected_status",
        )
        self.assertEqual(
            classify_result(
                http_status=200,
                location=None,
                content_type="application/json; charset=utf-8",
                body=b'{"type":"Catalog"}',
                error_kind=None,
                gateway=gateway,
            ),
            "ok",
        )

    def test_day1_config_matches_observed_healthy_shapes(self):
        live = json.loads((ROOT / "config" / "gateways.json").read_text(encoding="utf-8"))
        self.assertEqual(
            live["user_agent"],
            "eo-gateway-status/1.0 (+https://github.com/radioactive4u/eo-gateway-status)",
        )
        self.assertEqual(live["timeout_seconds"], 15)
        self.assertGreaterEqual(len(live["gateways"]), 15)
        groups = {item["id"] for item in live["groups"]}
        self.assertEqual(groups, {"nasa", "copernicus", "cloud-stac", "noaa", "bathymetry"})
        by_id = {gateway["id"]: gateway for gateway in live["gateways"]}
        cases = [
            ("earthdata-login", 200, "text/html", b"<!DOCTYPE html>", None, "ok"),
            ("cmr-stac", 200, "application/json", b'{"type":"Catalog"', None, "ok"),
            ("asf-search", 200, "application/json", b'{"ASFSearchAPI":{"ok?":true}}', None, "ok"),
            (
                "asf-nisar",
                302,
                "application/json",
                b"",
                "https://urs.earthdata.nasa.gov/oauth/authorize?client_id=x",
                "auth_redirect",
            ),
            ("obdaac-oceancolor", 200, "text/html", b"<!DOCTYPE html>", None, "ok"),
            (
                "lpdaac-s3",
                307,
                "text/plain",
                b"Temporary Redirect",
                "https://urs.earthdata.nasa.gov/oauth/authorize?client_id=x",
                "auth_redirect",
            ),
            ("cdse-stac", 200, "application/json", b'{"type":"Catalog"', None, "ok"),
            ("planetary-computer", 200, "application/json", b'{"conformsTo":[]}', None, "ok"),
            ("earth-search", 200, "application/json", b'{"stac_version":"1.0.0"}', None, "ok"),
            ("noaa-coastwatch", 200, "text/plain;charset=UTF-8", b"ERDDAP_version=2.31", None, "ok"),
            (
                "gebco-wms",
                200,
                "text/xml; charset=UTF-8",
                b"<?xml version='1.0'?><WMS_Capabilities>",
                None,
                "ok",
            ),
            (
                "ncei-multibeam",
                200,
                "application/json;charset=UTF-8",
                b'{"currentVersion":11.5,"mapName":"Layers"}',
                None,
                "ok",
            ),
            (
                "chs-nonna",
                200,
                "text/xml",
                b'<?xml version="1.0"?><WMS_Capabilities version="1.3.0">',
                None,
                "ok",
            ),
            (
                "emodnet-bathymetry",
                200,
                "text/xml;charset=utf-8",
                b'<?xml version="1.0"?><WMS_Capabilities>',
                None,
                "ok",
            ),
            (
                "ausseabed-bathy",
                200,
                "application/json;charset=UTF-8",
                b'{"currentVersion":11.1,"mapName":"Australian Bathymetry and Topography"}',
                None,
                "ok",
            ),
        ]
        self.assertEqual([gateway["id"] for gateway in live["gateways"]], [case[0] for case in cases])
        for gateway_id, http_status, content_type, body, location, expected in cases:
            gateway = by_id[gateway_id]
            self.assertTrue(gateway["url"].startswith("https://"), gateway_id)
            self.assertEqual(gateway["group"] in groups, True)
            classification = classify_result(
                http_status=http_status,
                location=location,
                content_type=content_type,
                body=body,
                error_kind=None,
                gateway=gateway,
            )
            self.assertEqual(classification, expected, gateway_id)
            self.assertTrue(is_healthy(classification), gateway_id)
        nisar_outage = classify_result(
            http_status=502,
            location=None,
            content_type="text/html",
            body=b"bad gateway",
            error_kind=None,
            gateway=by_id["asf-nisar"],
        )
        self.assertEqual(nisar_outage, "gateway_error")


class RollupTests(unittest.TestCase):
    def test_single_vantage_keeps_its_own_state(self):
        self.assertEqual(rollup_vantage_statuses(["down"]), "down")
        self.assertEqual(rollup_vantage_statuses(["degraded"]), "degraded")
        self.assertEqual(rollup_vantage_statuses(["operational"]), "operational")

    def test_one_failing_vantage_is_regional_and_all_down_is_down(self):
        self.assertEqual(rollup_vantage_statuses(["operational", "down"]), "regional")
        self.assertEqual(rollup_vantage_statuses(["operational", "degraded"]), "regional")
        self.assertEqual(rollup_vantage_statuses(["down", "down"]), "down")
        self.assertEqual(rollup_vantage_statuses(["operational", "operational"]), "operational")
        self.assertEqual(rollup_vantage_statuses(["down", "degraded", "operational"]), "degraded")
        self.assertEqual(ecosystem_summary(["operational", "regional"]), {"status": "regional", "operational": 1, "degraded": 0, "regional": 1, "down": 0, "unknown": 0})

    def test_vantage_label_cannot_be_an_ip(self):
        with self.assertRaises(ValueError):
            normalize_vantage({"id": "us-east", "label": "203.0.113.10"})
        self.assertEqual(redact("timed out talking to 10.1.2.3"), "timed out talking to redacted")


class StateMachineTests(unittest.TestCase):
    def apply(self, status, history, snapshot, minutes):
        return apply_snapshot(status, history, snapshot, config(), now=moment(minutes))

    def test_consecutive_failures_and_reset(self):
        history: dict = {"gateways": {}}
        status, history, transitions, changed = self.apply(None, history, snap(both("ok"), minutes=0), 0)
        self.assertTrue(changed)
        self.assertEqual(transitions, [])
        edl = status["gateways"][0]
        self.assertEqual(edl["status"], "operational")
        self.assertEqual(edl["vantages"]["us-github-actions"]["consecutive_failures"], 0)

        status, history, transitions, _ = self.apply(
            status, history, snap(both("gateway_error", 502), minutes=15), 15
        )
        edl = status["gateways"][0]
        self.assertEqual(edl["status"], "degraded")
        self.assertEqual(edl["vantages"]["us-github-actions"]["consecutive_failures"], 1)
        self.assertEqual(edl["summary"], "One failed check. A single miss is not treated as an outage.")
        self.assertEqual(transitions[0]["rss"], False)
        self.assertIsNone(rss_event("operational", "degraded"))

        status, history, transitions, _ = self.apply(
            status, history, snap(both("gateway_error", 502), minutes=30), 30
        )
        self.assertEqual(status["gateways"][0]["status"], "down")
        self.assertEqual(status["gateways"][0]["vantages"]["us-github-actions"]["consecutive_failures"], 2)
        self.assertEqual(transitions[0]["kind"], "down")
        self.assertTrue(transitions[0]["rss"])

        status, history, transitions, _ = self.apply(status, history, snap(both("ok"), minutes=45), 45)
        self.assertEqual(status["gateways"][0]["status"], "operational")
        self.assertEqual(status["gateways"][0]["vantages"]["us-github-actions"]["consecutive_failures"], 0)
        self.assertEqual(transitions[0]["kind"], "recovered")
        self.assertTrue(transitions[0]["rss"])

        feed = render_rss(
            status,
            page_url="https://example.test/eo/",
            feed_url="https://example.test/eo/rss.xml",
        )
        root = ET.fromstring(feed)
        items = root.find("channel").findall("item")
        titles = [item.findtext("title") for item in items]
        self.assertEqual(
            sorted(titles),
            sorted(
                [
                    "Recovered: NASA Earthdata Login",
                    "Confirmed outage: NASA Earthdata Login",
                    "Recovered: NISAR <gateway>",
                    "Confirmed outage: NISAR <gateway>",
                ]
            ),
        )
        self.assertIn("&lt;gateway&gt;", feed)
        self.assertNotIn("<gateway>", feed)

    def test_auth_redirect_does_not_count_as_a_failure(self):
        history: dict = {"gateways": {}}
        status, history, _, _ = self.apply(
            None,
            history,
            snap([observation("edl", "ok"), observation("nisar", "gateway_error", 502)], minutes=0),
            0,
        )
        self.assertEqual(status["gateways"][1]["status"], "degraded")
        status, history, transitions, _ = self.apply(
            status,
            history,
            snap([observation("edl", "ok"), observation("nisar", "auth_redirect", 302)], minutes=15),
            15,
        )
        nisar = status["gateways"][1]
        self.assertEqual(nisar["status"], "operational")
        self.assertEqual(nisar["vantages"]["us-github-actions"]["consecutive_failures"], 0)
        self.assertEqual(nisar["vantages"]["us-github-actions"]["classification"], "auth_redirect")
        self.assertTrue(all(item["rss"] is False for item in transitions))

    def test_single_blip_recovery_stays_out_of_the_feed(self):
        history: dict = {"gateways": {}}
        status, history, _, _ = self.apply(None, history, snap(both("ok"), minutes=0), 0)
        status, history, _, _ = self.apply(
            status, history, snap(both("timeout", None), minutes=15), 15
        )
        status, history, transitions, _ = self.apply(status, history, snap(both("ok"), minutes=30), 30)
        self.assertEqual(status["gateways"][0]["status"], "operational")
        self.assertTrue(all(item["rss"] is False for item in transitions))
        feed = render_rss(status, page_url="https://example.test/eo/", feed_url="https://example.test/eo/rss.xml")
        self.assertEqual(ET.fromstring(feed).find("channel").findall("item"), [])

    def test_rate_limit_counts_as_a_failed_check(self):
        history: dict = {"gateways": {}}
        status, history, _, _ = self.apply(None, history, snap(both("ok"), minutes=0), 0)
        status, history, _, _ = self.apply(
            status, history, snap(both("rate_limited", 429), minutes=15), 15
        )
        view = status["gateways"][0]["vantages"]["us-github-actions"]
        self.assertEqual(view["classification"], "rate_limited")
        self.assertEqual(view["status"], "degraded")
        self.assertEqual(view["http_status"], 429)

    def test_regional_split_versus_global_outage(self):
        history: dict = {"gateways": {}}
        status, history, _, _ = self.apply(None, history, snap(both("ok"), minutes=0), 0)
        status, history, transitions, _ = self.apply(
            status,
            history,
            snap(both("gateway_error", 502), vantage="ca-cron", minutes=15),
            15,
        )
        edl = status["gateways"][0]
        self.assertEqual(edl["vantages"]["us-github-actions"]["status"], "operational")
        self.assertEqual(edl["vantages"]["ca-cron"]["status"], "degraded")
        self.assertEqual(edl["status"], "regional")
        self.assertIn("Canada (external cron)", edl["summary"])
        self.assertTrue(all(item["rss"] is False for item in transitions))

        status, history, transitions, _ = self.apply(
            status,
            history,
            snap(both("gateway_error", 503), vantage="ca-cron", minutes=30),
            30,
        )
        self.assertEqual(status["gateways"][0]["vantages"]["ca-cron"]["status"], "down")
        self.assertEqual(status["gateways"][0]["status"], "regional")
        self.assertTrue(all(item["rss"] is False for item in transitions))

        status, history, _, _ = self.apply(
            status, history, snap(both("gateway_error", 502), minutes=45), 45
        )
        self.assertEqual(status["gateways"][0]["vantages"]["us-github-actions"]["status"], "degraded")
        self.assertEqual(status["gateways"][0]["status"], "degraded")

        status, history, transitions, _ = self.apply(
            status, history, snap(both("gateway_error", 504), minutes=60), 60
        )
        self.assertEqual(status["gateways"][0]["status"], "down")
        self.assertEqual(status["overall"]["status"], "down")
        self.assertTrue(any(item["kind"] == "down" and item["rss"] for item in transitions))

    def test_stale_vantage_drops_out_of_the_rollup(self):
        history: dict = {"gateways": {}}
        status, history, _, _ = self.apply(None, history, snap(both("gateway_error", 502), minutes=0), 0)
        status, history, _, _ = self.apply(
            status, history, snap(both("gateway_error", 502), minutes=15), 15
        )
        self.assertEqual(status["gateways"][0]["status"], "down")
        status, history, _, _ = self.apply(
            status,
            history,
            snap(both("ok"), vantage="eu-worker", minutes=120),
            120,
        )
        edl = status["gateways"][0]
        self.assertTrue(edl["vantages"]["us-github-actions"]["stale"])
        self.assertFalse(edl["vantages"]["eu-worker"]["stale"])
        self.assertEqual(edl["status"], "operational")
        self.assertEqual(edl["summary"], "Responding as expected from EU (worker).")

    def test_duplicate_snapshot_does_not_double_count(self):
        history: dict = {"gateways": {}}
        snapshot = snap(both("ok"), minutes=0)
        status, history, _, changed = self.apply(None, history, snapshot, 0)
        self.assertTrue(changed)
        self.assertEqual(len(history["gateways"]["edl"]["us-github-actions"]), 1)
        status, history, transitions, changed = self.apply(status, history, snapshot, 0)
        self.assertFalse(changed)
        self.assertEqual(transitions, [])
        self.assertEqual(len(history["gateways"]["edl"]["us-github-actions"]), 1)

    def test_history_window_and_uptime(self):
        history: dict = {"gateways": {}}
        status = None
        for offset in range(6):
            kind = "ok" if offset != 3 else "gateway_error"
            code = 200 if kind == "ok" else 502
            status, history, _, _ = self.apply(
                status, history, snap(both(kind, code), minutes=offset * 15), offset * 15
            )
        points = history["gateways"]["edl"]["us-github-actions"]
        self.assertEqual(len(points), 5)
        view = status["gateways"][0]["vantages"]["us-github-actions"]
        self.assertEqual(view["checks_in_window"], 5)
        self.assertEqual(len(view["recent"]), 3)
        self.assertEqual(view["uptime_percent"], 80.0)

    def test_replay_rebuilds_status_from_history(self):
        history: dict = {"gateways": {}}
        status, history, _, _ = self.apply(None, history, snap(both("ok"), minutes=0), 0)
        rebuilt, history, _, changed = apply_snapshot(
            {"gateways": [], "transitions": [], "vantages": {}},
            history,
            snap(both("ok"), minutes=0),
            config(),
            now=moment(0),
        )
        self.assertTrue(changed)
        self.assertEqual(len(history["gateways"]["edl"]["us-github-actions"]), 1)
        self.assertEqual(rebuilt["gateways"][0]["status"], "operational")


if __name__ == "__main__":
    unittest.main()
