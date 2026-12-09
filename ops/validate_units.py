"""Verify shipped units with systemd-analyze on a host without /srv/vault.

Only machine-specific paths and command executables are substituted. Directives,
sections, arguments and dependency names remain subject to systemd's parser.
This is syntax validation; the VM guide covers real runtime permissions.
"""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


def main():
    validator = shutil.which("systemd-analyze")
    if not validator:
        raise SystemExit("systemd-analyze is required (run this check on Linux)")
    root = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as directory:
        files = []
        for source in (root / "vault-api.service", root / "vault-slack.service",
                       root / "observability/node-exporter.service"):
            text = source.read_text()
            text = re.sub(r"(?m)^(ExecStart(?:Pre)?=)\S+", r"\1/usr/bin/true", text)
            text = re.sub(r"(?m)^(WorkingDirectory|ReadWritePaths|AssertPathExists)=.*$",
                          r"\1=/tmp", text)
            text = re.sub(r"(?m)^EnvironmentFile=.*$", "EnvironmentFile=-/dev/null", text)
            target = Path(directory) / source.name
            target.write_text(text)
            files.append(str(target))
        subprocess.run([validator, "verify", *files], check=True)
    print("Systemd unit syntax verified.")


if __name__ == "__main__":
    main()
