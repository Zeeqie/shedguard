#!/usr/bin/env bash
# CI (Linux) only: install one pinned tool into /usr/local/bin, refusing the download unless its
# sha256 matches the pin. Usage: scripts/ci-install-tool.sh NAME URL SHA256 [PATH-IN-TARBALL]
set -euo pipefail
name="$1" url="$2" sha="$3" member="${4:-}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl -fsSL --retry 3 -o "$tmp/download" "$url"
echo "$sha  $tmp/download" | sha256sum -c -
if [ -n "$member" ]; then
  tar -xzf "$tmp/download" -C "$tmp" "$member"
  src="$tmp/$member"
else
  src="$tmp/download"
fi
sudo install -m 0755 "$src" "/usr/local/bin/$name"
echo "installed $name from $url"
