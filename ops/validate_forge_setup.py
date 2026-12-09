"""Offline deployment configuration check; no gateway credential/network needed."""
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def compose(file, env):
    result = subprocess.run(
        ["docker", "compose", "--env-file", env, "-f", file, "config",
         "--no-env-resolution", "--format", "json"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    return json.loads(result.stdout)


def main():
    local = compose("docker-compose.yml", ".env.example")
    hosts = local["services"]["backend"]["extra_hosts"]
    if isinstance(hosts, list):
        hosts = dict(entry.replace("=", ":", 1).split(":", 1) for entry in hosts)
    assert hosts["forge.taile6b72a.ts.net"] == "100.127.209.119"
    assert hosts["host.docker.internal"] == "host-gateway"
    assert local["services"]["backend"]["environment"]["CLICKUP_SOURCE"] == "gateway"
    server = compose("compose.server.yml", ".env.server.example")
    assert "backend" not in server["services"], "VM API must remain host-managed"
    unit = (ROOT / "ops/vault-api.service").read_text()
    assert "EnvironmentFile=/srv/vault/.env.server" in unit
    settings = dict(line.split("=", 1) for line in (ROOT / ".env.server.example").read_text().splitlines()
                    if line and not line.startswith("#") and "=" in line)
    assert settings["VAULT_GATEWAY_URL"] == "https://forge.taile6b72a.ts.net:8443"
    assert settings["VAULT_GATEWAY_KEY"] == ""
    assert settings["CLICKUP_SOURCE"] == "gateway"
    assert settings["CLICKUP_SYNC_ENABLED"] == "0", "Connectivity setup must not start ingestion"
    paths = [".env", "backend/.env", ".env.server"]
    ignored = subprocess.check_output(["git", "check-ignore", "--", *paths], cwd=ROOT, text=True)
    assert set(ignored.splitlines()) == set(paths), "Every runtime environment path must be ignored"
    tracked = subprocess.check_output(["git", "ls-files", "--", *paths], cwd=ROOT, text=True)
    assert not tracked.strip(), "Runtime environment files must not be tracked"
    print("PASS: Docker routing, VM gateway settings, disabled sync and ignored secrets")


if __name__ == "__main__":
    main()
