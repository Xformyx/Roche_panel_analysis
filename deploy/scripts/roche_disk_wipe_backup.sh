#!/usr/bin/env bash
# =============================================================================
# Roche disk-wipe backup
#
# Copies live ops state and reinstall assets to an external destination.
# Does nothing unless --dest is given. Never deletes or modifies source trees
# except optionally stopping/starting the web container for a clean DB copy.
#
# Roles on this machine (defaults; override with flags):
#   LIVE/OPS  = $HOME/Roche_v2
#               compose project, running web mounts, orders DB, results, .env
#   INSTALL   = $HOME/Roche_nxt
#               git tree + deploy/v2.0.0_full reinstall bundle
#   DATA      = $HOME/Roche_v2/data  (+ $HOME/roche_data symlink)
#   FASTQ     = $HOME/Roche_v2/fastq (+ $HOME/Roche/fastq symlink)
#   LEGACY    = $HOME/Roche           (symlinks into Roche_v2 / roche_data)
#
# Usage:
#   bash roche_disk_wipe_backup.sh --dest /media/usb/roche_bak --profile critical
#   bash roche_disk_wipe_backup.sh --dest /mnt/ext --profile critical,ops,bundle --dry-run
#   bash roche_disk_wipe_backup.sh --dest /mnt/ext --profile full --stop-web --checksum
# =============================================================================
set -Eeuo pipefail

if [[ -t 1 ]]; then
    C_GRN=$'\033[0;32m'; C_YEL=$'\033[1;33m'; C_RED=$'\033[0;31m'
    C_CYN=$'\033[0;36m'; C_BLD=$'\033[1m'; C_RST=$'\033[0m'
else
    C_GRN=""; C_YEL=""; C_RED=""; C_CYN=""; C_BLD=""; C_RST=""
fi
ok()   { echo "${C_GRN}✓${C_RST} $*"; }
info() { echo "${C_CYN}→${C_RST} $*"; }
warn() { echo "${C_YEL}⚠${C_RST} $*"; }
die()  { echo "${C_RED}✗${C_RST} $*" >&2; exit 1; }
h()    { echo; echo "${C_BLD}${C_CYN}── $* ──────────────────────────────${C_RST}"; }

