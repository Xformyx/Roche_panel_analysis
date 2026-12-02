#!/usr/bin/env bash
# =============================================================================
# Roche disk-wipe restore
#
# Restores from a directory produced by roche_disk_wipe_backup.sh.
# Never wipes source backup. Refuses to overwrite existing live paths unless
# --replace-existing is given (still never deletes the backup).
#
# Usage:
#   bash roche_disk_wipe_restore.sh --from /media/usb/roche_wipe_backup_... \
#        --profile critical --dry-run
#   bash roche_disk_wipe_restore.sh --from ... --profile critical,ops --replace-existing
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
Usage: roche_disk_wipe_restore.sh --from BACKUP_DIR --profile LIST [options]

Required:
  --from DIR              Backup directory (roche_wipe_backup_*)
  --profile LIST          Profiles to restore (comma-separated)

Profiles (same as backup):
  critical, ops, install, bundle, data, fastq, results,
  no-fastq (critical+ops+bundle+data+results; aliases: nofastq, without-fastq),
  full

Options:
  --dry-run               Show actions only
  --checksum              rsync -c
  --replace-existing      Allow writing into paths that already exist
                          (rsync still updates files; does not rm -rf trees)
  --exclude-fastq         Skip restoring FASTQ even if profile includes it
  --home DIR              Target home (default: $HOME)
  --ops-dir DIR           Live ops target (default: $HOME/Roche_v2)
  --install-dir DIR       Install target (default: $HOME/Roche_nxt)
  --bundle-dir DIR        Bundle target
                          (default: <install-dir>/deploy/v2.0.0_full)
  --restore-symlinks      Recreate links from meta/SYMLINKS.tsv
  --load-web-image        After bundle restore, docker load roche_nxt_web_*.tar.gz
  --start-web             docker compose up -d in ops dir after restore
  -h, --help

Notes:
  - After a true disk wipe, restore no-fastq (or full), then recreate symlinks.
    FASTQ can be re-staged later from the sequencer if omitted from backup.
  - critical restore puts DB/secret back under <ops>/log and .env at <ops>/.env
  - This script never deletes the backup source.
EOF
}

HOME_DIR="${HOME:-}"
OPS_DIR=""
INSTALL_DIR=""
BUNDLE_DIR=""
FROM_DIR=""
PROFILES_RAW=""
DRY_RUN=false
CHECKSUM=false
REPLACE=false
EXCLUDE_FASTQ=false
RESTORE_SYMLINKS=false
LOAD_WEB_IMAGE=false
START_WEB=false
RSYNC_FLAGS=(-aH --partial --info=stats1,progress2)

while [[ $# -gt 0 ]]; do
    case "$1" in
        --from) FROM_DIR="$2"; shift 2 ;;
        --profile) PROFILES_RAW="$2"; shift 2 ;;
        --dry-run) DRY_RUN=true; shift ;;
        --checksum) CHECKSUM=true; shift ;;
        --replace-existing) REPLACE=true; shift ;;
        --exclude-fastq) EXCLUDE_FASTQ=true; shift ;;
        --home) HOME_DIR="$2"; shift 2 ;;
        --ops-dir) OPS_DIR="$2"; shift 2 ;;
        --install-dir) INSTALL_DIR="$2"; shift 2 ;;
        --bundle-dir) BUNDLE_DIR="$2"; shift 2 ;;
        --restore-symlinks) RESTORE_SYMLINKS=true; shift ;;
        --load-web-image) LOAD_WEB_IMAGE=true; shift ;;
        --start-web) START_WEB=true; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "Unknown argument: $1 (try --help)" ;;
    esac
done

[[ -n "$FROM_DIR" ]] || { usage; die "--from is required"; }
[[ -n "$PROFILES_RAW" ]] || { usage; die "--profile is required"; }
[[ -n "$HOME_DIR" ]] || die "HOME is empty; pass --home"
[[ -d "$FROM_DIR" ]] || die "Backup dir not found: $FROM_DIR"

OPS_DIR="${OPS_DIR:-$HOME_DIR/Roche_v2}"
INSTALL_DIR="${INSTALL_DIR:-$HOME_DIR/Roche_nxt}"
BUNDLE_DIR="${BUNDLE_DIR:-$INSTALL_DIR/deploy/v2.0.0_full}"

[[ "$CHECKSUM" == true ]] && RSYNC_FLAGS+=(-c)
[[ "$DRY_RUN" == true ]] && RSYNC_FLAGS+=(-n)

