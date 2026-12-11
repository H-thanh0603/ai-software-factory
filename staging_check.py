"""Read-only staging check for one developer-controlled public HTTPS origin.

The deployment system, not candidate code, must serve the identity marker and
tie the smoke response to the immutable deployment. JSON from the application
is not a provider attestation. No credentials, redirects, custom ports or proxy
settings are used. Intended to be invoked manually from a trusted workstation.
"""

import argparse
import hashlib
import http.client
import ipaddress
import json
import queue
import re
import socket
import ssl
import sys
import threading
import time
from urllib.parse import urlsplit

MARKER_PATH = "/.well-known/factory-deployment.json"
SMOKE_PATH = "/healthz"
MAX_BODY = 64 * 1024
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
DNS_NAME = re.compile(rf"(?:{LABEL}\.)+{LABEL}\Z")


class StagingError(ValueError):
    """Staging failed closed. The reason is safe to include in evidence."""


def _origin(url):
    if (not isinstance(url, str) or len(url) > 512 or
            any(ord(c) < 33 or ord(c) > 126 or c in "\\%@?#" for c in url)):
        raise StagingError("invalid_origin")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise StagingError("invalid_origin") from None
    if (parts.scheme != "https" or not host or len(host) > 253 or
            not DNS_NAME.fullmatch(host) or host.rsplit(".", 1)[-1].isdigit() or
            parts.path not in ("", "/") or port not in (None, 443) or
            parts.netloc.lower() not in (host, host + ":443") or
            host.endswith((".localhost", ".local", ".internal", ".home.arpa"))):
        raise StagingError("expected_public_https_origin")
    return host


def _public_ip(raw):
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if not address.is_global or address.is_multicast or address.is_reserved or address.is_loopback:
        return False
    if address.version == 6:
        return (address.scope_id is None and address.ipv4_mapped is None and
                address in ipaddress.ip_network("2000::/3") and
                address not in ipaddress.ip_network("2001::/23") and
                address not in ipaddress.ip_network("2002::/16"))
    return True


def _resolve(host):
    # Resolve exactly once. All results must be public. TCP then connects
    # directly to a checked numeric sockaddr, while TLS verifies the DNS name.
    records = socket.getaddrinfo(host + ".", 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    if not records or len(records) > 32 or any(
            family not in (socket.AF_INET, socket.AF_INET6) or not _public_ip(addr[0])
            for family, _, _, _, addr in records):
        raise StagingError("nonpublic_destination")
    return list(dict.fromkeys((record[0], record[4]) for record in records))


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise StagingError("timeout")
    return left


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, addresses, deadline):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
        super().__init__(host, timeout=_remaining(deadline), context=context)
        self.addresses, self.deadline, self.tls_context = addresses, deadline, context

    def connect(self):
        for family, addr in self.addresses:
            raw = socket.socket(family, socket.SOCK_STREAM)
            try:
                raw.settimeout(min(2.0, _remaining(self.deadline)))
                raw.connect(addr)
            except OSError:
                raw.close()
                continue
            except StagingError:
                raw.close()
                raise
            try:
                raw.settimeout(_remaining(self.deadline))
                self.sock = self.tls_context.wrap_socket(raw, server_hostname=self.host)
            except BaseException:
                raw.close()
                raise
            return
        _remaining(self.deadline)
        raise StagingError("connection_unavailable")


class _PublicHttps:
    def __init__(self):
        self.addresses = None

    def __call__(self, host, path, deadline):
        if self.addresses is None:
            self.addresses = _resolve(host)
        _remaining(deadline)
        conn = _PinnedHTTPSConnection(host, self.addresses, deadline)
        try:
            conn.request("GET", path, headers={
                "Accept": "application/json", "Accept-Encoding": "identity",
                "Cache-Control": "no-cache", "Connection": "close",
                "User-Agent": "AI-Software-Factory/0.3 staging-check",
            })
            with conn.getresponse() as response:
                # Direct http.client use never follows a redirect.
                if response.status != 200:
                    return response.status, "", b""
                if response.getheader("Content-Encoding", "identity").strip().lower() != "identity":
                    raise StagingError("unsupported_encoding")
                if response.length is not None and response.length > MAX_BODY:
                    raise StagingError("response_too_large")
                return response.status, response.getheader("Content-Type", ""), response.read(MAX_BODY+1)
        finally:
            conn.close()


