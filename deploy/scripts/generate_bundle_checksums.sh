#!/usr/bin/env bash
set -Eeuo pipefail

BUNDLE_DIR="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
BUNDLE_DIR="$(cd "$BUNDLE_DIR" && pwd)"
MANIFEST="$BUNDLE_DIR/SHA256SUMS"

cd "$BUNDLE_DIR"
find . -type f \
    ! -path './SHA256SUMS' \
    ! -path './SHA256SUMS.tmp' \
    -printf '%P\0' \
    | sort -z \
    | xargs -0 sha256sum > SHA256SUMS.tmp
mv SHA256SUMS.tmp "$MANIFEST"

echo "Created: $MANIFEST"
sha256sum -c "$MANIFEST"
