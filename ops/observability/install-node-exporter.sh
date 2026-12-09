#!/usr/bin/env bash
# Run as root on the Debian VM. Downloads only the pinned upstream release.
set -euo pipefail
version=1.12.1
[[ $(id -u) == 0 ]] || { echo 'Run with sudo on the VM.' >&2; exit 1; }
case $(uname -m) in
  x86_64) arch=amd64 ;;
  aarch64) arch=arm64 ;;
  *) echo 'Unsupported architecture' >&2; exit 1 ;;
esac
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
archive="node_exporter-${version}.linux-${arch}.tar.gz"
base="https://github.com/prometheus/node_exporter/releases/download/v${version}"
curl --fail --location --proto '=https' --tlsv1.2 "$base/$archive" -o "$work/$archive"
curl --fail --location --proto '=https' --tlsv1.2 "$base/sha256sums.txt" -o "$work/sha256sums.txt"
(cd "$work" && sha256sum --check --ignore-missing sha256sums.txt)
tar -xzf "$work/$archive" --no-same-owner -C "$work"
getent group node-exporter >/dev/null || groupadd --system node-exporter
getent passwd node-exporter >/dev/null || useradd --system --gid node-exporter --no-create-home --shell /usr/sbin/nologin node-exporter
install -d -m 0755 "/usr/local/lib/node_exporter-${version}"
install -m 0755 "$work/node_exporter-${version}.linux-${arch}/node_exporter" "/usr/local/lib/node_exporter-${version}/node_exporter"
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
install -m 0644 "$script_dir/node-exporter.service" /etc/systemd/system/node-exporter.service
systemctl daemon-reload
systemctl enable node-exporter.service
systemctl restart node-exporter.service
