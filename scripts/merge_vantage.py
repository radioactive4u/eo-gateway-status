#!/usr/bin/env python3
"""Merge a snapshot produced by another vantage into the shared status files.

External probes should run ``probe.py --snapshot-only`` and hand this script
the JSON. Snapshots carry classifications, not a pre-baked outage state: the
consecutive-failure rules run here so every vantage shares one state machine.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from status_logic import apply_snapshot, render_rss
from store import ROOT, dump_json, load_json, load_state, persist

MAX_SNAPSHOT_BYTES = 1_000_000


def fetch_snapshot(url: str, user_agent: str) -> dict:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("snapshot URL must be https")
    request = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=20) as response:
        final = response.geturl()
        if urlparse(final).scheme != "https":
            raise ValueError("snapshot URL redirected off https")
        payload = response.read(MAX_SNAPSHOT_BYTES + 1)
    if len(payload) > MAX_SNAPSHOT_BYTES:
        raise ValueError("snapshot is larger than 1 MB")
    data = json.loads(payload.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("snapshot must be a JSON object")
    return data


def load_snapshot(path: Path | None, url: str | None, user_agent: str) -> dict:
    if bool(path) == bool(url):
        raise ValueError("pass exactly one of --snapshot or --snapshot-url")
    if path:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("snapshot must be a JSON object")
        return data
    return fetch_snapshot(url or "", user_agent)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Merge an external vantage snapshot.")
    parser.add_argument("--snapshot", type=Path, help="Path to snapshot JSON.")
    parser.add_argument("--snapshot-url", help="HTTPS URL of a snapshot JSON document.")
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "gateways.json")
    parser.add_argument("--status", type=Path, default=ROOT / "data" / "status.json")
    parser.add_argument("--history", type=Path, default=ROOT / "data" / "history.json")
    parser.add_argument("--rss", type=Path, default=ROOT / "rss.xml")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_json(args.config, {})
    if not config.get("gateways"):
        print(f"No gateways in {args.config}", file=sys.stderr)
        return 1
    user_agent = config.get(
        "user_agent",
        "eo-gateway-status/1.0 (+https://github.com/radioactive4u/eo-gateway-status)",
    )
    try:
        snapshot = load_snapshot(args.snapshot, args.snapshot_url, user_agent)
    except (OSError, ValueError, json.JSONDecodeError, urllib.error.URLError) as exc:
        print(f"Could not read snapshot: {exc}", file=sys.stderr)
        return 1
    known = {gateway["id"] for gateway in config["gateways"]}
    for result in snapshot.get("results") or []:
        gateway_id = result.get("id") if isinstance(result, dict) else None
        if gateway_id and gateway_id not in known:
            print(f"ignoring unknown gateway {gateway_id}")
    status, history = load_state(args.status, args.history)
    try:
        status, history, transitions, changed = apply_snapshot(status, history, snapshot, config)
    except ValueError as exc:
        print(f"Invalid snapshot: {exc}", file=sys.stderr)
        return 1
    if not changed:
        print("Snapshot already applied; leaving files unchanged.")
        return 0
    page_url = config.get("page_url") or "https://radioactive4u.github.io/eo-gateway-status/"
    feed_url = config.get("feed_url") or page_url.rstrip("/") + "/rss.xml"
    rss = render_rss(status, page_url=page_url, feed_url=feed_url)
    persist(status, history, rss, args.status, args.history, args.rss)
    print(
        f"merged vantage={snapshot.get('vantage', {}).get('id')} "
        f"overall={status['overall']['status']} transitions={len(transitions)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
