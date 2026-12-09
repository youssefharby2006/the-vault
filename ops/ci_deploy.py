"""GitHub runner: connect to Vault, request a durable deploy, and report its result.

Only pre-deployment TCP unavailability is deferred. Authentication errors and
lost connections after a request are failures; the VM job continues independently.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import socket
import subprocess
import time

HOST = "100.81.101.92"
USER = "vault"
REMOTE_SCRIPT = Path(__file__).with_name("ci-deploy-remote.sh")
TERMINAL = {"checked", "deployed", "already_deployed", "superseded", "updated", "deferred", "failed"}


def validate_configuration(env):
    required = ["TS_OAUTH_CLIENT_ID", "TS_OAUTH_SECRET"]
    missing = [name for name in required if not env.get(name, "").strip()]
    if missing:
        raise ValueError("Missing configuration: " + ", ".join(missing))


def reachable(attempts=3):
    for attempt in range(attempts):
        try:
            with socket.create_connection((HOST, 22), timeout=10):
                return True
        except OSError:
            if attempt + 1 < attempts:
                time.sleep(10)
    return False


def remote(command, operation, sha):
    try:
        result = subprocess.run(
            [*command, "bash", "-l", "-s", "--", operation, sha],
            input=REMOTE_SCRIPT.read_text(encoding="utf-8"),
            text=True, capture_output=True, timeout=180,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("SSH request timed out. A started VM job may still be running; inspect its systemd unit.") from None
    # Print diagnostics, never credentials or the SSH command/environment.
    if result.stdout:
        print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="")
    if result.returncode:
        raise RuntimeError(f"SSH/remote command failed ({result.returncode}); this is not an offline deferral.")
    matches = re.findall(r"^VAULT_RESULT=([a-z_]+)$", result.stdout, re.MULTILINE)
    if not matches or matches[-1] not in TERMINAL | {"running"}:
        raise RuntimeError("VM returned no recognized deployment result")
    return matches[-1]


def orchestrate(command, sha, operation, wait_seconds=6600, poll_seconds=20):
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("DEPLOY_SHA must be a full commit SHA")
    if operation not in {"check", "deploy"}:
        raise ValueError("DEPLOY_OPERATION must be check or deploy")
    if not reachable():
        return "deferred"
    state = remote(command, "check" if operation == "check" else "start", sha)
    deadline = time.monotonic() + wait_seconds
    while state == "running":
        if time.monotonic() >= deadline:
            raise RuntimeError("Timed out waiting for the VM job; it may still be running. Inspect systemd before retrying.")
        time.sleep(poll_seconds)
        state = remote(command, "status", sha)
    return state


def report(state, sha):
    messages = {
        "checked": "Read-only VM access and prerequisite checks passed. No deployment requested.",
        "deployed": "The tested main commit is active and healthy.",
        "already_deployed": "The tested main commit is already active and healthy, no restart needed.",
        "updated": "A newer main commit exists. This older commit was not deployed.",
        "deferred": "No deployment started: the VM is unreachable or another deployment holds the lock. The hourly schedule retries when enabled.",
        "failed": "Deployment failed. Inspect the VM unit and rollback result, no success is claimed.",
    }
    # The VM reports superseded; retain updated as a compatible result alias.
    messages["superseded"] = messages["updated"]
    message = messages[state]
    print(f"{'::error::' if state == 'failed' else '::notice::'}{state}: {message}")
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(f"## Vault deployment: {state}\n\n{message}\n\nCommit: `{sha}`\n\n"
                         f"VM: `{HOST}`; unit: `vault-deploy-{sha}.service`.\n")
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(f"result={state}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate", action="store_true")
    args = parser.parse_args()
    sha = os.environ.get("DEPLOY_SHA", "")
    try:
        if args.validate:
            validate_configuration(os.environ)
            print("Connection configuration present; no credential values displayed.")
            return 0
        # Tailscale verifies the server's SSH identity using the tailnet.
        command = ["tailscale", "ssh", f"{USER}@{HOST}"]
        state = orchestrate(command, sha, os.environ.get("DEPLOY_OPERATION", "check"))
        report(state, sha)
        return 1 if state == "failed" else 0
    except (ValueError, RuntimeError, OSError) as exc:
        report("failed", sha)
        print(f"::error::{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
