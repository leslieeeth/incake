#!/bin/bash
# Build only committed sources, without using a previous incake runtime.
set -euo pipefail

: "${VERSION:?Set VERSION without a v prefix}"
if [[ ! $VERSION =~ ^[0-9]+\.[0-9]+\.[0-9]+(-beta\.[1-9][0-9]*(\.[0-9]+)?)?$ ]]; then
    echo "Expected X.Y.Z, X.Y.Z-beta.N or X.Y.Z-beta.N.M" >&2
    exit 1
fi
format=${FORMAT-zip}
case "$format" in
    zip|dmg|both) ;;
    *) echo "Expected FORMAT=zip, dmg or both" >&2; exit 1 ;;
esac
[[ $(uname -s) == Darwin && $(uname -m) == arm64 ]] || {
    echo "An Apple Silicon Mac is required" >&2
    exit 1
}

cd "$(git rev-parse --show-toplevel)"
work=$(mktemp -d)
work=$(cd "$work" && pwd -P)
echo "Build directory: $work"
assets="$work/artifacts"
mkdir "$work/src" "$assets"
commit=$(git rev-parse HEAD)
git archive "$commit" | tar -xf - -C "$work/src"
cd "$work/src"

ARCHIVE="$work/python.tar.gz"
curl --fail --location --retry 3 --silent --show-error -o "$ARCHIVE" \
    'https://github.com/astral-sh/python-build-standalone/releases/download/20261026/cpython-3.12.16%2B20261026-aarch64-apple-darwin-install_only_stripped.tar.gz'
mkdir "$work/python"
echo "353d5f1b4fd2715e7053f12f068435d5bbad16b91e057006b5d01e0925709a7e  $ARCHIVE" | shasum -a 256 -c -
tar -xf "$ARCHIVE" --strip-components 1 -C "$work/python"
(cd web && npm ci --ignore-scripts && npm run build)
rustup toolchain install 1.90.0 --no-self-update --profile minimal --target wasm32-unknown-unknown
RUSTUP_TOOLCHAIN=1.90.0 python3.12 -ISB packaging/csv_wasm/build.py
uv venv --python 3.12 "$work/env"
py="$work/env/bin/python"
uv pip install --python "$py" --only-binary :all: PyYAML==6.0.3
uv build --python "$py" --wheel --out-dir "$work/wheel" vendor/china_bean_importers
uv pip install --python "$py" --link-mode copy --target "$work/site" --only-binary :all: --no-binary proxy-tools --python-platform aarch64-apple-darwin --python-version 3.12 -r packaging/runtime.txt "$work/wheel/"*.whl
"$py" -IB packaging/mac_release.py stage "$work/site" "$work/selected"
"$py" -B packaging/_macos_runtime.py --python-prefix "$work/python" --site-packages "$work/selected" --output "$work/runtime" --check-native
"$py" -IB tools/check_distribution_deps.py --root . --site-packages "$work/runtime/lib/python3.12/site-packages"
name="incake Development"
app="$work/$name.app"
bash packaging/prepare_mcp_sdk.sh "$work/mcp-sdk"
"$py" -B packaging/mac_release.py build "$work/runtime" "$app" "$VERSION" \
    --mcp-sdk "$work/mcp-sdk/LedgerMCP/sdk"

cd "$assets"
base="incake-$VERSION-dev-macos-arm64"

broker="$app/Contents/Helpers/CSVBroker.app/Contents"
reader="$broker/XPCServices/io.github.leslieeeth.incake.CSVBroker.Reader.xpc/Contents"
for binary in "$broker/MacOS/CSVBroker" "$reader/MacOS/Reader" "$app/Contents/Resources/runtime/bin/python3.12"; do
    lipo "$binary" -verify_arch arm64
done
packages=()
if [[ $format != dmg ]]; then
    ditto -c -k --keepParent --norsrc "$app" "$base.zip"
    ditto -x -k "$base.zip" "$work/unpacked"
    unpacked="$work/unpacked/$name.app"
    codesign --verify --strict --deep "$unpacked"
    "$py" -ISB "$work/src/tools/check_macos_upgrade.py" --compare-bundles "$app" "$unpacked"
    packages+=("$base.zip")
fi
if [[ $format != zip ]]; then
    bash "$work/src/packaging/build_macos_dmg.sh" "$app" "$base.dmg" "$work"
    packages+=("$base.dmg")
fi
printf '%s\n' "$commit" > SOURCE_COMMIT
shasum -a 256 "${packages[@]}" SOURCE_COMMIT > SHA256SUMS
shasum -a 256 -c SHA256SUMS
echo "Development artifacts: $assets"
if [[ -n ${GITHUB_OUTPUT:-} ]]; then
    echo "artifacts=$assets" >> "$GITHUB_OUTPUT"
fi
