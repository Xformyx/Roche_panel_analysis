# Roche_nxt v2.1.0 USB 설치 안내

USB의 `v2.0.0_full` 디렉터리를 서버 로컬 디스크에 복사한 뒤 실행합니다.
이 디렉터리 이름은 그대로이고, 설치되는 앱 버전은 2.1.0입니다.
설치 전 `sha256sum -c SHA256SUMS`로 파일 무결성을 확인하십시오.

## 신규 설치

```bash
cd v2.0.0_full
bash install_v2_0_0.sh \
  --install-dir /home/user/Roche \
  --data-dir /home/user/Roche/data \
  --fastq-dir /home/user/Roche/fastq \
  --port 8002
```

이 명령은 소스와 Docker 이미지를 설치하고 Reference payload를 해제하며
`DATA_HOST_DIR`, `BED_HOST_DIR`, `FASTQ_HOST_DIR`를 함께 설정합니다.
`hg38_primary.tar.gz`에 포함된 2,580-contig Reference가
`data/refs/hg38_primary`에 설치됩니다. 사용자가 선택하는 호환 Bait는
`data/bed/hg38/NHL_bed`의 기본 파일로 설치되며, 기존 3,366-contig vendor
Interval List는 `data/bed/hg38/NHL_bed/original`에 원본 자산으로 유지됩니다.

## 기존 설치 업데이트

분석 실행이 없는 시점에 다음을 실행합니다.

```bash
cd v2.0.0_full
bash upgrade_v2_0_0.sh --install-dir /home/user/Roche
```

업데이트는 중요 설정과 DB를 백업한 뒤 소스와 Web 이미지를 교체하고,
`migrate_v2_0_0.py`를 실행한 후 Web 서비스를 재시작합니다. Migration은
반복 실행해도 안전합니다. Reference와 기존 결과는 삭제하지 않습니다.

## 확인

```bash
curl http://localhost:8002/api/version
docker ps --filter name=roche_nxt_web
```

웹 UI 버전은 `2.1.0`이어야 합니다. 사용자 안내서는 같은 디렉터리의
`Roche_nxt_v2.0.0_User_Guide_KO.pptx`입니다. BED 루트는
`<DATA_HOST_DIR>/bed`, primary-compatible NHL Bait는
`<DATA_HOST_DIR>/bed/hg38/NHL_bed/KAPA_HyperCap_DS_NHL_Panel_capture_targets_bait.interval_list`
입니다.
