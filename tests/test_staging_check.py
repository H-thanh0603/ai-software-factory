"""Offline coverage and a loopback fixture for the staging evidence contract."""
import contextlib
import http.client
import http.server
import io
import json
import socket
import threading
import time
import unittest
from unittest.mock import patch

import staging_check as staging

URL = "https://preview.example"
REV = "de" * 20
DEPLOYMENT = "deploy-12"
FIXTURE = "readiness-v1"
IDENTITY = {"revision": REV, "deployment_id": DEPLOYMENT, "fixture_id": FIXTURE}


def response(body, status=200, media_type="application/json"):
    return status, media_type, json.dumps(body).encode()


def check(fetch=None, **kwargs):
    return staging.verify_staging(URL, REV, DEPLOYMENT, FIXTURE, fetch=fetch, **kwargs)


class StagingTests(unittest.TestCase):
    def test_fixture_over_local_http_transport(self):
        paths = []

        class Fixture(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                code, media_type, body = response({**IDENTITY, "status": "ok"})
                self.send_response(code)
                self.send_header("Content-Type", media_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            worker.start()

            def fetch(host, path, deadline):
                self.assertEqual(host, "preview.example")
                conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=max(.1, deadline-time.monotonic()))
                try:
                    conn.request("GET", path)
                    with conn.getresponse() as reply:
                        return reply.status, reply.headers.get("Content-Type"), reply.read()
                finally:
                    conn.close()

            try:
                result = check(fetch)
            finally:
                server.shutdown()
                worker.join()
        self.assertTrue(result["passed"])
        self.assertEqual({k: result[k] for k in IDENTITY}, IDENTITY)
        self.assertEqual(paths, [staging.MARKER_PATH, staging.SMOKE_PATH])
        self.assertTrue(all(len(item["response_sha256"]) == 64 for item in result["checks"]))

    def test_commit_alone_does_not_attest_to_deployment_or_fixture(self):
        for k in ("revision", "deployment_id", "fixture_id"):
            for bad_path in (staging.MARKER_PATH, staging.SMOKE_PATH):
                with self.subTest(key=k, where=bad_path):
                    def fetch(_host, path, _deadline):
                        body = {**IDENTITY, "status": "ok"}
                        if path == bad_path:
                            body[k] = "wrong-value"
                        return response(body)
                    result = check(fetch)
                    self.assertFalse(result["passed"])
                    self.assertEqual(result["checks"][-1]["reason"], "wrong_" + k)
                    self.assertEqual(len(result["checks"]), 1 if bad_path == staging.MARKER_PATH else 2)

    def test_red_health_is_not_a_passing_staging_check(self):
        failed = check(lambda _host, _path, _deadline: response({**IDENTITY, "status": "unready"}))
        self.assertFalse(failed["passed"])
        self.assertEqual(failed["checks"][1]["reason"], "smoke_rejected")

    def test_bad_marker_limited_fail_closed_and_no_second_request(self):
        cases = (
            ((302, "", b""), "redirect_blocked"),
            ((503, "", b""), "unexpected_http_status"),
            ((200, "text/html", b"<html>unsafe</html>"), "unexpected_content_type"),
            ((200, "application/json", b"z" * (staging.MAX_BODY + 1)), "response_too_large"),
            ((200, "application/json", b'{"revision":1,"revision":2}'), "duplicate_json_keys"),
            ((200, "application/json", b"{"), "invalid_json"),
        )
        for reply, reason in cases:
            with self.subTest(reason=reason):
                paths = []

                def fetch(_host, path, _deadline):
                    paths.append(path)
                    return reply

                result = check(fetch)
                self.assertFalse(result["passed"])
                self.assertEqual(result["checks"][0]["reason"], reason)
                self.assertEqual(paths, [staging.MARKER_PATH])
                self.assertNotIn("unsafe", json.dumps(result))

    def test_deadline_includes_unresponsive_transport(self):
        blocker = threading.Event()
        try:
            start = time.monotonic()
            result = check(lambda *_: blocker.wait(3), timeout=.1)
            self.assertLess(time.monotonic() - start, 1.5)
            self.assertFalse(result["passed"])
            self.assertEqual(result["checks"][0]["reason"], "timeout")
        finally:
            blocker.set()

    def test_origin_disallows_credentials_paths_local_targets_and_custom_ports(self):
        cases = (
            "http://preview.example", "https://foo:bar@preview.example", "https://preview.example:1234",
            "https://preview.example/ping", "https://preview.example/?token=x", "https://preview.example/#x",
            "https://127.0.0.1", "https://[::1]", "https://any.localhost", "https://example.internal",
            "https://preview.example\\bad", "https://preview.example\n", "https://preview.example:",
        )
        for url in cases:
            with self.subTest(url=url):
                result = staging.verify_staging(url, REV, DEPLOYMENT, FIXTURE, fetch=lambda *_: self.fail("network attempted"))
                self.assertFalse(result["passed"])
                self.assertFalse(result["checks"])
                self.assertNotIn("token=", str(result))

    def test_production_dns_validation_rejects_nonpublic_and_mixed_results_before_connect(self):
        pub = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("8.8.8.8", 443))
        for value in ("127.0.0.1", "192.168.1.5", "169.254.169.254", "100.100.100.200", "224.0.0.1",
                      "::1", "::ffff:10.0.0.1", "fe80::1", "ff02::1", "2002:ac10:01::1"):
            with self.subTest(value=value):
                private = (socket.AF_INET6 if ":" in value else socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (value, 443))
                with patch("staging_check.socket.getaddrinfo", return_value=[pub, private]), patch("staging_check._PinnedHTTPSConnection") as connect:
                    result = check()
                self.assertFalse(result["passed"])
                self.assertEqual(result["checks"][0]["reason"], "nonpublic_destination")
                connect.assert_not_called()

    def test_production_dns_resolved_once_and_passed_directly_to_tls_connection(self):
        record = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("8.8.8.8", 443))
        with patch("staging_check.socket.getaddrinfo", return_value=[record]) as lookup, patch("staging_check._PinnedHTTPSConnection") as connect:
            reply = connect.return_value.getresponse.return_value.__enter__.return_value
            reply.status = 200
            reply.length = None
            reply.getheader.side_effect = lambda h, default: "application/json" if h == "Content-Type" else default
            reply.read.return_value = response({**IDENTITY, "status": "ok"})[2]
            result = check()
        self.assertTrue(result["passed"])
        lookup.assert_called_once_with("preview.example.", 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        self.assertEqual(connect.call_count, 2)
        self.assertTrue(all(call.args[:2] == ("preview.example", [(socket.AF_INET, ("8.8.8.8", 443))]) for call in connect.call_args_list))
        requests = connect.return_value.request.call_args_list
        self.assertEqual([c.args for c in requests], [("GET", staging.MARKER_PATH), ("GET", staging.SMOKE_PATH)])
        self.assertTrue(all("Authorization" not in c.kwargs["headers"] and "Cookie" not in c.kwargs["headers"] for c in requests))

    def test_cli_exit_is_nonzero_when_the_named_deployment_does_not_match(self):
        args = ["--url", URL, "--revision", REV, "--deployment-id", DEPLOYMENT, "--fixture-id", FIXTURE]
        for body, expected in (({**IDENTITY, "status": "ok"}, 0), ({**IDENTITY, "deployment_id": "wrong"}, 1)):
            with patch("staging_check._PublicHttps", return_value=lambda *_: response(body)):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(staging.main(args), expected)
                self.assertEqual(json.loads(buf.getvalue())["passed"], expected == 0)


if __name__ == "__main__":
    unittest.main()
