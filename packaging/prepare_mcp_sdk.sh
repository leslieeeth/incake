#!/bin/bash
# Reuse only the audited SDK. Build the installer and manifest from this commit.
set -euo pipefail
dest=${1:?Expected new SDK directory}
mkdir "$dest"
archive="$dest/reference.zip"
curl -fsSL --retry 3 -o "$archive" \
    https://github.com/leslieeeth/incake/releases/download/v0.1.0-beta.4.2/incake-0.1.0-beta.4.2-mcp-macos-arm64.zip
echo "30f0f2324cba28179dfc5c8c884d943055ad3369d161619b7786172b850e4efb  $archive" | shasum -a 256 -c -
ditto -x -k "$archive" "$dest"
