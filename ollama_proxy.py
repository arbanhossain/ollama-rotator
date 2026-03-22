#!/usr/bin/env python3
"""Ollama Cloud API key rotation proxy.

A reverse proxy that forwards requests to ollama.com and automatically
rotates API keys when a 429 (rate limit) or 503 (service unavailable)
response is received.

Zero external dependencies — uses only the Python standard library.
"""

import argparse
import http.client
import http.server
import json
import logging
import os
import ssl
import sys
import threading
import time

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-5s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("ollama-proxy")

# HTTP status codes that trigger key rotation and retry
ROTATE_ON = frozenset([429, 503])

HOP_BY_HOP = frozenset(
    [
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
    ]
)


class KeyRotator:
    """Round-robin API key selector with per-key cooldown tracking."""

    def __init__(self, keys, cooldown_seconds=60):
        self._lock = threading.Lock()
        self._keys = keys  # list of {"name": ..., "api_key": ...}
        self._current_index = 0
        self._cooldowns = {}  # api_key -> earliest_usable monotonic timestamp
        self._cooldown_duration = cooldown_seconds

    def get_key(self):
        """Return the next available key dict, or None if all are cooling down."""
        with self._lock:
            n = len(self._keys)
            now = time.monotonic()
            for i in range(n):
                idx = (self._current_index + i) % n
                entry = self._keys[idx]
                cooldown_until = self._cooldowns.get(entry["api_key"], 0)
                if now >= cooldown_until:
                    self._current_index = (idx + 1) % n
                    return entry
            return None

    def mark_rate_limited(self, api_key):
        """Put a key on cooldown so it won't be returned until the duration elapses."""
        with self._lock:
            self._cooldowns[api_key] = time.monotonic() + self._cooldown_duration

    def status(self):
        """Return current key status for debugging."""
        with self._lock:
            now = time.monotonic()
            return [
                {
                    "name": k["name"],
                    "cooling_down": now < self._cooldowns.get(k["api_key"], 0),
                    "cooldown_remaining_s": round(
                        max(0, self._cooldowns.get(k["api_key"], 0) - now), 1
                    ),
                }
                for k in self._keys
            ]

    def key_count(self):
        return len(self._keys)


class ProxyHandler(http.server.BaseHTTPRequestHandler):
    """Forwards requests to ollama.com with API key injection and 429 rotation."""

    def _handle_request(self):
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length > 0 else None

        max_attempts = self.server.rotator.key_count()

        for attempt in range(max_attempts):
            key_entry = self.server.rotator.get_key()
            if key_entry is None:
                self._send_all_exhausted()
                return

            try:
                status, response, conn = self._forward(key_entry, body)
            except (ConnectionError, TimeoutError, ssl.SSLError, OSError) as e:
                logger.error("Upstream connection error: %s", e)
                self._send_error(502, f"Bad Gateway: {e}")
                return

            if status in ROTATE_ON:
                self.server.rotator.mark_rate_limited(key_entry["api_key"])
                logger.warning(
                    "%d from upstream using key '%s', rotating...",
                    status,
                    key_entry["name"],
                )
                continue

            logger.info(
                "%s %s -> %d (key: %s%s)",
                self.command,
                self.path,
                status,
                key_entry["name"],
                f", retry {attempt}" if attempt > 0 else "",
            )
            self._relay_response(status, response, conn)
            return

        self._send_all_exhausted()

    def _forward(self, key_entry, body):
        """Open HTTPS connection to upstream and send the request."""
        config = self.server.config
        host = config.get("upstream_host", "ollama.com")
        port = config.get("upstream_port", 443)

        fwd_headers = {}
        for name in self.headers:
            if name.lower() in ("host", "authorization"):
                continue
            fwd_headers[name] = self.headers[name]
        fwd_headers["Host"] = host
        fwd_headers["Authorization"] = f"Bearer {key_entry['api_key']}"

        ctx = ssl.create_default_context()
        conn = http.client.HTTPSConnection(host, port, context=ctx, timeout=120)

        conn.request(
            method=self.command,
            url=self.path,
            body=body,
            headers=fwd_headers,
        )
        resp = conn.getresponse()

        if resp.status in ROTATE_ON:
            resp.read()  # drain body
            conn.close()
            return (resp.status, None, None)

        return (resp.status, resp, conn)

    def _relay_response(self, status, response, conn):
        """Stream the upstream response back to the client."""
        try:
            self.send_response(status)
            content_type = None
            for header, value in response.getheaders():
                if header.lower() in HOP_BY_HOP:
                    continue
                if header.lower() == "content-type":
                    content_type = value
                self.send_header(header, value)
            self.end_headers()

            is_ndjson = content_type and "application/x-ndjson" in content_type

            if is_ndjson:
                while True:
                    line = response.readline()
                    if not line:
                        break
                    self.wfile.write(line)
                    self.wfile.flush()
            else:
                while True:
                    chunk = response.read(8192)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except BrokenPipeError:
            logger.debug("Client disconnected during response")
        finally:
            conn.close()

    def _send_all_exhausted(self):
        """All keys are rate-limited — return 429 with status info."""
        status_info = self.server.rotator.status()
        payload = json.dumps(
            {
                "error": "All API keys are currently rate-limited. "
                "Try again later or add more keys to config.json.",
                "key_status": status_info,
            }
        ).encode("utf-8")

        self.send_response(429)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _send_error(self, code, message):
        payload = json.dumps({"error": message}).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    # Route all HTTP methods to the same handler
    do_GET = _handle_request
    do_POST = _handle_request
    do_PUT = _handle_request
    do_DELETE = _handle_request
    do_PATCH = _handle_request
    do_HEAD = _handle_request
    do_OPTIONS = _handle_request

    def log_message(self, format, *args):
        logger.debug("%s - %s", self.client_address[0], format % args)


def load_config(path):
    try:
        with open(path) as f:
            config = json.load(f)
    except FileNotFoundError:
        sys.exit(f"Error: config file not found: {path}")
    except json.JSONDecodeError as e:
        sys.exit(f"Error: invalid JSON in {path}: {e}")

    keys = config.get("keys", [])
    if not keys:
        sys.exit("Error: no API keys found in config file")
    for i, k in enumerate(keys):
        if not k.get("api_key") or k["api_key"] == "YOUR_KEY_HERE":
            sys.exit(f"Error: key at index {i} ('{k.get('name', '?')}') has no valid api_key")
    return config


def main():
    parser = argparse.ArgumentParser(
        description="Ollama Cloud API key rotation proxy"
    )
    parser.add_argument(
        "-c", "--config", default="config.json", help="Path to config file"
    )
    parser.add_argument(
        "-p", "--port", type=int, help="Override listen port"
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Enable debug logging"
    )
    args = parser.parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    config_path = os.environ.get("OLLAMA_PROXY_CONFIG", args.config)
    config = load_config(config_path)

    host = config.get("listen_host", "127.0.0.1")
    port = args.port or config.get("listen_port", 11435)
    cooldown = config.get("cooldown_seconds", 60)

    rotator = KeyRotator(keys=config["keys"], cooldown_seconds=cooldown)

    server = http.server.ThreadingHTTPServer((host, port), ProxyHandler)
    server.rotator = rotator
    server.config = config

    upstream = f"{config.get('upstream_host', 'ollama.com')}:{config.get('upstream_port', 443)}"
    logger.info(
        "Ollama proxy started on %s:%d -> %s (%d keys loaded, %ds cooldown)",
        host,
        port,
        upstream,
        rotator.key_count(),
        cooldown,
    )

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        server.shutdown()


if __name__ == "__main__":
    main()