declare -A WANT=()
IFS=',' read -r -a _plist <<< "$PROFILES_RAW"
for p in "${_plist[@]}"; do
    p="$(echo "$p" | tr '[:upper:]' '[:lower:]' | xargs)"
    [[ -z "$p" ]] && continue
    case "$p" in
        critical|ops|install|bundle|data|fastq|results) WANT["$p"]=1 ;;
        no-fastq|nofastq|without-fastq)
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
[[ ${#WANT[@]} -gt 0 ]] || die "No valid profiles left after parsing"

abs_path() {
    local p="$1"
    if command -v realpath >/dev/null 2>&1; then
        realpath -m "$p"
    else
        python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$p"
    fi
}

FROM_DIR="$(abs_path "$FROM_DIR")"

ensure_dir() {
    if [[ "$DRY_RUN" == true ]]; then
        info "(dry-run) mkdir -p $1"
        return 0
    fi
    mkdir -p "$1"
}

guard_target() {
    local target="$1"
    if [[ -e "$target" && "$REPLACE" != true ]]; then
        if [[ "$DRY_RUN" == true ]]; then
            warn "Target exists (would require --replace-existing): $target"
            return 0
        fi
        die "Target exists (pass --replace-existing to update in place): $target"
    fi
}

rsync_from() {
    local src="$1" dst="$2"
    shift 2
    [[ -e "$src" ]] || { warn "skip missing backup path: $src"; return 0; }
    ensure_dir "$dst"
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
    if [[ -e "$dst" && "$REPLACE" != true ]]; then
        if [[ "$DRY_RUN" == true ]]; then
            warn "would refuse overwrite without --replace-existing: $dst"
            return 0
        fi
        die "Refusing overwrite without --replace-existing: $dst"
    fi
    ensure_dir "$(dirname "$dst")"
    info "copy $src -> $dst"
    [[ "$DRY_RUN" == true ]] && return 0
    cp -a "$src" "$dst"
}

h "Roche disk-wipe restore"
info "from:     $FROM_DIR"
info "home:     $HOME_DIR"
info "ops:      $OPS_DIR"
info "install:  $INSTALL_DIR"
info "bundle:   $BUNDLE_DIR"
info "profiles: ${!WANT[*]}"
info "dry-run:  $DRY_RUN"
info "replace:  $REPLACE"
if [[ "$EXCLUDE_FASTQ" == true ]]; then
    info "fastq:    EXCLUDED (no-fastq / --exclude-fastq)"
fi

# Prefer roles from meta if present
if [[ -f "$FROM_DIR/meta/ROLES.txt" ]]; then
    info "backup roles:"
    sed -n '1,20p' "$FROM_DIR/meta/ROLES.txt" | while read -r line; do info "  $line"; done
fi

restore_critical() {
    h "Restore: critical"
    local crit="$FROM_DIR/critical"
    [[ -d "$crit" ]] || die "critical/ missing in backup"

    guard_target "$OPS_DIR"
    ensure_dir "$OPS_DIR/log"

    if [[ -f "$crit/config/Roche_v2.env" ]]; then
        copy_file "$crit/config/Roche_v2.env" "$OPS_DIR/.env"
    fi
    if [[ -f "$crit/compose/docker-compose.yml" ]]; then
        copy_file "$crit/compose/docker-compose.yml" "$OPS_DIR/docker-compose.yml"
    fi
    if [[ -f "$crit/compose/docker-compose.prod.yml" ]]; then
        copy_file "$crit/compose/docker-compose.prod.yml" "$OPS_DIR/docker-compose.prod.yml"
    fi
    if [[ -f "$crit/compose/nextflow.config" ]]; then
        copy_file "$crit/compose/nextflow.config" "$OPS_DIR/nextflow.config"
    fi
    if [[ -f "$crit/compose/config.json" ]]; then
        copy_file "$crit/compose/config.json" "$OPS_DIR/config.json"
    fi

    local f
    # Include dotfiles (e.g. .flask_secret); nullglob-safe
    shopt -s dotglob nullglob
    for f in "$crit/log"/*; do
        [[ -e "$f" ]] || continue
        copy_file "$f" "$OPS_DIR/log/$(basename "$f")"
    done
    shopt -u dotglob nullglob
    ok "critical restore staged under $OPS_DIR"
}

restore_ops() {
    h "Restore: ops"
    local src="$FROM_DIR/ops/Roche_v2"
    [[ -d "$src" ]] || die "ops/Roche_v2 missing in backup"
    guard_target "$OPS_DIR"
    ensure_dir "$OPS_DIR"
    rsync_from "$src/" "$OPS_DIR/"
    ok "ops restored"
}

restore_install() {
    h "Restore: install"
    local src="$FROM_DIR/install/Roche_nxt"
    [[ -d "$src" ]] || die "install/Roche_nxt missing in backup"
    guard_target "$INSTALL_DIR"
    ensure_dir "$INSTALL_DIR"
    rsync_from "$src/" "$INSTALL_DIR/"
    ok "install restored"
}

restore_bundle() {
    h "Restore: bundle"
    local src="$FROM_DIR/bundle/v2.0.0_full"
    [[ -d "$src" ]] || die "bundle/v2.0.0_full missing in backup"
    guard_target "$BUNDLE_DIR"
    ensure_dir "$BUNDLE_DIR"
    rsync_from "$src/" "$BUNDLE_DIR/"
    if [[ "$LOAD_WEB_IMAGE" == true ]]; then
        local img
        img="$(ls "$BUNDLE_DIR"/roche_nxt_web_*.tar.gz 2>/dev/null | head -1 || true)"
        if [[ -n "$img" ]]; then
            info "docker load -i $img"
            if [[ "$DRY_RUN" != true ]]; then
                docker load -i "$img"
            fi
        else
            warn "no roche_nxt_web_*.tar.gz in bundle"
        fi
    fi
    ok "bundle restored"
}

restore_data() {
    h "Restore: data"
    local src="$FROM_DIR/data"
    [[ -d "$src" ]] || die "data/ missing in backup"
    guard_target "$OPS_DIR/data"
    ensure_dir "$OPS_DIR/data"
    rsync_from "$src/" "$OPS_DIR/data/"
    ok "data restored"
}

restore_fastq() {
    h "Restore: fastq"
    local src="$FROM_DIR/fastq"
    [[ -d "$src" ]] || die "fastq/ missing in backup"
    guard_target "$OPS_DIR/fastq"
    ensure_dir "$OPS_DIR/fastq"
    rsync_from "$src/" "$OPS_DIR/fastq/"
    ok "fastq restored"
}

restore_results() {
    h "Restore: results"
    local src="$FROM_DIR/results"
    [[ -d "$src" ]] || die "results/ missing in backup"
    guard_target "$OPS_DIR/results"
    ensure_dir "$OPS_DIR/results"
    rsync_from "$src/" "$OPS_DIR/results/"
    ok "results restored"
}

restore_symlinks() {
    h "Restore: symlinks"
    local tsv="$FROM_DIR/meta/SYMLINKS.tsv"
    [[ -f "$tsv" ]] || { warn "no SYMLINKS.tsv"; return 0; }
    # Skip header; columns: path, target, resolved
    while IFS=$'\t' read -r path target resolved; do
        [[ "$path" == "path" ]] && continue
        [[ -z "$path" || -z "$target" ]] && continue
        # Only recreate well-known Roche links under home / trees
        case "$path" in
            "$HOME_DIR"/*|"$OPS_DIR"/*|"$INSTALL_DIR"/*) ;;
            *) warn "skip symlink outside home/ops/install: $path"; continue ;;
        esac
        info "symlink $path -> $target"
        if [[ "$DRY_RUN" == true ]]; then
            continue
        fi
        ensure_dir "$(dirname "$path")"
        if [[ -e "$path" || -L "$path" ]]; then
            if [[ "$REPLACE" == true ]]; then
                [[ -L "$path" ]] && rm -f "$path"
                [[ -e "$path" && ! -L "$path" ]] && die "Cannot replace non-symlink path: $path"
            else
                warn "exists, skip (use --replace-existing): $path"
                continue
            fi
        fi
        ln -s "$target" "$path"
    done <"$tsv"
    ok "symlinks processed"
}

[[ -n "${WANT[ops]:-}" ]] && restore_ops
[[ -n "${WANT[install]:-}" ]] && restore_install
[[ -n "${WANT[bundle]:-}" ]] && restore_bundle
[[ -n "${WANT[data]:-}" ]] && restore_data
[[ -n "${WANT[fastq]:-}" ]] && restore_fastq
[[ -n "${WANT[results]:-}" ]] && restore_results
# critical after ops so .env/DB win over any older copies in ops tree
[[ -n "${WANT[critical]:-}" ]] && restore_critical
[[ "$RESTORE_SYMLINKS" == true ]] && restore_symlinks

if [[ "$START_WEB" == true ]]; then
    h "Start web"
    compose_file="docker-compose.yml"
    [[ -f "$OPS_DIR/docker-compose.prod.yml" ]] && compose_file="docker-compose.prod.yml"
    info "docker compose -f $OPS_DIR/$compose_file up -d"
    if [[ "$DRY_RUN" != true ]]; then
        (cd "$OPS_DIR" && docker compose -f "$compose_file" up -d)
    fi
fi

h "Done"
ok "Restore actions complete (dry-run=$DRY_RUN)"
info "Verify: curl -s http://127.0.0.1:8002/api/version && docker ps --filter name=roche_nxt_web"
info "If only critical+data were restored onto a wiped disk, also reinstall app from bundle:"
info "  cd $BUNDLE_DIR && bash install_v2_0_0.sh --install-dir $OPS_DIR --data-dir $OPS_DIR/data --fastq-dir $OPS_DIR/fastq"