def _bounded(fetch, host, path, deadline):
    # DNS and trickling HTTP reads otherwise have no dependable total deadline.
    # This worker never starts another request, and network operations also
    # have socket timeouts. Prefer CLI invocation for repeated automated runs.
    output = queue.Queue(maxsize=1)

    def get():
        try:
            output.put(fetch(host, path, deadline))
        except StagingError as exc:
            output.put(exc)
        except (TimeoutError, socket.timeout):
            output.put(StagingError("timeout"))
        except (OSError, http.client.HTTPException, ValueError):
            output.put(StagingError("transport_unavailable"))

    threading.Thread(target=get, daemon=True).start()
    try:
        item = output.get(timeout=_remaining(deadline))
    except queue.Empty:
        raise StagingError("timeout") from None
    _remaining(deadline)
    if isinstance(item, StagingError):
        raise item
    return item


def _unique_pairs(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise StagingError("duplicate_json_keys")
        result[k] = v
    return result


def _stage(fetch, host, path, expected, deadline):
    result = {"path": path, "passed": False}
    try:
        code, content_type, payload = _bounded(fetch, host, path, deadline)
        result["http_status"] = code
        if 300 <= code < 400:
            raise StagingError("redirect_blocked")
        if code != 200:
            raise StagingError("unexpected_http_status")
        if len(payload) > MAX_BODY:
            raise StagingError("response_too_large")
        if content_type.split(";", 1)[0].strip().lower() != "application/json":
            raise StagingError("unexpected_content_type")
        result["response_sha256"] = hashlib.sha256(payload).hexdigest()
        try:
            body = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_pairs)
        except StagingError:
            raise
        except (ValueError, RecursionError):
            raise StagingError("invalid_json") from None
        if not isinstance(body, dict):
            raise StagingError("invalid_json")
        for k in ("revision", "deployment_id", "fixture_id"):
            if body.get(k) != expected[k]:
                raise StagingError("wrong_" + k)
        if path == SMOKE_PATH and body.get("status") != "ok":
            raise StagingError("smoke_rejected")
    except StagingError as exc:
        return {**result, "reason": str(exc)}
    return {**result, "passed": True}


def verify_staging(url, revision, deployment_id, fixture_id, *, timeout=8, fetch=None):
    """Return evidence tied to the operator's expected identity; no raw HTTP bodies.

    A test fetch(host, fixed_path, deadline) may return (status, content_type,
    bytes). The CLI does not allow transport overrides. Do not accept this
    callable or any input from model output, webhooks or tickets.
    """
    try:
        host = _origin(url)
        if not isinstance(revision, str) or not SHA.fullmatch(revision):
            raise StagingError("full_git_sha_required")
        if not all(isinstance(v, str) and IDENTIFIER.fullmatch(v) for v in (deployment_id, fixture_id)):
            raise StagingError("invalid_deployment_or_fixture_id")
        if type(timeout) not in (float, int) or not 0.1 <= timeout <= 30:
            raise StagingError("invalid_timeout")
    except StagingError as exc:
        return {"schema_version": 1, "passed": False, "reason": str(exc), "checks": []}
    fetch = _PublicHttps() if fetch is None else fetch
    deadline = time.monotonic() + timeout
    identity = {"revision": revision, "deployment_id": deployment_id, "fixture_id": fixture_id}
    result = {"schema_version": 1, "origin": "https://" + host, **identity, "passed": False}
    marker = _stage(fetch, host, MARKER_PATH, identity, deadline)
    result["checks"] = [marker]
    if not marker["passed"]:
        return result
    smoke = _stage(fetch, host, SMOKE_PATH, identity, deadline)
    result["checks"].append(smoke)
    result["passed"] = smoke["passed"]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check an operator-controlled public preview; never deploy.")
    parser.add_argument("--url", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--deployment-id", required=True)
    parser.add_argument("--fixture-id", required=True)
    parser.add_argument("--timeout", type=float, default=8)
    args = parser.parse_args(argv)
    result = verify_staging(args.url, args.revision, args.deployment_id, args.fixture_id, timeout=args.timeout)
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
