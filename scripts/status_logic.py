"""Status rules for the EO gateway monitor.

Network I/O lives in probe.py. Everything here is deterministic:

- ``ok`` and ``auth_redirect`` are healthy. A protected gateway that redirects
  to its login host is up.
- Any other class is a failed check. One failure is ``degraded``. Two or more
  consecutive failures are ``down``. A healthy check resets the streak.
- With two or more fresh vantages, exactly one failing vantage is ``regional``.
  The gateway is ``down`` only when every fresh vantage is ``down``.
- RSS entries are written only for a transition to ``down`` and for a return
  from ``down`` to ``operational``. Freshness entries are written when a
  stream becomes ``stale``, and when a stale stream recovers.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from email.utils import format_datetime
from urllib.parse import urlparse
from xml.sax.saxutils import escape as xml_escape

SCHEMA_VERSION = 1
DEFAULT_HISTORY_LIMIT = 672
DEFAULT_SPARK = 48
DEFAULT_CADENCE_MINUTES = 15
STALE_INTERVALS = 4
MAX_TRANSITIONS = 100

HEALTHY_CLASSIFICATIONS = frozenset({"ok", "auth_redirect"})
FAILURE_CLASSIFICATIONS = frozenset(
    {
        "rate_limited",
        "gateway_error",
        "timeout",
        "tls_error",
        "connection_error",
        "unexpected_status",
    }
)
KNOWN_CLASSIFICATIONS = HEALTHY_CLASSIFICATIONS | FAILURE_CLASSIFICATIONS
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
OVERALL_STATES = ("operational", "degraded", "regional", "down", "unknown")
DEFAULT_DOMAIN = "eo"
DEFAULT_DOMAINS = (
    {"id": "eo", "title": "Earth Observation"},
    {"id": "bathymetry", "title": "Bathymetry"},
)

_VANTAGE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_PRIVATE_IP = re.compile(
    r"\b(?:(?:10|127)\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3})\b"
)
_PRIVATE_IPV6 = re.compile(r"\b(?:fe80:[0-9a-f:]+|f[cd][0-9a-f]{2}:[0-9a-f:]+)\b", re.I)
_BARE_IPV4 = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(value: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timestamp must be a string")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def redact(message: str | None, limit: int = 240) -> str | None:
    """Drop private addresses and collapse whitespace. Never store raw IPs."""
    if message is None:
        return None
    text = _PRIVATE_IPV6.sub("redacted", _PRIVATE_IP.sub("redacted", str(message)))
    text = " ".join(text.split())
    if len(text) > limit:
        return text[: limit - 1] + "…"
    return text


def is_healthy(classification: str) -> bool:
    return classification in HEALTHY_CLASSIFICATIONS


def status_from_failures(consecutive_failures: int) -> str:
    if consecutive_failures <= 0:
        return "operational"
    if consecutive_failures == 1:
        return "degraded"
    return "down"


def trailing_failures(points: list[dict]) -> int:
    count = 0
    for point in reversed(points):
        if point.get("healthy"):
            return count
        count += 1
    return count


def rollup_vantage_statuses(statuses: list[str]) -> str:
    """Combine fresh per-vantage states into one gateway state.

    A single vantage keeps its own state, because a regional split cannot be
    seen from one network. With two or more, one failing vantage is regional,
    and the gateway is down only when every vantage is down.
    """
    if not statuses:
        return "unknown"
    if len(statuses) == 1:
        return statuses[0]
    failing = [status for status in statuses if status != "operational"]
    if not failing:
        return "operational"
    if len(failing) == 1:
        return "regional"
    if all(status == "down" for status in statuses):
        return "down"
    return "degraded"


def gateway_domain(gateway: dict | None) -> str:
    """Return the tab/domain id. Missing values stay on Earth Observation."""
    if not isinstance(gateway, dict):
        return DEFAULT_DOMAIN
    domain = str(gateway.get("domain") or DEFAULT_DOMAIN).strip().lower()
    return domain or DEFAULT_DOMAIN


def gateways_for_domain(gateways: list[dict], domain: str) -> list[dict]:
    wanted = str(domain or DEFAULT_DOMAIN).strip().lower() or DEFAULT_DOMAIN
    return [gateway for gateway in gateways if gateway_domain(gateway) == wanted]


def configured_domains(config: dict) -> list[dict]:
    domains = []
    for item in config.get("domains") or []:
        if isinstance(item, dict) and item.get("id"):
            domains.append(
                {
                    "id": str(item["id"]).strip().lower(),
                    "title": item.get("title") or item["id"],
                }
            )
    return domains or [dict(item) for item in DEFAULT_DOMAINS]


def domain_summaries(gateways: list[dict], domains: list[dict] | None = None) -> dict:
    known = [item["id"] for item in (domains or []) if item.get("id")]
    buckets: dict[str, list[str]] = {domain_id: [] for domain_id in known}
    for gateway in gateways:
        domain = gateway_domain(gateway)
        buckets.setdefault(domain, []).append(gateway.get("status") or "unknown")
    return {domain: ecosystem_summary(statuses) for domain, statuses in buckets.items()}


def ecosystem_summary(statuses: list[str]) -> dict:
    counts = {key: 0 for key in OVERALL_STATES}
    for status in statuses:
        counts[status if status in counts else "unknown"] += 1
    if counts["down"]:
        headline = "down"
    elif counts["regional"]:
        headline = "regional"
    elif counts["degraded"]:
        headline = "degraded"
    elif counts["unknown"]:
        headline = "unknown"
    else:
        headline = "operational"
    return {"status": headline, **counts}


def rss_event(previous: str | None, current: str) -> str | None:
    """Return an RSS kind, or None when the feed should stay quiet."""
    if not previous or previous == current:
        return None
    if current == "down":
        return "down"
    if previous == "down" and current == "operational":
        return "recovered"
    return None


def host_matches(location: str | None, hosts: list[str]) -> bool:
    if not location or not hosts:
        return False
    host = (urlparse(location).hostname or "").lower().rstrip(".")
    allowed = {item.lower().rstrip(".") for item in hosts}
    return host in allowed


def looks_like_json(content_type: str | None, body: bytes | None) -> bool:
    if content_type and "json" in content_type.lower():
        return True
    if not body:
        return False
    return body.lstrip()[:1] in (b"{", b"[")


def classify_result(
    *,
    http_status: int | None,
    location: str | None,
    content_type: str | None,
    body: bytes | None,
    error_kind: str | None,
    gateway: dict,
) -> str:
    """Map one probe observation to a failure class.

    HTTP 5xx is always a gateway error, including 502/503/504, even if a
    config mistakenly lists that code as expected. HTTP 429 is always rate
    limiting. Expected redirects to the configured login host are healthy.
    """
    if error_kind == "timeout":
        return "timeout"
    if error_kind == "tls_error":
        return "tls_error"
    if error_kind:
        return "connection_error"
    if http_status == 429:
        return "rate_limited"
    if http_status is not None and 500 <= http_status <= 599:
        return "gateway_error"

    expected = set(gateway.get("expected_statuses") or [])
    hosts = list(gateway.get("auth_redirect_hosts") or [])
    if http_status in REDIRECT_STATUSES:
        expects_redirect = bool(expected & REDIRECT_STATUSES)
        if expects_redirect and (not hosts or host_matches(location, hosts)):
            return "auth_redirect"
        return "unexpected_status"
    if http_status is not None and http_status in expected and 200 <= http_status <= 299:
        if gateway.get("expect_json") and not looks_like_json(content_type, body):
            return "unexpected_status"
        return "ok"
    return "unexpected_status"


def normalize_vantage(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("vantage must be an object")
    vantage_id = str(raw.get("id") or "").strip().lower()
    if not _VANTAGE_ID.fullmatch(vantage_id):
        raise ValueError(
            "vantage id must be a short lowercase token such as us-github-actions"
        )
    label = str(raw.get("label") or vantage_id).strip()
    if not label or _BARE_IPV4.fullmatch(label):
        raise ValueError("vantage label must be a place name, not an IP address")
    region = raw.get("region")
    country = raw.get("country")
    return {
        "id": vantage_id,
        "label": label[:80],
        "region": None if region in (None, "") else str(region)[:32],
        "country": None if country in (None, "") else str(country)[:8],
    }


def normalize_result(raw: dict) -> dict:
    classification = raw.get("classification")
    if classification not in KNOWN_CLASSIFICATIONS:
        classification = "unexpected_status"
    http_status = raw.get("http_status")
    if http_status is not None and http_status != "":
        http_status = int(http_status)
    else:
        http_status = None
    latency = raw.get("latency_ms")
    if latency is not None and latency != "":
        latency = max(0, int(latency))
    else:
        latency = None
    return {
        "id": str(raw["id"]),
        "classification": classification,
        "http_status": http_status,
        "latency_ms": latency,
        "error": redact(raw.get("error")),
    }


def gateway_summary(status: str, views: list[dict]) -> str:
    active = [view for view in views if not view.get("stale")]
    failing = [view for view in active if view.get("status") != "operational"]
    if status == "operational":
        if len(active) == 1:
            return f"Responding as expected from {active[0].get('label')}."
        if len(active) > 1:
            return "Responding as expected from every active vantage."
        return "No fresh check from an active vantage."
    if status == "unknown":
        return "No fresh check from an active vantage."
    if status == "regional":
        where = failing[0].get("label") if failing else "one vantage"
        return (
            f"Failing only from {where}. Other vantages are responding, "
            "so this looks regional rather than global."
        )
    if status == "degraded" and len(active) <= 1:
        return "One failed check. A single miss is not treated as an outage."
    if status == "degraded":
        return (
            "More than one vantage is failing, and at least one vantage "
            "is still responding."
        )
    if status == "down" and len(active) <= 1:
        return "Two or more failed checks in a row."
    if status == "down":
        return "Failing from every active vantage."
    return "No fresh check from an active vantage."


def _public_vantage_view(state: dict, reg: dict, stale: bool, spark: int) -> dict:
    recent = list(state.get("recent") or [])[-spark:]
    return {
        "label": reg.get("label") or reg.get("id"),
        "region": reg.get("region"),
        "country": reg.get("country"),
        "status": state.get("status"),
        "classification": state.get("classification"),
        "http_status": state.get("http_status"),
        "latency_ms": state.get("latency_ms"),
        "checked_at": state.get("checked_at"),
        "consecutive_failures": int(state.get("consecutive_failures") or 0),
        "healthy": bool(state.get("healthy")),
        "error": state.get("error"),
        "uptime_percent": state.get("uptime_percent"),
        "checks_in_window": int(state.get("checks_in_window") or 0),
        "stale": stale,
        "recent": recent,
    }


def _registry_entry(vantage: dict, last_seen: str | None) -> dict:
    return {
        "id": vantage["id"],
        "label": vantage["label"],
        "region": vantage.get("region"),
        "country": vantage.get("country"),
        "last_seen": last_seen,
    }


def snapshot_already_applied(status: dict, history: dict, snapshot: dict, config: dict) -> bool:
    vantage = normalize_vantage(snapshot["vantage"])
    checked_at = format_utc(parse_utc(snapshot["checked_at"]))
    known = {gateway["id"] for gateway in config.get("gateways") or []}
    ids = [
        str(item["id"])
        for item in snapshot.get("results") or []
        if isinstance(item, dict) and item.get("id") in known
    ]
    if not ids:
        return False
    previous = {
        gateway["id"]: gateway
        for gateway in (status or {}).get("gateways") or []
        if isinstance(gateway, dict) and gateway.get("id")
    }
    hist_gateways = (history or {}).get("gateways") or {}
    for gateway_id in ids:
        points = (hist_gateways.get(gateway_id) or {}).get(vantage["id"]) or []
        state = ((previous.get(gateway_id) or {}).get("vantages") or {}).get(vantage["id"]) or {}
        if not points or points[-1].get("checked_at") != checked_at:
            return False
        if state.get("checked_at") != checked_at:
            return False
    freshness_results = [
        item
        for item in snapshot.get("freshness") or []
        if isinstance(item, dict) and item.get("id")
    ]
    if freshness_results:
        known_streams = {
            stream["id"] for stream in config.get("freshness") or [] if stream.get("id")
        }
        hist_freshness = (history or {}).get("freshness") or {}
        previous_streams = {
            stream["id"]: stream
            for stream in ((status or {}).get("freshness") or {}).get("streams") or []
            if isinstance(stream, dict) and stream.get("id")
        }
        matched = False
        for item in freshness_results:
            stream_id = str(item["id"])
            if known_streams and stream_id not in known_streams:
                continue
            matched = True
            points = hist_freshness.get(stream_id) or []
            state = previous_streams.get(stream_id) or {}
            if not points or points[-1].get("checked_at") != checked_at:
                return False
            if state.get("checked_at") != checked_at:
                return False
        if not matched:
            return False
    return True


def apply_snapshot(
    status: dict | None,
    history: dict | None,
    snapshot: dict,
    config: dict,
    now: datetime | None = None,
) -> tuple[dict, dict, list[dict], bool]:
    """Fold one vantage snapshot into the status and history documents.

    History is updated in place. The returned status document is new.
    The boolean is false when this snapshot was already applied.
    """
    status = status or {}
    history = history if isinstance(history, dict) else {}
    if snapshot_already_applied(status, history, snapshot, config):
        return status, history, [], False

    now = now or utc_now()
    vantage = normalize_vantage(snapshot["vantage"])
    checked_at = format_utc(parse_utc(snapshot["checked_at"]))
    limit = int(config.get("history_limit_per_vantage", DEFAULT_HISTORY_LIMIT))
    spark = int(config.get("spark_points", DEFAULT_SPARK))
    cadence = int(config.get("cadence_minutes", DEFAULT_CADENCE_MINUTES))
    stale_seconds = cadence * STALE_INTERVALS * 60
    known = {gateway["id"] for gateway in config["gateways"]}

    results: dict[str, dict] = {}
    for raw in snapshot.get("results") or []:
        if not isinstance(raw, dict) or raw.get("id") not in known:
            continue
        results[str(raw["id"])] = normalize_result(raw)

    registry: dict[str, dict] = {}
    for key, value in (status.get("vantages") or {}).items():
        if isinstance(value, dict):
            registry[key] = _registry_entry(
                {
                    "id": value.get("id", key),
                    "label": value.get("label") or key,
                    "region": value.get("region"),
                    "country": value.get("country"),
                },
                value.get("last_seen"),
            )
    registry[vantage["id"]] = _registry_entry(vantage, checked_at)

    previous_gateways = {
        gateway["id"]: gateway
        for gateway in status.get("gateways") or []
        if isinstance(gateway, dict) and gateway.get("id")
    }
    hist_gateways = history.get("gateways")
    if not isinstance(hist_gateways, dict):
        hist_gateways = {}
    history["gateways"] = hist_gateways

    new_transitions: list[dict] = []
    new_gateways: list[dict] = []
    for gateway in config["gateways"]:
        gateway_id = gateway["id"]
        previous = previous_gateways.get(gateway_id) or {}
        previous_views = previous.get("vantages") or {}
        stored = hist_gateways.get(gateway_id)
        if not isinstance(stored, dict):
            stored = {}
        hist_gateways[gateway_id] = stored
        states: dict[str, dict] = {}
        for vantage_id, prev_state in previous_views.items():
            if isinstance(prev_state, dict) and prev_state.get("checked_at"):
                states[vantage_id] = prev_state

        result = results.get(gateway_id)
        if result is not None:
            existing = list(stored.get(vantage["id"]) or [])
            healthy = is_healthy(result["classification"])
            point = {
                "checked_at": checked_at,
                "classification": result["classification"],
                "http_status": result["http_status"],
                "latency_ms": result["latency_ms"],
                "healthy": healthy,
            }
            if existing and existing[-1].get("checked_at") == checked_at:
                points = existing
            else:
                points = (existing + [point])[-limit:]
            stored[vantage["id"]] = points
            failures = trailing_failures(points)
            last = points[-1]
            uptime = round(
                100.0 * sum(1 for item in points if item.get("healthy")) / len(points),
                2,
            )
            states[vantage["id"]] = {
                "status": status_from_failures(failures),
                "classification": last.get("classification"),
                "http_status": last.get("http_status"),
                "latency_ms": last.get("latency_ms"),
                "checked_at": last.get("checked_at"),
                "consecutive_failures": failures,
                "healthy": bool(last.get("healthy")),
                "error": result["error"],
                "uptime_percent": uptime,
                "checks_in_window": len(points),
                "recent": points[-spark:],
            }

        published: dict[str, dict] = {}
        active_statuses: list[str] = []
        for reg_id, reg in registry.items():
            state = states.get(reg_id)
            if not state:
                continue
            age = max(0.0, (now - parse_utc(state["checked_at"])).total_seconds())
            stale = age > stale_seconds
            view = _public_vantage_view(state, reg, stale, spark)
            published[reg_id] = view
            if not stale:
                active_statuses.append(view["status"])

        overall = rollup_vantage_statuses(active_statuses)
        summary = gateway_summary(overall, list(published.values()))
        previous_overall = previous.get("status") if previous else None
        if previous and previous_overall and previous_overall != overall:
            kind = rss_event(previous_overall, overall)
            new_transitions.append(
                {
                    "id": f"{gateway_id}-{checked_at}-{overall}",
                    "gateway_id": gateway_id,
                    "gateway_name": gateway["name"],
                    "from_status": previous_overall,
                    "to_status": overall,
                    "at": checked_at,
                    "vantage_id": vantage["id"],
                    "rss": kind is not None,
                    "kind": kind,
                    "summary": summary,
                }
            )
        new_gateways.append(
            {
                "id": gateway_id,
                "name": gateway["name"],
                "group": gateway["group"],
                "domain": gateway_domain(gateway),
                "provider": gateway["provider"],
                "url": gateway["url"],
                "description": gateway.get("description") or "",
                "status": overall,
                "summary": summary,
                "vantages": published,
            }
        )

    for gateway_id in list(hist_gateways):
        if gateway_id not in known:
            del hist_gateways[gateway_id]

    freshness_doc, freshness_transitions = apply_freshness(
        status,
        history,
        snapshot,
        config,
        checked_at=checked_at,
        now=now,
        limit=limit,
    )
    new_transitions.extend(freshness_transitions)

    transitions = []
    seen = set()
    for item in list(status.get("transitions") or []) + new_transitions:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id") or "")
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        transitions.append(item)
    transitions = transitions[-MAX_TRANSITIONS:]

    history["schema_version"] = SCHEMA_VERSION
    history["retention_per_vantage"] = limit
    domains = configured_domains(config)
    new_status = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": format_utc(now),
        "cadence_minutes": cadence,
        "stale_after_minutes": cadence * STALE_INTERVALS,
        "history_limit_per_vantage": limit,
        "page_url": config.get("page_url"),
        "feed_url": config.get("feed_url"),
        "domains": domains,
        "groups": list(config.get("groups") or []),
        "overall": ecosystem_summary([gateway["status"] for gateway in new_gateways]),
        "overall_by_domain": domain_summaries(new_gateways, domains),
        "vantages": registry,
        "gateways": new_gateways,
        "transitions": transitions,
    }
    if freshness_doc is not None:
        new_status["freshness"] = freshness_doc
    elif isinstance(status.get("freshness"), dict):
        new_status["freshness"] = status["freshness"]
    return new_status, history, new_transitions, True


def apply_freshness(
    status: dict,
    history: dict,
    snapshot: dict,
    config: dict,
    *,
    checked_at: str,
    now: datetime,
    limit: int,
) -> tuple[dict | None, list[dict]]:
    """Fold catalog freshness observations into status and history.

    Gateway-only snapshots leave the previous freshness section untouched.
    """
    from freshness import (
        age_hours,
        classify_age,
        freshness_rss_event,
        freshness_summary,
        parse_optional_utc,
        stream_summary,
    )

    streams_cfg = [item for item in config.get("freshness") or [] if isinstance(item, dict) and item.get("id")]
    raw_results = [
        item for item in snapshot.get("freshness") or [] if isinstance(item, dict) and item.get("id")
    ]
    if not streams_cfg:
        history.pop("freshness", None)
        return None, []
    if not raw_results:
        previous = status.get("freshness")
        return previous if isinstance(previous, dict) else None, []

    known = {stream["id"]: stream for stream in streams_cfg}
    results = {str(item["id"]): item for item in raw_results if str(item["id"]) in known}
    previous_streams = {
        stream["id"]: stream
        for stream in ((status.get("freshness") or {}).get("streams") or [])
        if isinstance(stream, dict) and stream.get("id")
    }
    stored = history.get("freshness")
    if not isinstance(stored, dict):
        stored = {}
    history["freshness"] = stored

    published: list[dict] = []
    transitions: list[dict] = []
    checked_moment = parse_utc(checked_at)
    for stream in streams_cfg:
        stream_id = stream["id"]
        previous = previous_streams.get(stream_id) or {}
        result = results.get(stream_id)
        if result is None:
            if previous:
                published.append(previous)
            continue

        latest = parse_optional_utc(result.get("latest_datetime"))
        published_at = parse_optional_utc(result.get("published"))
        updated_at = parse_optional_utc(result.get("updated"))
        if published_at is not None and published_at > checked_moment:
            published_at = None
        if updated_at is not None and updated_at > checked_moment:
            updated_at = None
        error = redact(result.get("error"))
        age = None
        granule_status = "error"
        if latest is not None and latest <= checked_moment and not error:
            age = age_hours(latest, checked_moment)
            granule_status = classify_age(
                age,
                float(stream.get("fresh_hours", 36)),
                float(stream.get("stale_hours", 72)),
            )
        elif latest is not None and latest > checked_moment and not error:
            error = "newest granule timestamp is in the future"
        elif not error:
            error = "no valid granule timestamp"

        point = {
            "checked_at": checked_at,
            "status": granule_status,
            "age_hours": age,
            "latest_datetime": None if latest is None else format_utc(latest),
            "granule_id": result.get("granule_id"),
        }
        existing = list(stored.get(stream_id) or [])
        if existing and existing[-1].get("checked_at") == checked_at:
            points = existing
        else:
            points = (existing + [point])[-limit:]
        stored[stream_id] = points
        last = points[-1]
        view = {
            "id": stream_id,
            "name": stream["name"],
            "provider": stream["provider"],
            "collection": stream.get("collection") or "",
            "url": stream.get("url"),
            "source_url": stream.get("source_url") or stream.get("url"),
            "description": stream.get("description") or "",
            "status": last.get("status") or granule_status,
            "age_hours": last.get("age_hours"),
            "latest_datetime": last.get("latest_datetime"),
            "published": None if published_at is None else format_utc(published_at),
            "updated": None if updated_at is None else format_utc(updated_at),
            "granule_id": last.get("granule_id"),
            "fresh_hours": stream.get("fresh_hours"),
            "stale_hours": stream.get("stale_hours"),
            "http_status": result.get("http_status"),
            "latency_ms": result.get("latency_ms"),
            "checked_at": last.get("checked_at"),
            "error": error,
            "summary": stream_summary(
                last.get("status") or granule_status,
                last.get("age_hours"),
                stream["name"],
            ),
        }
        previous_status = previous.get("status") if previous else None
        if previous and previous_status and previous_status != view["status"]:
            kind = freshness_rss_event(previous_status, view["status"])
            transitions.append(
                {
                    "id": f"freshness-{stream_id}-{checked_at}-{view['status']}",
                    "kind": kind,
                    "rss": kind is not None,
                    "stream_id": stream_id,
                    "gateway_id": stream_id,
                    "gateway_name": f"{stream['name']} ({stream['provider']})",
                    "from_status": previous_status,
                    "to_status": view["status"],
                    "at": checked_at,
                    "summary": view["summary"],
                }
            )
        published.append(view)

    for stream_id in list(stored):
        if stream_id not in known:
            del stored[stream_id]

    return {
        "checked_at": checked_at,
        "overall": freshness_summary(published),
        "streams": published,
    }, transitions


def _xml(value: object) -> str:
    return xml_escape(str(value), {'"': "&quot;", "'": "&apos;"})


def render_rss(status: dict, *, page_url: str, feed_url: str, title: str = "EO Gateway Status") -> str:
    generated = status.get("generated_at")
    try:
        last_build = format_datetime(parse_utc(generated)) if generated else format_datetime(utc_now())
    except ValueError:
        last_build = format_datetime(utc_now())
    description = (
        "Incident feed for open Earth Observation data gateways. "
        "An entry is published when a gateway becomes down, when a confirmed "
        "outage returns to operational, when a data stream becomes stale, or "
        "when a stale stream recovers. Single-check blips and regional splits "
        "are omitted."
    )
    items: list[str] = []
    for transition in reversed(status.get("transitions") or []):
        if not transition.get("rss"):
            continue
        name = transition.get("gateway_name") or transition.get("gateway_id")
        kind = transition.get("kind")
        if kind == "recovered":
            item_title = f"Recovered: {name}"
        elif kind == "stale":
            item_title = f"Data stale: {name}"
        elif kind == "freshness_recovered":
            item_title = f"Freshness recovered: {name}"
        else:
            item_title = f"Confirmed outage: {name}"
        guid = f"{page_url}#{transition.get('id')}"
        summary = transition.get("summary") or ""
        detail = (
            f"{name} changed from {transition.get('from_status')} to "
            f"{transition.get('to_status')}. {summary}"
        ).strip()
        try:
            pub_date = format_datetime(parse_utc(transition["at"]))
        except (ValueError, KeyError):
            pub_date = last_build
        items.append(
            "\n".join(
                [
                    "<item>",
                    f"<title>{_xml(item_title)}</title>",
                    f"<link>{_xml(page_url)}</link>",
                    f'<guid isPermaLink="false">{_xml(guid)}</guid>',
                    f"<pubDate>{pub_date}</pubDate>",
                    f"<description>{_xml(detail)}</description>",
                    "</item>",
                ]
            )
        )
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
        "<channel>",
        f"<title>{_xml(title)}</title>",
        f"<link>{_xml(page_url)}</link>",
        f"<description>{_xml(description)}</description>",
        "<language>en-us</language>",
        f"<lastBuildDate>{last_build}</lastBuildDate>",
        f'<atom:link href="{_xml(feed_url)}" rel="self" type="application/rss+xml"/>',
        "<generator>eo-gateway-status/1.0</generator>",
        "<ttl>15</ttl>",
        *items,
        "</channel>",
        "</rss>",
        "",
    ]
    return "\n".join(lines)
