#!/usr/bin/env python3
"""Probe every configured gateway once from a single vantage.

One GET per gateway, no retries, no large downloads. The body is capped and
redirects are not followed, so a 302 or 307 to Earthdata Login stays visible.
"""

from __future__ import annotations

import argparse
import http.client
import socket
import ssl
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

from freshness import parse_freshness_body
from status_logic import (
    apply_snapshot,
    classify_result,
    format_utc,
    is_healthy,
    normalize_vantage,
    redact,
    render_rss,
    utc_now,
)
from store import ROOT, dump_json, load_json, load_state, persist, write_text_atomic


def elapsed_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))


def transport_failure(kind: str, exc: BaseException, started: float) -> dict:
    return {
        "http_status": None,
        "location": None,
        "content_type": None,
        "body": b"",
        "error_kind": kind,
        "error": redact(f"{kind.replace('_', ' ')}: {exc}"),
        "latency_ms": elapsed_ms(started),
    }


def probe_url(
    url: str,
    *,
    timeout: float,
    max_body: int,
    user_agent: str,
    allow_http: bool = False,
) -> dict:
    """Perform one read-only request. Redirects are not followed."""
    started = time.perf_counter()
    parsed = urlparse(url)
    if parsed.scheme == "https":
        connection_class = http.client.HTTPSConnection
    elif parsed.scheme == "http" and allow_http:
        connection_class = http.client.HTTPConnection
    else:
        return transport_failure(
            "connection_error",
            ValueError("only https probes are allowed"),
            started,
        )
    host = parsed.hostname
    if not host:
        return transport_failure(
            "connection_error",
            ValueError("probe URL is missing a host"),
            started,
        )
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    kwargs = {"timeout": timeout}
    if connection_class is http.client.HTTPSConnection:
        kwargs["context"] = ssl.create_default_context()
    connection = connection_class(host, port, **kwargs)
    try:
        connection.request(
            "GET",
            path,
            headers={
                "User-Agent": user_agent,
                "Accept": "application/json, text/plain, */*;q=0.1",
                "Connection": "close",
            },
        )
        response = connection.getresponse()
        body = response.read(max_body)
        location = response.getheader("Location")
        if location:
            location = urljoin(url, location.strip())
        return {
            "http_status": response.status,
            "location": location,
            "content_type": response.getheader("Content-Type"),
            "body": body,
            "error_kind": None,
            "error": None,
            "latency_ms": elapsed_ms(started),
        }
    except (TimeoutError, socket.timeout) as exc:
        return transport_failure("timeout", exc, started)
    except ssl.SSLError as exc:
        return transport_failure("tls_error", exc, started)
    except (http.client.HTTPException, OSError) as exc:
        return transport_failure("connection_error", exc, started)
    finally:
        connection.close()


def probe_gateway(gateway: dict, *, timeout: float, max_body: int, user_agent: str) -> dict:
    measured = probe_url(
        gateway["url"],
        timeout=timeout,
        max_body=max_body,
        user_agent=user_agent,
    )
    classification = classify_result(
        http_status=measured["http_status"],
        location=measured["location"],
        content_type=measured["content_type"],
        body=measured["body"],
        error_kind=measured["error_kind"],
        gateway=gateway,
    )
    return {
        "id": gateway["id"],
        "classification": classification,
        "http_status": measured["http_status"],
        "latency_ms": measured["latency_ms"],
        "healthy": is_healthy(classification),
        "error": measured["error"],
    }


def probe_freshness_stream(
    stream: dict,
    *,
    timeout: float,
    max_body: int,
    user_agent: str,
    now,
) -> dict:
    """Search one public catalog for the newest granule. Read-only GET, no auth."""
    measured = probe_url(
        stream["url"],
        timeout=timeout,
        max_body=max_body,
        user_agent=user_agent,
    )
    result = {
        "id": stream["id"],
        "http_status": measured["http_status"],
        "latency_ms": measured["latency_ms"],
        "granule_id": None,
        "latest_datetime": None,
        "published": None,
        "updated": None,
        "error": measured["error"],
    }
    if measured["error_kind"]:
        result["error"] = measured["error"] or measured["error_kind"]
        return result
    if measured["http_status"] != 200:
        result["error"] = f"HTTP {measured['http_status']}"
        return result
    body = measured["body"] or b""
    if len(body) >= max_body:
        result["error"] = "freshness response exceeded the body cap"
        return result
    try:
        parsed = parse_freshness_body(stream.get("parser") or "stac", body, now)
    except ValueError as exc:
        result["error"] = redact(str(exc))
        return result
    if not parsed:
        result["error"] = "no valid granule timestamp"
        return result
    result.update(parsed)
    result["error"] = None
    return result


