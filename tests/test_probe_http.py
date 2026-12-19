"""The probe client does one small request and does not follow redirects."""

from __future__ import annotations

import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from probe import probe_gateway, probe_url  # noqa: E402

USER_AGENT = "eo-gateway-status/1.0 (+https://github.com/radioactive4u/eo-gateway-status)"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        Handler.last_ua = self.headers.get("User-Agent")
        if self.path == "/redirect":
            self._send(302, b"", location="https://urs.earthdata.nasa.gov/oauth/authorize?client_id=test")
            return
        if self.path == "/down":
            self._send(502, b"bad gateway", content_type="text/plain")
            return
        if self.path == "/limited":
            self._send(429, b"slow down", content_type="text/plain")
            return
        if self.path == "/json":
            self._send(200, b'{"type":"Catalog"}', content_type="application/json")
            return
        if self.path == "/slow":
            time.sleep(1.5)
            self._send(200, b"late", content_type="text/plain")
            return
        self._send(200, b"ok", content_type="text/plain")

    def _send(self, status, body, content_type="text/plain", location=None):
        self.send_response(status)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


class ProbeHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def probe(self, path, timeout=2):
        return probe_url(
            self.base + path,
            timeout=timeout,
            max_body=1024,
            user_agent=USER_AGENT,
            allow_http=True,
        )

    def test_user_agent_and_unfollowed_redirect(self):
        measured = self.probe("/redirect")
        self.assertEqual(Handler.last_ua, USER_AGENT)
        self.assertEqual(measured["http_status"], 302)
        self.assertEqual(
            measured["location"],
            "https://urs.earthdata.nasa.gov/oauth/authorize?client_id=test",
        )
        gateway = {
            "id": "nisar",
            "url": self.base + "/redirect",
            "expected_statuses": [200, 302],
            "auth_redirect_hosts": ["urs.earthdata.nasa.gov"],
        }
        # Production probes refuse plain HTTP. The classifier still sees the 302.
        from status_logic import classify_result

        self.assertEqual(
            classify_result(
                http_status=measured["http_status"],
                location=measured["location"],
                content_type=measured["content_type"],
                body=measured["body"],
                error_kind=measured["error_kind"],
                gateway=gateway,
            ),
            "auth_redirect",
        )

    def test_502_and_429_are_distinct(self):
        down = self.probe("/down")
        limited = self.probe("/limited")
        self.assertEqual(down["http_status"], 502)
        self.assertEqual(limited["http_status"], 429)
        gateway = {"id": "edl", "url": self.base + "/down", "expected_statuses": [200]}
        from status_logic import classify_result

        self.assertEqual(
            classify_result(
                http_status=down["http_status"],
                location=None,
                content_type=down["content_type"],
                body=down["body"],
                error_kind=None,
                gateway=gateway,
            ),
            "gateway_error",
        )
        self.assertEqual(
            classify_result(
                http_status=limited["http_status"],
                location=None,
                content_type=limited["content_type"],
                body=limited["body"],
                error_kind=None,
                gateway=gateway,
            ),
            "rate_limited",
        )

    def test_json_body_is_capped_and_timeout_is_timeout(self):
        measured = self.probe("/json")
        self.assertEqual(measured["http_status"], 200)
        self.assertEqual(measured["body"], b'{"type":"Catalog"}')
        timed = self.probe("/slow", timeout=0.3)
        self.assertEqual(timed["error_kind"], "timeout")
        self.assertIsNone(timed["http_status"])

    def test_production_wrapper_refuses_http_and_reports_connection_errors(self):
        refused = probe_gateway(
            {
                "id": "edl",
                "url": "http://127.0.0.1:9/",
                "expected_statuses": [200],
            },
            timeout=1,
            max_body=100,
            user_agent=USER_AGENT,
        )
        self.assertEqual(refused["classification"], "connection_error")
        self.assertIn("https", refused["error"])


if __name__ == "__main__":
    unittest.main()
