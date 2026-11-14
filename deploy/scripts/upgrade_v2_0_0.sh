#!/usr/bin/env bash
# Roche_nxt 기존 설치를 v2.0.0으로 업데이트하는 full bundle 진입점
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UPGRADER="$SCRIPT_DIR/upgrade_to_v2_0_0.sh"

[[ -f "$UPGRADER" ]] || {
    echo "upgrade_to_v2_0_0.sh 를 찾을 수 없습니다: $UPGRADER" >&2
    exit 1
}

exec bash "$UPGRADER" --patch-dir "$SCRIPT_DIR" "$@"
