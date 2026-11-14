#!/usr/bin/env bash
#
# Roche_nxt v2.0.0 병원 설치본 업데이트 진입점
#
# 같은 디렉터리(또는 --patch-dir)에 아래 패치 파일을 둔 뒤 실행합니다.
#   - Roche_nxt_v2.0.0.tar.gz
#   - roche_nxt_web_v2.0.0.tar.gz
#   - roche_nxt_analysis_v2.0.0.tar.gz (분석 이미지 변경 시에만)
#
# DB와 설정을 백업하고, v2 스키마 마이그레이션 후 Web 서비스를 재시작합니다.
# 실제 안전 절차는 upgrade_from_image.sh 한 곳에서 관리합니다.
#
# 사용법:
#   sudo bash upgrade_to_v2_0_0.sh --install-dir /opt/roche_nxt \
#       --patch-dir /media/usb/roche_nxt_v2.0.0
#
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UPGRADER="$SCRIPT_DIR/upgrade_from_image.sh"

if [[ ! -f "$UPGRADER" ]]; then
    echo "upgrade_from_image.sh 를 찾을 수 없습니다: $UPGRADER" >&2
    exit 1
fi

exec bash "$UPGRADER" "$@"
