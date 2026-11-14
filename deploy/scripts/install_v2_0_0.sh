#!/usr/bin/env bash
# Roche_nxt v2.0.0 full bundle 신규 설치 진입점
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALLER="$SCRIPT_DIR/roche_install.sh"

[[ -f "$INSTALLER" ]] || {
    echo "roche_install.sh 를 찾을 수 없습니다: $INSTALLER" >&2
    exit 1
}

INSTALL_DIR="/home/${SUDO_USER:-$USER}/Roche"
DATA_DIR=""
FASTQ_DIR=""
PORT="8002"
YES=false
EXTRA=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --install-dir) INSTALL_DIR="$2"; shift 2 ;;
        --data-dir) DATA_DIR="$2"; shift 2 ;;
        --fastq-dir) FASTQ_DIR="$2"; shift 2 ;;
        --port) PORT="$2"; shift 2 ;;
        --yes|-y) YES=true; shift ;;
        -h|--help)
            cat <<'EOF'
Usage: install_v2_0_0.sh [options]
  --install-dir PATH  설치 위치 (기본: ~/Roche)
  --data-dir PATH     Reference/BED 위치 (기본: <install-dir>/data)
  --fastq-dir PATH    FASTQ 위치 (기본: <install-dir>/fastq)
  --port PORT         Web 포트 (기본: 8002)
  -y, --yes           확인 없이 진행
EOF
            exit 0 ;;
        *) EXTRA+=("$1"); shift ;;
    esac
done

DATA_DIR="${DATA_DIR:-${INSTALL_DIR}/data}"
FASTQ_DIR="${FASTQ_DIR:-${INSTALL_DIR}/fastq}"

args=(
    --mode fresh --source offline --patch-dir "$SCRIPT_DIR"
    --install-dir "$INSTALL_DIR" --data-dir "$DATA_DIR"
    --fastq-dir "$FASTQ_DIR" --port "$PORT"
)
[[ "$YES" == true ]] && args+=(--yes)
args+=("${EXTRA[@]}")

exec bash "$INSTALLER" "${args[@]}"
