"""Parse newest-granule timestamps from public STAC and CMR search responses.

Network I/O stays in probe.py. These helpers only read JSON, drop timestamps
that sit in the future, and classify age against per-stream thresholds.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from status_logic import format_utc, parse_utc

FRESHNESS_STATES = ("fresh", "delayed", "stale", "error")
STAC_TIME_FIELDS = ("datetime", "start_datetime")
STAC_PUBLISHED_FIELDS = ("published", "created")
STAC_UPDATED_FIELDS = ("updated",)


def parse_optional_utc(value: object) -> datetime | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        return None
    try:
        return parse_utc(value)
    except ValueError:
        return None


def is_future(moment: datetime, now: datetime) -> bool:
    return moment > now


def age_hours(moment: datetime, now: datetime) -> float:
    seconds = max(0.0, (now - moment).total_seconds())
    return round(seconds / 3600.0, 2)


def classify_age(age: float | None, fresh_hours: float, stale_hours: float) -> str:
    if age is None:
        return "error"
    if age <= float(fresh_hours):
        return "fresh"
    if age <= float(stale_hours):
        return "delayed"
    return "stale"


def _clean_stamp(moment: datetime | None, now: datetime) -> str | None:
    if moment is None or is_future(moment, now):
        return None
    return format_utc(moment)


def _candidate(
    *,
    granule_id: str | None,
    acquired: datetime | None,
    published: datetime | None,
    updated: datetime | None,
    now: datetime,
) -> dict | None:
    if acquired is None or is_future(acquired, now):
        return None
    return {
        "granule_id": granule_id,
        "latest_datetime": format_utc(acquired),
        "published": _clean_stamp(published, now),
        "updated": _clean_stamp(updated, now),
        "acquired": acquired,
    }


def _newest(candidates: list[dict]) -> dict | None:
    if not candidates:
        return None
    winner = max(candidates, key=lambda item: item["acquired"])
    return {
        "granule_id": winner.get("granule_id"),
        "latest_datetime": winner["latest_datetime"],
        "published": winner.get("published"),
        "updated": winner.get("updated"),
    }


def parse_stac_features(payload: dict, now: datetime) -> dict | None:
    features = payload.get("features")
    if not isinstance(features, list):
        raise ValueError("STAC search did not return a FeatureCollection")
    candidates: list[dict] = []
    for feature in features:
        if not isinstance(feature, dict):
            continue
        props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        acquired = None
        for field in STAC_TIME_FIELDS:
            acquired = parse_optional_utc(props.get(field))
            if acquired is not None:
                break
        published = None
        for field in STAC_PUBLISHED_FIELDS:
            published = parse_optional_utc(props.get(field))
            if published is not None:
                break
        updated = None
        for field in STAC_UPDATED_FIELDS:
            updated = parse_optional_utc(props.get(field))
            if updated is not None:
                break
        item = _candidate(
            granule_id=None if feature.get("id") in (None, "") else str(feature.get("id")),
            acquired=acquired,
            published=published,
            updated=updated,
            now=now,
        )
        if item:
            candidates.append(item)
    return _newest(candidates)


def parse_cmr_granules(payload: dict, now: datetime) -> dict | None:
    feed = payload.get("feed")
    if not isinstance(feed, dict):
        raise ValueError("CMR search did not return a feed")
    entries = feed.get("entry")
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        raise ValueError("CMR feed entries must be a list")
    candidates: list[dict] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        acquired = parse_optional_utc(entry.get("time_start"))
        published = parse_optional_utc(entry.get("published") or entry.get("created"))
        updated = parse_optional_utc(entry.get("updated"))
        granule_id = entry.get("producer_granule_id") or entry.get("title") or entry.get("id")
        item = _candidate(
            granule_id=None if granule_id in (None, "") else str(granule_id),
            acquired=acquired,
            published=published,
            updated=updated,
            now=now,
        )
        if item:
            candidates.append(item)
    return _newest(candidates)


def parse_freshness_body(parser: str, body: bytes, now: datetime) -> dict | None:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"freshness response is not JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("freshness response must be a JSON object")
    if parser == "stac":
        return parse_stac_features(payload, now)
    if parser == "cmr":
        return parse_cmr_granules(payload, now)
    raise ValueError(f"unknown freshness parser {parser}")


def freshness_rss_event(previous: str | None, current: str) -> str | None:
    """RSS stays quiet unless a stream becomes stale or recovers from stale."""
    if not previous or previous == current:
        return None
    if current == "stale":
        return "stale"
    if previous == "stale" and current in {"fresh", "delayed"}:
        return "freshness_recovered"
    return None


def freshness_summary(streams: list[dict]) -> dict:
    counts = {key: 0 for key in FRESHNESS_STATES}
    for stream in streams:
        status = stream.get("status")
        counts[status if status in counts else "error"] += 1
    if counts["stale"]:
        headline = "stale"
    elif counts["error"]:
        headline = "error"
    elif counts["delayed"]:
        headline = "delayed"
    elif streams:
        headline = "fresh"
    else:
        headline = "unknown"
    return {"status": headline, **counts}


def stream_summary(status: str, age: float | None, name: str) -> str:
    if status == "fresh":
        return f"Newest {name} granule is within the expected publishing window."
    if status == "delayed":
        shown = "unknown" if age is None else f"{age:.1f}h"
        return f"Newest {name} granule is {shown} old, later than the usual cadence."
    if status == "stale":
        shown = "unknown" if age is None else f"{age:.1f}h"
        return (
            f"Newest {name} granule is {shown} old. The catalog is reachable, "
            "but publishing looks stalled."
        )
    return f"The {name} freshness search did not return a usable granule timestamp."
