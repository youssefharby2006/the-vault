"""Read-only Forge reachability/auth check; never prints credentials or bodies.

Run with the backend's environment, or --env-file /srv/vault/.env.server.
This diagnostic does not start ingestion and is not a deployment prerequisite.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
from pathlib import Path
import shlex
import socket
import ssl

BASE_URL = "https://forge.taile6b72a.ts.net:8443"
HOST = "forge.taile6b72a.ts.net"
KEYS = {"VAULT_GATEWAY_URL", "VAULT_GATEWAY_KEY", "CLICKUP_TOKEN"}


def configuration(env_file=None):
    values = {}
    if env_file:
        # Read only the gateway fields, never execute/source an environment file.
        # These fields use single-line literal values in both deployment formats.
        for line in Path(env_file).read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.partition("=")
            name = name.strip().removeprefix("export ")
            if sep and name in KEYS:
                parts = shlex.split(value, comments=True)
                if len(parts) > 1:
                    raise ValueError("Gateway settings must be single literal values")
                values[name] = parts[0] if parts else ""
    # Explicit process environment takes priority, as it does in the backend.
    values.update({name: os.environ[name] for name in KEYS if name in os.environ})
    if values.get("VAULT_GATEWAY_URL", BASE_URL).rstrip("/") != BASE_URL:
        raise ValueError("This check only sends credentials to the approved Forge HTTPS origin")
    key = (values.get("VAULT_GATEWAY_KEY") or values.get("CLICKUP_TOKEN") or "").strip()
    if not key or any(char.isspace() for char in key):
        raise ValueError("Set VAULT_GATEWAY_KEY in the runtime environment or the chosen env file")
    return key


def check(key):
    addresses = sorted({row[4][0] for row in socket.getaddrinfo(HOST, 8443, type=socket.SOCK_STREAM)})
    print("Forge DNS: " + ", ".join(addresses))
    for path in ("/api/me", "/health"):
        connection = http.client.HTTPSConnection(HOST, 8443, timeout=15, context=ssl.create_default_context())
        try:
            # HTTPSConnection uses the hostname for certificate verification and
            # never follows redirects or forwards the key to another origin.
            connection.request("GET", path, headers={"Authorization": "Bearer " + key})
            response = connection.getresponse()
            print(f"GET {path}: HTTP {response.status}")
            if response.status != 200:
                if response.status in (401, 403):
                    raise ValueError("Gateway refused the credential; confirm or rotate it with the manager")
                raise ValueError("Gateway check failed; no response body has been logged")
            body = response.read(1024 * 1024 + 1)
            if len(body) > 1024 * 1024 or not isinstance(json.loads(body), dict):
                raise ValueError("Gateway did not return the expected JSON object")
        finally:
            connection.close()
    print("PASS: Forge answered authenticated read-only requests; ingestion was not started.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", help="Read gateway settings only; values are never displayed")
    args = parser.parse_args()
    try:
        check(configuration(args.env_file))
    except (OSError, ValueError, http.client.HTTPException) as exc:
        # Exception text from network/JSON libraries can contain response data.
        if type(exc) is ValueError:
            print("FAIL: " + str(exc))
        else:
            print(f"FAIL: {type(exc).__name__}; check DNS, tailnet access, TLS and gateway availability")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