usage() {
    cat <<'EOF'
Usage: roche_disk_wipe_backup.sh --dest DIR --profile LIST [options]

Required:
  --dest DIR              External backup root (must exist or be creatable).
                          Backup is written to DIR/roche_wipe_backup_<timestamp>/
  --profile LIST          Comma-separated profiles (see below). Required.

Profiles:
  critical   Live .env, orders*.db*, .flask_secret, symlink map, version
             markers, compose files, docker image list (~MBs)
  ops        LIVE Roche_v2 app tree excluding data/fastq/results/work/.nextflow
  install    INSTALL Roche_nxt source (excludes huge deploy/*.tar* and runtime)
  bundle     Reinstall bundle: Roche_nxt/deploy/v2.0.0_full (~tens of GB)
  data       Reference/BED under Roche_v2/data (~hundreds of GB possible)
  fastq      FASTQ under Roche_v2/fastq (~hundreds of GB possible)
  results    Analysis results under Roche_v2/results
  no-fastq   Recommended disk-wipe set WITHOUT FASTQ:
             critical + ops + bundle + data + results
             (aliases: nofastq, without-fastq)
             On this machine ~510 GiB raw; plan ~600 GB free / 1 TB drive
  full       All of the above (includes FASTQ)

Options:
  --dry-run               Show actions / rsync -n; do not write payload
  --checksum              rsync -c (slower; stronger verify)
  --stop-web              Stop web container before DB copy; restart after
  --no-stop-web           Never stop the web container (default)
  --exclude-fastq         Drop the fastq profile even if listed (e.g. with full)
  --home DIR              User home (default: $HOME)
  --ops-dir DIR           Live ops tree (default: $HOME/Roche_v2)
  --install-dir DIR       Install/git tree (default: $HOME/Roche_nxt)
  --bundle-dir DIR        Full reinstall bundle
                          (default: <install-dir>/deploy/v2.0.0_full)
  --container NAME        Web container (default: roche_nxt_web)
  -h, --help              Show this help

Safety:
  - Refuses to run without --dest and --profile
  - Never deletes source paths
  - Refuses destination inside ops/install/data/fastq trees
  - Large profiles print size estimates before copy

Examples:
  # Small critical snapshot to USB
  bash roche_disk_wipe_backup.sh --dest /media/ken/USB --profile critical --stop-web

  # Disk-wipe backup WITHOUT FASTQ (recommended default for ~600GB free)
  bash roche_disk_wipe_backup.sh --dest /mnt/ext --profile no-fastq --stop-web --checksum

  # Same as full but skip FASTQ
  bash roche_disk_wipe_backup.sh --dest /mnt/ext --profile full --exclude-fastq --dry-run

  # Plan a full disk-wipe set including FASTQ (no copy yet)
  bash roche_disk_wipe_backup.sh --dest /mnt/ext --profile full --dry-run
EOF
}

HOME_DIR="${HOME:-}"
OPS_DIR=""
INSTALL_DIR=""
BUNDLE_DIR=""
DEST_ROOT=""
PROFILES_RAW=""
DRY_RUN=false
CHECKSUM=false
STOP_WEB=false
EXCLUDE_FASTQ=false
CONTAINER_NAME="roche_nxt_web"
STAMP="$(date +%Y%m%d_%H%M%S)"
WEB_WAS_RUNNING=false
RSYNC_FLAGS=(-aH --partial --info=stats1,progress2)
SQLITE_BACKUP=true

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dest) DEST_ROOT="$2"; shift 2 ;;
        --profile) PROFILES_RAW="$2"; shift 2 ;;
        --dry-run) DRY_RUN=true; shift ;;
        --checksum) CHECKSUM=true; shift ;;
        --stop-web) STOP_WEB=true; shift ;;
        --no-stop-web) STOP_WEB=false; shift ;;
        --exclude-fastq) EXCLUDE_FASTQ=true; shift ;;
        --home) HOME_DIR="$2"; shift 2 ;;
        --ops-dir) OPS_DIR="$2"; shift 2 ;;
        --install-dir) INSTALL_DIR="$2"; shift 2 ;;
        --bundle-dir) BUNDLE_DIR="$2"; shift 2 ;;
        --container) CONTAINER_NAME="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) die "Unknown argument: $1 (try --help)" ;;
    esac
done

[[ -n "$DEST_ROOT" ]] || { usage; die "--dest is required (refusing to invent a backup target)"; }
[[ -n "$PROFILES_RAW" ]] || { usage; die "--profile is required"; }
[[ -n "$HOME_DIR" ]] || die "HOME is empty; pass --home"
OPS_DIR="${OPS_DIR:-$HOME_DIR/Roche_v2}"
INSTALL_DIR="${INSTALL_DIR:-$HOME_DIR/Roche_nxt}"
BUNDLE_DIR="${BUNDLE_DIR:-$INSTALL_DIR/deploy/v2.0.0_full}"

[[ "$CHECKSUM" == true ]] && RSYNC_FLAGS+=(-c)
[[ "$DRY_RUN" == true ]] && RSYNC_FLAGS+=(-n)

# Parse profiles into associative set
declare -A WANT=()
IFS=',' read -r -a _plist <<< "$PROFILES_RAW"
for p in "${_plist[@]}"; do
    p="$(echo "$p" | tr '[:upper:]' '[:lower:]' | xargs)"
    [[ -z "$p" ]] && continue
    case "$p" in
        critical|ops|install|bundle|data|fastq|results) WANT["$p"]=1 ;;
        no-fastq|nofastq|without-fastq)
            # Disk-wipe set without FASTQ (~510 GiB on this host)
            WANT[critical]=1; WANT[ops]=1; WANT[bundle]=1
            WANT[data]=1; WANT[results]=1
            EXCLUDE_FASTQ=true
            ;;
        full)
            WANT[critical]=1; WANT[ops]=1; WANT[install]=1
            WANT[bundle]=1; WANT[data]=1; WANT[fastq]=1; WANT[results]=1
            ;;
        *) die "Unknown profile: $p" ;;
    esac
done
if [[ "$EXCLUDE_FASTQ" == true ]]; then
    unset 'WANT[fastq]' || true
fi
[[ ${#WANT[@]} -gt 0 ]] || die "No valid profiles in --profile"

abs_path() {
    local p="$1"
    if command -v realpath >/dev/null 2>&1; then
        realpath -m "$p"
    else
        python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$p"
    fi
}

is_inside() {
    # true if $1 is inside $2
    local child parent
    child="$(abs_path "$1")"
    parent="$(abs_path "$2")"
    [[ "$child" == "$parent" || "$child" == "$parent"/* ]]
}

run() {
    if [[ "$DRY_RUN" == true ]]; then
        info "(dry-run) $*"
        return 0
    fi
    "$@"
}

ensure_dir() {
    if [[ "$DRY_RUN" == true ]]; then
        info "(dry-run) mkdir -p $1"
        return 0
    fi
    mkdir -p "$1"
}

human_du() {
    local path="$1"
    if [[ -e "$path" ]]; then
        du -sh "$path" 2>/dev/null | awk '{print $1}'
    else
        echo "missing"
    fi
}

DEST_ROOT="$(abs_path "$DEST_ROOT")"
BACKUP_DIR="$DEST_ROOT/roche_wipe_backup_${STAMP}"

# Safety: destination must not sit inside source trees we copy from
for src in "$OPS_DIR" "$INSTALL_DIR" "$BUNDLE_DIR" \
           "$OPS_DIR/data" "$OPS_DIR/fastq" "$OPS_DIR/results" \
           "$HOME_DIR/roche_data"; do
    [[ -e "$src" ]] || continue
    if is_inside "$DEST_ROOT" "$src"; then
        die "Refusing destination inside source tree: $DEST_ROOT is under $src"
    fi
done

if [[ ! -d "$DEST_ROOT" ]]; then
    ensure_dir "$DEST_ROOT" || die "Cannot create destination root: $DEST_ROOT"
fi
if [[ "$DRY_RUN" != true && ! -w "$DEST_ROOT" ]]; then
    die "Destination not writable: $DEST_ROOT"
fi

h "Roche disk-wipe backup"
info "stamp:       $STAMP"
info "home:        $HOME_DIR"
info "live/ops:    $OPS_DIR"
info "install:     $INSTALL_DIR"
info "bundle:      $BUNDLE_DIR"
info "destination: $BACKUP_DIR"
info "profiles:    ${!WANT[*]}"
info "dry-run:     $DRY_RUN"
info "checksum:    $CHECKSUM"
info "stop-web:    $STOP_WEB"
if [[ "$EXCLUDE_FASTQ" == true ]]; then
    info "fastq:       EXCLUDED (no-fastq / --exclude-fastq)"
fi

h "Size estimates"
[[ -n "${WANT[critical]:-}" ]] && info "critical:  (small — DBs + config)"
[[ -n "${WANT[ops]:-}" ]] && info "ops:       ~$(human_du "$OPS_DIR") total tree; copy excludes data/fastq/results/work"
[[ -n "${WANT[install]:-}" ]] && info "install:   ~$(human_du "$INSTALL_DIR") total; copy excludes large deploy tars + runtime"
[[ -n "${WANT[bundle]:-}" ]] && info "bundle:    $(human_du "$BUNDLE_DIR")"
[[ -n "${WANT[data]:-}" ]] && info "data:      $(human_du "$OPS_DIR/data")"
[[ -n "${WANT[fastq]:-}" ]] && info "fastq:     $(human_du "$OPS_DIR/fastq")"
[[ -n "${WANT[results]:-}" ]] && info "results:   $(human_du "$OPS_DIR/results")"
if [[ "$EXCLUDE_FASTQ" == true && -d "$OPS_DIR/fastq" ]]; then
    info "skipped:   fastq $(human_du "$OPS_DIR/fastq") (not copied)"
fi

ensure_dir "$BACKUP_DIR"
META="$BACKUP_DIR/meta"
ensure_dir "$META"

write_meta_scaffold() {
    local f
    f="$META/ROLES.txt"
    if [[ "$DRY_RUN" == true ]]; then
        info "(dry-run) write $f"
        return 0
    fi
    cat >"$f" <<EOF
# Roche role map captured $STAMP (Asia/Seoul machine-local)
HOME=$HOME_DIR
LIVE_OPS=$OPS_DIR
INSTALL=$INSTALL_DIR
BUNDLE=$BUNDLE_DIR
DATA=$OPS_DIR/data
FASTQ=$OPS_DIR/fastq
RESULTS=$OPS_DIR/results
LEGACY_ROCHE=$HOME_DIR/Roche
ROCHE_DATA_SYMLINK=$HOME_DIR/roche_data
WEB_CONTAINER=$CONTAINER_NAME
PROFILES=$PROFILES_RAW
EXCLUDE_FASTQ=$EXCLUDE_FASTQ
ACTIVE_PROFILES=${!WANT[*]}
EOF
}

record_versions() {
    local f="$META/VERSIONS.txt"
    if [[ "$DRY_RUN" == true ]]; then
        info "(dry-run) write $f"
        return 0
    fi
    {
        echo "# Captured $STAMP"
        echo "## live API"
        curl -sS --max-time 3 "http://127.0.0.1:${WEB_PORT:-8002}/api/version" 2>/dev/null || echo "(api unreachable)"
        echo
        echo "## ops version.json"
        if [[ -f "$OPS_DIR/web_ui/version.json" ]]; then
            cat "$OPS_DIR/web_ui/version.json"
        else
            echo "(missing)"
        fi
        echo
        echo "## install version.json"
        if [[ -f "$INSTALL_DIR/web_ui/version.json" ]]; then
            cat "$INSTALL_DIR/web_ui/version.json"
        else
            echo "(missing)"
        fi
        echo
        echo "## bundle markers"
        if [[ -f "$BUNDLE_DIR/PATCH_NOTES.md" ]]; then
            head -20 "$BUNDLE_DIR/PATCH_NOTES.md"
        else
            echo "(bundle PATCH_NOTES.md missing)"
        fi
        echo
        echo "## docker"
        docker ps --filter "name=^/${CONTAINER_NAME}$" --format 'container={{.Names}} image={{.Image}} status={{.Status}}' 2>/dev/null || true
        docker images --format '{{.Repository}}:{{.Tag}} {{.ID}} {{.CreatedAt}}' 2>/dev/null | grep -iE 'roche_nxt|roche_analysis' || true
        echo
        echo "## compose project"
        docker inspect "$CONTAINER_NAME" --format 'working_dir={{index .Config.Labels "com.docker.compose.project.working_dir"}} config={{index .Config.Labels "com.docker.compose.project.config_files"}} image_id={{.Image}}' 2>/dev/null || echo "(container not found)"
    } >"$f"
}

record_symlinks() {
    local f="$META/SYMLINKS.tsv"
    if [[ "$DRY_RUN" == true ]]; then
        info "(dry-run) write $f"
        return 0
    fi
    {
        echo -e "path\ttarget\tresolved"
        # Known Roche-related links under home + one level inside trees
        local candidates=(
            "$HOME_DIR/roche_data"
            "$HOME_DIR/Roche/data"
            "$HOME_DIR/Roche/fastq"
            "$INSTALL_DIR/data"
            "$OPS_DIR/data"
            "$OPS_DIR/fastq"
        )
        local p
        for p in "${candidates[@]}"; do
            if [[ -L "$p" ]]; then
                printf '%s\t%s\t%s\n' "$p" "$(readlink "$p")" "$(readlink -f "$p" 2>/dev/null || true)"
            fi
        done
        # Discover additional symlinks (depth-limited)
        find "$HOME_DIR/Roche" "$OPS_DIR" "$INSTALL_DIR" "$HOME_DIR" \
            -maxdepth 2 -type l 2>/dev/null \
            | sort -u \
            | while read -r p; do
                case "$p" in
                    *.venv*|*/.venv*|*/node_modules/*) continue ;;
                esac
                printf '%s\t%s\t%s\n' "$p" "$(readlink "$p")" "$(readlink -f "$p" 2>/dev/null || true)"
              done
    } | awk 'NR==1 || !seen[$0]++' >"$f"
}

rsync_to() {
    local src="$1" dst="$2"
    shift 2
    ensure_dir "$(dirname "$dst")"
    info "rsync $src -> $dst"
    if [[ "$DRY_RUN" == true ]]; then
        rsync "${RSYNC_FLAGS[@]}" "$@" "$src" "$dst" || true
        return 0
    fi
    rsync "${RSYNC_FLAGS[@]}" "$@" "$src" "$dst"
}

copy_file() {
    local src="$1" dst="$2"
    [[ -e "$src" ]] || { warn "skip missing: $src"; return 0; }
    ensure_dir "$(dirname "$dst")"
    info "copy $src -> $dst"
    if [[ "$DRY_RUN" == true ]]; then
        return 0
    fi
    cp -a "$src" "$dst"
}

sqlite_safe_copy() {
    local src_db="$1" dst_db="$2"
    ensure_dir "$(dirname "$dst_db")"
    if [[ "$DRY_RUN" == true ]]; then
        info "(dry-run) sqlite backup $src_db -> $dst_db"
        return 0
    fi
    if [[ "$SQLITE_BACKUP" == true ]] && command -v sqlite3 >/dev/null 2>&1; then
        info "sqlite3 .backup $src_db -> $dst_db"
        if sqlite3 "$src_db" ".backup '$dst_db'"; then
            # Also grab wal/shm if they appear mid-flight
            [[ -f "${src_db}-wal" ]] && cp -a "${src_db}-wal" "${dst_db}-wal" || true
            [[ -f "${src_db}-shm" ]] && cp -a "${src_db}-shm" "${dst_db}-shm" || true
            return 0
        fi
        warn "sqlite3 .backup failed; falling back to file copy"
    fi
    cp -a "$src_db" "$dst_db"
    [[ -f "${src_db}-wal" ]] && cp -a "${src_db}-wal" "${dst_db}-wal" || true
    [[ -f "${src_db}-shm" ]] && cp -a "${src_db}-shm" "${dst_db}-shm" || true
}

stop_web_if_needed() {
    [[ "$STOP_WEB" == true ]] || return 0
    if ! command -v docker >/dev/null 2>&1; then
        warn "docker not found; cannot stop web"
        return 0
    fi
    if docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "$CONTAINER_NAME"; then
        WEB_WAS_RUNNING=true
        info "stopping container $CONTAINER_NAME for clean DB copy"
        if [[ "$DRY_RUN" == true ]]; then
            info "(dry-run) docker stop $CONTAINER_NAME"
        else
            docker stop "$CONTAINER_NAME" >/dev/null
            ok "stopped $CONTAINER_NAME"
        fi
    else
        info "container $CONTAINER_NAME not running"
    fi
}

start_web_if_needed() {
    [[ "$STOP_WEB" == true && "$WEB_WAS_RUNNING" == true ]] || return 0
    info "restarting container $CONTAINER_NAME"
    if [[ "$DRY_RUN" == true ]]; then
        info "(dry-run) docker start $CONTAINER_NAME"
        return 0
    fi
    docker start "$CONTAINER_NAME" >/dev/null
    ok "started $CONTAINER_NAME"
}

backup_critical() {
    h "Profile: critical"
    local crit="$BACKUP_DIR/critical"
    ensure_dir "$crit/log"
    ensure_dir "$crit/config"
    ensure_dir "$crit/compose"

    # Prefer live ops .env
    copy_file "$OPS_DIR/.env" "$crit/config/Roche_v2.env"
    copy_file "$INSTALL_DIR/.env" "$crit/config/Roche_nxt.env" || true
    copy_file "$OPS_DIR/docker-compose.yml" "$crit/compose/docker-compose.yml"
    copy_file "$OPS_DIR/docker-compose.prod.yml" "$crit/compose/docker-compose.prod.yml"
    copy_file "$OPS_DIR/nextflow.config" "$crit/compose/nextflow.config"
    copy_file "$OPS_DIR/config.json" "$crit/compose/config.json"

    stop_web_if_needed

    local db
    for db in "$OPS_DIR/log"/orders*.db; do
        [[ -e "$db" ]] || continue
        sqlite_safe_copy "$db" "$crit/log/$(basename "$db")"
    done
    copy_file "$OPS_DIR/log/.flask_secret" "$crit/log/.flask_secret"
    # Extra historical DBs under ops backup/
    if [[ -d "$OPS_DIR/backup" ]]; then
        ensure_dir "$crit/ops_backup_dbs"
        find "$OPS_DIR/backup" -maxdepth 1 -type f -name 'orders*.db*' 2>/dev/null \
            | while read -r f; do
                copy_file "$f" "$crit/ops_backup_dbs/$(basename "$f")"
              done
    fi

    start_web_if_needed
    record_versions
    record_symlinks
    write_meta_scaffold
    ok "critical profile done"
}

backup_ops() {
    h "Profile: ops (live tree without bulky data)"
    [[ -d "$OPS_DIR" ]] || die "ops dir missing: $OPS_DIR"
    local dst="$BACKUP_DIR/ops/Roche_v2"
    ensure_dir "$BACKUP_DIR/ops"
    rsync_to "$OPS_DIR/" "$dst/" \
        --exclude 'data/' \
        --exclude 'fastq/' \
        --exclude 'results/' \
        --exclude 'work/' \
        --exclude '.nextflow/' \
        --exclude '.nextflow.log*' \
        --exclude '__pycache__/' \
        --exclude '*.pyc'
    ok "ops profile done"
}

backup_install() {
    h "Profile: install (Roche_nxt source, no huge deploy artifacts)"
    [[ -d "$INSTALL_DIR" ]] || die "install dir missing: $INSTALL_DIR"
    local dst="$BACKUP_DIR/install/Roche_nxt"
    ensure_dir "$BACKUP_DIR/install"
    rsync_to "$INSTALL_DIR/" "$dst/" \
        --exclude 'deploy/**/*.tar' \
        --exclude 'deploy/**/*.tar.gz' \
        --exclude 'deploy/usb*/**' \
        --exclude 'deploy/snuh_usb/**' \
        --exclude 'deploy/v1.*/**/*.tar.gz' \
        --exclude 'deploy/v2.*/**/*.tar.gz' \
        --exclude 'results/' \
        --exclude 'work/' \
        --exclude 'data/' \
        --exclude 'fastq/' \
        --exclude '.nextflow/' \
        --exclude '.nextflow.log*' \
        --exclude '__pycache__/' \
        --exclude '.git/' \
        --exclude '*.pyc'
    # Keep deploy scripts/docs without the multi-GB payload
    if [[ -d "$INSTALL_DIR/deploy/scripts" ]]; then
        rsync_to "$INSTALL_DIR/deploy/scripts/" "$dst/deploy/scripts/"
    fi
    ok "install profile done"
}

backup_bundle() {
    h "Profile: bundle (v2.0.0_full reinstall package)"
    [[ -d "$BUNDLE_DIR" ]] || die "bundle dir missing: $BUNDLE_DIR"
    local dst="$BACKUP_DIR/bundle/v2.0.0_full"
    ensure_dir "$BACKUP_DIR/bundle"
    rsync_to "$BUNDLE_DIR/" "$dst/"
    ok "bundle profile done"
}

backup_data() {
    h "Profile: data"
    [[ -d "$OPS_DIR/data" ]] || die "data dir missing: $OPS_DIR/data"
    local dst="$BACKUP_DIR/data"
    ensure_dir "$dst"
    rsync_to "$OPS_DIR/data/" "$dst/"
    ok "data profile done"
}

backup_fastq() {
    h "Profile: fastq"
    [[ -d "$OPS_DIR/fastq" ]] || die "fastq dir missing: $OPS_DIR/fastq"
    local dst="$BACKUP_DIR/fastq"
    ensure_dir "$dst"
    rsync_to "$OPS_DIR/fastq/" "$dst/"
    ok "fastq profile done"
}

backup_results() {
    h "Profile: results"
    [[ -d "$OPS_DIR/results" ]] || die "results dir missing: $OPS_DIR/results"
    local dst="$BACKUP_DIR/results"
    ensure_dir "$dst"
    rsync_to "$OPS_DIR/results/" "$dst/"
    ok "results profile done"
}

# Detect web port from ops .env if present
if [[ -f "$OPS_DIR/.env" ]]; then
    # shellcheck disable=SC1090
    WEB_PORT="$(grep -E '^WEB_PORT=' "$OPS_DIR/.env" 2>/dev/null | head -1 | cut -d= -f2- || true)"
fi
WEB_PORT="${WEB_PORT:-8002}"

# If anything fails after an intentional stop, still try to bring web back.
trap 'start_web_if_needed' EXIT

[[ -n "${WANT[critical]:-}" ]] && backup_critical
[[ -n "${WANT[ops]:-}" ]] && backup_ops
[[ -n "${WANT[install]:-}" ]] && backup_install
[[ -n "${WANT[bundle]:-}" ]] && backup_bundle
[[ -n "${WANT[data]:-}" ]] && backup_data
[[ -n "${WANT[fastq]:-}" ]] && backup_fastq
[[ -n "${WANT[results]:-}" ]] && backup_results

# critical profile already restarted web when it finished; clear flag so EXIT is a no-op
WEB_WAS_RUNNING=false
trap - EXIT

h "Writing MANIFEST"
MANIFEST="$BACKUP_DIR/MANIFEST.txt"
if [[ "$DRY_RUN" == true ]]; then
    info "(dry-run) would write $MANIFEST"
else
    {
        echo "Roche disk-wipe backup"
        echo "created: $STAMP"
        echo "profiles: $PROFILES_RAW"
        echo "live_ops: $OPS_DIR"
        echo "install: $INSTALL_DIR"
        echo "bundle: $BUNDLE_DIR"
        echo
        echo "contents:"
        find "$BACKUP_DIR" -maxdepth 3 \( -type d -o -type f \) | sort
        echo
        echo "sizes:"
        du -sh "$BACKUP_DIR"/* 2>/dev/null || true
    } >"$MANIFEST"
    ok "manifest: $MANIFEST"
fi

h "Done"
if [[ "$DRY_RUN" == true ]]; then
    ok "Dry-run complete — no payload written to $BACKUP_DIR (meta dirs may be absent)"
else
    ok "Backup written to: $BACKUP_DIR"
    du -sh "$BACKUP_DIR" || true
fi
info "Restore with: bash $(dirname "$0")/roche_disk_wipe_restore.sh --from $BACKUP_DIR --profile <same>"