def build_snapshot(
    config: dict,
    vantage: dict,
    results: list[dict],
    checked_at: str,
    freshness: list[dict] | None = None,
) -> dict:
    snapshot = {
        "schema_version": 1,
        "generator": "eo-gateway-status/1.0",
        "vantage": vantage,
        "checked_at": checked_at,
        "results": results,
    }
    if freshness is not None:
        snapshot["freshness"] = freshness
    return snapshot


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe EO gateways from one vantage.")
    parser.add_argument("--vantage", default="us-github-actions", help="Stable vantage id.")
    parser.add_argument(
        "--vantage-label",
        default="US (GitHub Actions)",
        help="Human label. Do not pass an IP address.",
    )
    parser.add_argument("--vantage-region", default="us")
    parser.add_argument("--vantage-country", default="US")
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "gateways.json")
    parser.add_argument("--status", type=Path, default=ROOT / "data" / "status.json")
    parser.add_argument("--history", type=Path, default=ROOT / "data" / "history.json")
    parser.add_argument("--rss", type=Path, default=ROOT / "rss.xml")
    parser.add_argument("--snapshot-out", type=Path, help="Write the raw snapshot JSON here.")
    parser.add_argument(
        "--snapshot-only",
        action="store_true",
        help="Write the snapshot and do not update status, history, or RSS.",
    )
    parser.add_argument("--timeout", type=float, default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_json(args.config, {})
    if not config.get("gateways"):
        print(f"No gateways in {args.config}", file=sys.stderr)
        return 1
    vantage = normalize_vantage(
        {
            "id": args.vantage,
            "label": args.vantage_label,
            "region": args.vantage_region,
            "country": args.vantage_country,
        }
    )
    user_agent = config.get("user_agent")
    if not user_agent:
        print("config is missing user_agent", file=sys.stderr)
        return 1
    timeout = float(args.timeout if args.timeout is not None else config.get("timeout_seconds", 15))
    max_body = int(config.get("max_body_bytes", 8192))
    freshness_max_body = int(config.get("freshness_max_body_bytes", 262144))
    checked_moment = utc_now()
    checked_at = format_utc(checked_moment)
    results = []
    for gateway in config["gateways"]:
        result = probe_gateway(
            gateway,
            timeout=timeout,
            max_body=max_body,
            user_agent=user_agent,
        )
        results.append(result)
        http_status = result["http_status"] if result["http_status"] is not None else "-"
        print(
            f"{result['id']} {result['classification']} http={http_status} {result['latency_ms']}ms"
        )
    freshness_results = []
    for stream in config.get("freshness") or []:
        observed = probe_freshness_stream(
            stream,
            timeout=timeout,
            max_body=freshness_max_body,
            user_agent=user_agent,
            now=checked_moment,
        )
        freshness_results.append(observed)
        http_status = observed["http_status"] if observed["http_status"] is not None else "-"
        stamp = observed.get("latest_datetime") or "-"
        print(
            f"freshness {observed['id']} http={http_status} "
            f"{observed['latency_ms']}ms latest={stamp}"
            + (f" error={observed['error']}" if observed.get("error") else "")
        )
    snapshot = build_snapshot(
        config,
        vantage,
        results,
        checked_at,
        freshness_results if config.get("freshness") else None,
    )
    if args.snapshot_out:
        write_text_atomic(args.snapshot_out, dump_json(snapshot))
        print(f"wrote {args.snapshot_out}")
    if args.snapshot_only:
        return 0

    status, history = load_state(args.status, args.history)
    status, history, transitions, changed = apply_snapshot(status, history, snapshot, config)
    if not changed:
        print("Snapshot already applied; leaving files unchanged.")
        return 0
    page_url = config.get("page_url") or "https://radioactive4u.github.io/eo-gateway-status/"
    feed_url = config.get("feed_url") or page_url.rstrip("/") + "/rss.xml"
    rss = render_rss(status, page_url=page_url, feed_url=feed_url)
    persist(status, history, rss, args.status, args.history, args.rss)
    print(
        f"updated {args.status.name} overall={status['overall']['status']} "
        f"transitions={len(transitions)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
