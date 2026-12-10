"""
Roche_nxt Web UI - Nextflow Pipeline Manager
Order-based workflow with Dashboard, Orders, and Setup.
"""

import os
import re
import json
import glob
import shutil
import uuid
import csv
import sqlite3
import subprocess
import time
import threading
import zipfile
import psutil
from datetime import datetime
from flask import Flask, render_template, request, jsonify, send_file, g, make_response, session, Response, abort
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)

# ── Interactive Dash App Integration ──────────────────────────────────────────
# Dash is mounted at /interactive/ — disabled by default to prevent Flask conflicts.
# Enable by setting env var ENABLE_DASH=1.
if os.environ.get("ENABLE_DASH", "0") == "1":
    try:
        import interactive_app
        dash_app = interactive_app.create_dash_app(app)
        print("Interactive Dash app mounted at /interactive/")
    except ImportError as e:
        print(f"Warning: Could not initialize interactive Dash app: {e}")
    except Exception as e:
        print(f"Warning: Error initializing interactive Dash app: {e}")
# Host-mounted templates (docker) must be picked up without restarting the process
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------
BASE_DIR = os.environ.get("ROCHE_NXT_DIR", "/roche_nxt")
DATA_DIR = os.path.join(BASE_DIR, "data")
FASTQ_DIR = os.path.join(BASE_DIR, "fastq")
FASTQ_SOURCE_DIR = "/fastq_source"
FASTQ_HOST_DIR = os.environ.get("FASTQ_HOST_DIR", "")
BED_SOURCE_DIR = "/bed_source"
BED_HOST_DIR = os.environ.get("BED_HOST_DIR", "")
RESULTS_DIR = os.path.join(BASE_DIR, "results")
LOG_DIR = os.path.join(BASE_DIR, "log")
DB_FILE = os.path.join(BASE_DIR, "log", "orders_nxt.db")

# Seed data for new installations. Runtime service definitions and presets are
# database-owned and can be managed through the administrator UI.
DEFAULT_SERVICE_CATALOG = (
    {
        "id": "hematology", "panel_type": "exome", "color": "#EF4444", "icon": "droplet",
        "name_en": "Hematology", "name_ko": "혈액암",
        "subtitle_ko": "혈액암 패널",
        "description_en": "Blood cancer panel for AML, MDS, MPN, ALL and MM",
        "description_ko": "AML, MDS, MPN, ALL, MM 등 혈액 질환의 변이를 분석합니다.",
        "meta_en": "", "meta_ko": "",
    },
    {
        "id": "lymphoma", "panel_type": "exome", "color": "#0F9F8F", "icon": "network",
        "name_en": "Lymphoma", "name_ko": "림프종",
        "subtitle_ko": "림프종 패널",
        "description_en": "Somatic, germline and longitudinal cfDNA follow-up analysis",
        "description_ko": "조직의 Somatic 변이를 분석하고, Germline과 cfDNA를 통한 Longitudinal follow-up 분석을 지원합니다.",
        "meta_en": "", "meta_ko": "",
    },
    {
        "id": "oncology", "panel_type": "exome", "color": "#7C3AED", "icon": "target",
        "name_en": "Oncology", "name_ko": "종양",
        "subtitle_ko": "종양 패널",
        "description_en": "BRCA genetic testing and other cancer panel analyses",
        "description_ko": "BRCA 유전자 검사를 통해 변이 여부를 확인합니다.",
        "meta_en": "", "meta_ko": "",
    },
    {
        "id": "hereditary", "panel_type": "exome", "color": "#D89B24", "icon": "dna",
        "name_en": "Hereditary", "name_ko": "유전질환",
        "subtitle_ko": "유전성 질환 패널",
        "description_en": "Germline variant analysis for hereditary diseases",
        "description_ko": "Germline 변이를 분석하여 유전성 질환을 확인합니다.",
        "meta_en": "", "meta_ko": "",
    },
    {
        "id": "rna", "panel_type": "rna", "color": "#0891B2", "icon": "network",
        "name_en": "RNA 분석", "name_ko": "RNA 분석",
        "subtitle_ko": "RNAseq 패널",
        "description_en": "RNA expression and fusion analysis using the RNAseq pipeline",
        "description_ko": "RNA 발현과 Fusion을 RNAseq 파이프라인으로 분석합니다.",
        "meta_en": "", "meta_ko": "", "is_active": 0,
    },
)
DEFAULT_SERVICE_IDS = frozenset(service["id"] for service in DEFAULT_SERVICE_CATALOG)

PRESET_DEFAULTS = {
    "reference": "hg38", "af_threshold": 0.005, "use_umi": True,
    "bed_file": "", "bed_primary_file": "", "bed_bait_file": "",
    "seqtk_sample_size": "40000000", "seqtk_seed": "12345",
    "enable_subsampling": "false", "subsample_threshold_gb": "20",
    "fastp_options": "-g -W 5 -q 20 -u 40 -x -3 -l 75 -c",
    "min_reads": "1", "min_base_quality": "20",
    "max_read_error_rate": "0.025", "max_base_error_rate": "0.1",
    "max_no_call_fraction": "0.1", "umi_read_structure": "3M3S+T 3M3S+T",
    "sr_germline_cutoff": "0.005", "sr_min_af": "0.005", "sr_max_af": "0.35",
    "sr_min_dp": "1000", "sr_min_vd": "15", "sr_min_mq": "55",
    "sr_min_qual": "45", "sr_min_sbf": "1e-05", "sr_max_nm": "4",
    "la_reads_threshold": "1000", "la_pvalue_threshold": "0.001",
    "la_vaf_threshold": "0.1", "la_n_sim": "10000", "la_blist_type": "variant",
    "rna_star_index": "", "rna_gtf": "", "rna_bed12": "",
    "rna_fastp_options": "-g -W 5 -q 20 -u 40 -x -3 -l 50 -c",
    "rna_ctat_lib": "",
}
PRESET_CONFIG_KEYS = frozenset(PRESET_DEFAULTS)
ORDER_PRESET_FIELDS = ("reference", "af_threshold", "use_umi",
                       "bed_file", "bed_primary_file", "bed_bait_file")
MAX_CASE_FOLLOWUPS = 3


def _legacy_results_root(sample_name):
    """Legacy layout: results/<sample_name>/."""
    if not sample_name:
        return None
    return os.path.join(RESULTS_DIR, sample_name)


def _order_scoped_results_root(order_id, sample_name):
    """Preferred layout: results/<order_id>/<sample_name>/ (may not exist yet)."""
    if not order_id or not sample_name:
        return None
    return os.path.join(RESULTS_DIR, order_id, sample_name)


def _order_results_order_dir(order_id):
    """results/<order_id>/ — Force/delete wipe target."""
    if not order_id:
        return None
    return os.path.join(RESULTS_DIR, order_id)


def _order_results_root(order, allow_missing=False):
    """Absolute path to this order's sample results dir.

    Prefer results/<order_id>/<sample>/; fall back to legacy results/<sample>/.
    With allow_missing=True, return the preferred path even if it does not exist.
    """
    if not order:
        return None
    order_id = (order.get("id") or "").strip()
    sample = (order.get("sample_name") or "").strip()
    if not sample:
        return None
    preferred = _order_scoped_results_root(order_id, sample)
    legacy = _legacy_results_root(sample)
    if preferred and os.path.isdir(preferred):
        return os.path.realpath(preferred)
    if legacy and os.path.isdir(legacy):
        return os.path.realpath(legacy)
    if allow_missing and preferred:
        return preferred
    return None


def _host_to_work_nxt(host_path):
    """Map a results or BAM archive host path to its analysis-container path."""
    archive_root = os.path.realpath(BAM_ARCHIVE_DIR)
    host_real = os.path.realpath(host_path)
    if host_real.startswith(archive_root + os.sep):
        return "/bam_archive/" + os.path.relpath(host_real, archive_root).replace("\\", "/")
    return "/work_nxt/" + os.path.relpath(host_path, BASE_DIR).replace("\\", "/")


# 'hg38' is not a stable identifier: before 2026-08-26 it resolved to the full
# 3,366-contig UCSC build, after it resolves to the 2,580-contig primary-only
# build. Results from the two are not interchangeable, so orders carry the
# resolved build ('<fasta>:<contig count>') alongside the label.
_REF_FASTA_RE = re.compile(r"(ucsc\.hg38\.primary\.fasta|ucsc\.hg38\.fasta|hg19\.fa)\b")

# Contig counts of the builds we ship, used to name a build found in an old
# Nextflow report that predates REFERENCE_BUILD_INFO.
_KNOWN_BUILD_CONTIGS = {
    "ucsc.hg38.primary.fasta": 2580,
    "ucsc.hg38.fasta": 3366,
    "hg19.fa": 93,
}


def _parse_reference_build_file(path):
    """Read build_tag from a QC_report/<sample>_reference_build.txt."""
    try:
        with open(path, errors="replace") as fh:
            for line in fh:
                key, _, val = line.rstrip("\n").partition("\t")
                if key == "build_tag" and val.strip():
                    return val.strip()
    except OSError:
        pass
    return ""


def _reference_build_from_report(results_root):
    """Recover the build from pipeline_info/report.html for pre-tag orders.

    Nextflow embeds the resolved params in its HTML report, so the genome FASTA
    path is recorded even for runs made before REFERENCE_BUILD_INFO existed.
    """
    if not results_root:
        return ""
    # results_root is <...>/<order_id>/<sample>; pipeline_info sits beside it
    for candidate in (
        os.path.join(os.path.dirname(results_root), "pipeline_info", "report.html"),
        os.path.join(results_root, "pipeline_info", "report.html"),
    ):
        if not os.path.isfile(candidate):
            continue
        try:
            with open(candidate, errors="replace") as fh:
                found = _REF_FASTA_RE.search(fh.read())
        except OSError:
            continue
        if found:
            name = found.group(1)
            contigs = _KNOWN_BUILD_CONTIGS.get(name)
            return f"{name}:{contigs}" if contigs else name
    return ""


def _configured_genome_fasta(label):
    """FASTA that nextflow.config currently maps a reference label to.

    Parsed from the config rather than duplicated here so the guard can never
    disagree with what the pipeline will actually align against.
    """
    if not label:
        return ""
    try:
        with open(os.path.join(BASE_DIR, "nextflow.config"), errors="replace") as fh:
            text = fh.read()
    except OSError:
        return ""
    block = re.search(r"'%s'\s*\{(.*?)\n\s*\}" % re.escape(label), text, re.S)
    if not block:
        return ""
    found = re.search(r'fasta\s*=\s*"([^"]+)"', block.group(1))
    if not found:
        return ""
    return found.group(1).replace("${params.data_dir}", DATA_DIR)


def _current_reference_build(label):
    """Build the current config would produce for a label, or '' if unknown."""
    fasta = _configured_genome_fasta(label)
    if not fasta:
        return ""
    try:
        with open(fasta + ".fai") as fh:
            contigs = sum(1 for _ in fh)
    except OSError:
        return ""
    return f"{os.path.basename(fasta)}:{contigs}"


def _order_reference_build(order, db=None):
    """Resolved reference build for an order, or '' when it cannot be determined.

    Reads the stored column first, then the pipeline's reference_build.txt, then
    the Nextflow report. Whatever is discovered is cached back onto the order so
    the lookup happens once per order rather than on every request.
    """
    if not order:
        return ""
    stored = (order.get("reference_build") or "").strip()
    if stored:
        return stored

    results_root = _order_results_root(order)
    build = ""
    if results_root:
        sample = (order.get("sample_name") or "").strip()
        build = _parse_reference_build_file(
            os.path.join(results_root, "QC_report", f"{sample}_reference_build.txt")
        ) or _reference_build_from_report(results_root)

    if build:
        order["reference_build"] = build
        try:
            conn = db or get_db()
            conn.execute(
                "UPDATE orders SET reference_build=? WHERE id=?",
                (build, order.get("id")),
            )
            conn.commit()
        except Exception:
            app.logger.warning("reference_build 캐시 실패: %s", order.get("id"))
    return build


def _reference_build_label(build):
    """Human-readable build description, e.g. 'primary-only, 2,580 contigs'."""
    if not build:
        return "미확인"
    name, _, contigs = build.partition(":")
    kind = {
        "ucsc.hg38.primary.fasta": "primary-only",
        "ucsc.hg38.fasta": "full (alt 포함)",
        "hg19.fa": "hg19",
    }.get(name, name)
    return f"{kind}, {int(contigs):,} contigs" if contigs.isdigit() else kind


def _validate_longitudinal_peers(db, order):
    """Require completed Baseline/Germline orders on the same reference.

    Returns (baseline_order, germline_order) dicts. Raises RuntimeError on
    missing, incomplete, or mixed-assembly peers so Longitudinal cannot
    silently compare incompatible samples.
    """
    baseline_id = (order.get("baseline_order_id") or "").strip()
    germline_id = (order.get("germline_order_id") or "").strip()
    if not baseline_id or not germline_id:
        raise RuntimeError("Longitudinal 오더는 Baseline과 Germline 오더가 필요합니다.")

    followup_ref = order.get("reference") or "hg38"
    # The Followup has not run yet, so its build is whatever the current config
    # resolves to for this label — compare peers against that, not against a
    # stale stored value.
    followup_build = _current_reference_build(followup_ref)
    peers = []
    for ref_id, label in ((baseline_id, "Baseline"), (germline_id, "Germline")):
        row = db.execute("SELECT * FROM orders WHERE id=?", (ref_id,)).fetchone()
        if not row:
            raise RuntimeError(f"{label} 오더를 찾을 수 없습니다: {ref_id}")
        peer = dict_from_row(row)
        if peer.get("status") != "completed":
            raise RuntimeError(f"{label} 오더는 분석 완료(completed) 상태여야 합니다.")
        peer_ref = peer.get("reference") or "hg38"
        if peer_ref != followup_ref:
            raise RuntimeError(
                f"{label} 오더의 reference({peer_ref})가 Followup({followup_ref})과 다릅니다. "
                "같은 레퍼런스로 분석된 오더만 Longitudinal에 사용할 수 있습니다."
            )
        # Matching labels are not enough: 'hg38' named the full alt-bearing build
        # before 2026-08-26 and the primary-only build after, and the two differ
        # sharply in coverage around chr14 IGH.
        peer_build = _order_reference_build(peer, db)
        if followup_build and peer_build and peer_build != followup_build:
            raise RuntimeError(
                f"{label} 오더는 {_reference_build_label(peer_build)} 레퍼런스로 분석되었고, "
                f"Followup은 {_reference_build_label(followup_build)}로 분석됩니다. "
                f"같은 '{peer_ref}' 라벨이지만 서로 다른 빌드라 시점 간 비교가 왜곡됩니다. "
                f"{label} 오더를 현재 레퍼런스로 재분석한 뒤 사용하세요."
            )
        peers.append(peer)
    return peers[0], peers[1]


def _resolve_longitudinal_input_files(bl_order, gm_order):
    """Locate Baseline annotated VCF and Germline BAM/BAI on the host.

    Raises RuntimeError if either artifact is missing so Nextflow cannot
    fall back to the Followup's own VCF/BAM.
    """
    bl_sample = bl_order["sample_name"]
    gm_sample = gm_order["sample_name"]
    bl_root = _order_results_root(bl_order)
    gm_root = _order_results_root(gm_order)

    bl_ann_host = ""
    if bl_root:
        bl_ann_host = os.path.join(bl_root, "output", f"{bl_sample}_vardict_annotated_vcf.txt")
        if not os.path.isfile(bl_ann_host):
            bl_candidates = glob.glob(
                os.path.join(bl_root, "output", "**", f"{bl_sample}_vardict_annotated_vcf.txt"),
                recursive=True,
            )
            if bl_candidates:
                bl_ann_host = bl_candidates[0]
    if not bl_ann_host or not os.path.isfile(bl_ann_host):
        raise RuntimeError(
            f"Baseline annotated VCF를 찾을 수 없습니다 "
            f"(order={bl_order.get('id')}, sample={bl_sample}). "
            "Baseline 오더 결과가 삭제되었으면 다시 분석한 뒤 Longitudinal을 실행하세요."
        )

    gm_bam_host = ""
    if gm_root:
        gm_bam_host = os.path.join(gm_root, "output", "bam", f"{gm_sample}_clipped_sorted.bam")
    if not gm_bam_host or not os.path.isfile(gm_bam_host):
        published_candidates = _glob_in_order_results(
            gm_order, os.path.join("output", "bam", f"{gm_sample}_clipped_sorted.bam")
        )
        if published_candidates:
            gm_bam_host = published_candidates[0]
    if not gm_bam_host or not os.path.isfile(gm_bam_host):
        gm_candidates = glob.glob(
            os.path.join(BASE_DIR, "work", "**", f"{gm_sample}_clipped_sorted.bam"),
            recursive=True,
        )
        gm_candidates_real = [p for p in gm_candidates if not os.path.islink(p)]
        if gm_candidates_real:
            gm_bam_host = gm_candidates_real[0]
        elif gm_candidates:
            gm_bam_host = os.path.realpath(gm_candidates[0])
    if not gm_bam_host or not os.path.isfile(gm_bam_host):
        raise RuntimeError(
            f"Germline BAM을 찾을 수 없습니다 "
            f"(order={gm_order.get('id')}, sample={gm_sample}). "
            "Germline 오더 결과가 삭제되었으면 다시 분석한 뒤 Longitudinal을 실행하세요."
        )

    gm_bai_host = gm_bam_host + ".bai"
    if not os.path.isfile(gm_bai_host):
        alt_bai = gm_bam_host[:-4] + ".bai"
        if os.path.isfile(alt_bai):
            gm_bai_host = alt_bai
        else:
            raise RuntimeError(f"Germline BAI를 찾을 수 없습니다: {gm_bam_host}")

    return bl_ann_host, gm_bam_host, gm_bai_host


def _glob_in_order_results(order, pattern):
    """glob under the order results root (pattern may include **)."""
    root = _order_results_root(order)
    matches = glob.glob(os.path.join(root, pattern), recursive=True) if root else []
    if ".bam" in pattern.lower() or ".bai" in pattern.lower():
        archive_dir = _order_archive_dir(order)
        if archive_dir:
            matches.extend(glob.glob(os.path.join(archive_dir, pattern), recursive=True))
    return sorted(set(matches))


def _order_archive_dir(order):
    rel = str((order or {}).get("bam_archive_path") or "").strip()
    if not rel:
        return ""
    root = os.path.realpath(BAM_ARCHIVE_DIR)
    candidate = os.path.realpath(os.path.join(root, rel))
    if candidate == root or not candidate.startswith(root + os.sep):
        return ""
    return candidate


def _find_sample_results_roots(sample_name):
    """All on-disk results roots for a sample (order-scoped + legacy), newest first."""
    if not sample_name:
        return []
    roots = []
    for p in glob.glob(os.path.join(RESULTS_DIR, "*", sample_name)):
        if os.path.isdir(p):
            roots.append(p)
    legacy = _legacy_results_root(sample_name)
    if legacy and os.path.isdir(legacy) and legacy not in roots:
        # Avoid mistaking results/<order_id> when sample_name equals an order id leaf
        if not os.path.isdir(os.path.join(legacy, sample_name)):
            roots.append(legacy)
    roots.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return roots


def _glob_under_sample_results(sample_name, pattern):
    """glob pattern under every results root for sample_name (newest roots first)."""
    hits = []
    for root in _find_sample_results_roots(sample_name):
        hits.extend(glob.glob(os.path.join(root, pattern), recursive=True))
    # de-dupe preserving order
    seen = set()
    out = []
    for h in hits:
        if h not in seen:
            seen.add(h)
            out.append(h)
    return out


def _expression_summary_paths():
    """All expression summary TSVs (legacy + order-scoped layouts)."""
    patterns = [
        os.path.join(RESULTS_DIR, "*", "expression_plots", "*_expression_summary.tsv"),
        os.path.join(RESULTS_DIR, "*", "*", "expression_plots", "*_expression_summary.tsv"),
    ]
    hits = []
    for pat in patterns:
        hits.extend(glob.glob(pat))
    return sorted(set(hits))


def _get_flask_secret_key():
    key = os.environ.get("FLASK_SECRET_KEY", "").strip()
    if key:
        return key
    sk_path = os.path.join(os.path.dirname(DB_FILE), ".flask_secret")
    try:
        if os.path.isfile(sk_path):
            with open(sk_path, "r") as f:
                return f.read().strip()
        os.makedirs(os.path.dirname(sk_path), exist_ok=True)
        key = os.urandom(32).hex()
        with open(sk_path, "w") as f:
            f.write(key)
        os.chmod(sk_path, 0o600)
        return key
    except Exception:
        return "dev-insecure-change-me"


app.secret_key = _get_flask_secret_key()

# ---------------------------------------------------------------------------
# Application version  (loaded from version.json alongside app.py)
# ---------------------------------------------------------------------------
def _load_app_version() -> str:
    try:
        _vpath = os.path.join(os.path.dirname(__file__), "version.json")
        with open(_vpath, "r", encoding="utf-8") as _vf:
            return json.load(_vf).get("version", "")
    except Exception:
        return ""

APP_VERSION = _load_app_version()

HOST_DIR = os.environ.get("HOST_DIR", "/home/ken/Roche_nxt")
ANALYSIS_IMAGE = os.environ.get("ANALYSIS_IMAGE", "roche_nxt_analysis:latest")
BAM_ARCHIVE_DIR = "/bam_archive"
BAM_BACKUP_HOST_DIR = os.environ.get("BAM_BACKUP_HOST_DIR", "").strip()
HOST_BROWSER_DIR = "/host_browser"
HOST_BROWSER_ROOT = os.environ.get(
    "HOST_BROWSER_ROOT", os.path.dirname(HOST_DIR),
).strip()
LIFTOVER_CHAIN_HG38_TO_HG19 = os.environ.get(
    "LIFTOVER_CHAIN_HG38_TO_HG19",
    "/liftover/hg38ToHg19.over.chain.gz",
)

# ---------------------------------------------------------------------------
# Feature flags — all features enabled by default (no license required).
# ---------------------------------------------------------------------------
FEATURES = {"hg19_view": True}
LICENSE_META = {"customer": "", "issued": "", "expires": "", "dev_mode": False}

ENABLE_LONGITUDINAL = True
ENABLE_IGV = True
ENABLE_HG19_VIEW = True

# ---------------------------------------------------------------------------
# Resource limits  (0 = auto-detect)
# ---------------------------------------------------------------------------
ESTIMATED_CPUS_PER_SAMPLE = 20
ESTIMATED_MEM_GB_PER_SAMPLE = 30

def detect_system_resources():
    """Return (total_cpus, total_memory_gb) of the host."""
    cpus = psutil.cpu_count(logical=True) or 4
    mem_gb = int(psutil.virtual_memory().total / (1024 ** 3))
    return cpus, mem_gb


def get_resource_limits():
    """Resolve effective max_cpus, max_memory, max_concurrent from env/settings/auto."""
    env_cpus = int(os.environ.get("MAX_CPUS", "0"))
    env_mem = int(os.environ.get("MAX_MEMORY", "0"))
    env_conc = int(os.environ.get("MAX_CONCURRENT_SAMPLES", "0"))

    sys_cpus, sys_mem = detect_system_resources()

    max_cpus = env_cpus if env_cpus > 0 else sys_cpus
    max_mem = env_mem if env_mem > 0 else sys_mem

    if env_conc > 0:
        max_conc = env_conc
    else:
        conc_by_cpu = max(1, max_cpus // ESTIMATED_CPUS_PER_SAMPLE)
        conc_by_mem = max(1, max_mem // ESTIMATED_MEM_GB_PER_SAMPLE)
        max_conc = min(conc_by_cpu, conc_by_mem)

    return max_cpus, max_mem, max_conc

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
def get_db():
    if "db" not in g:
        os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)
        g.db = sqlite3.connect(DB_FILE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA journal_mode=WAL")
    return g.db


@app.teardown_appcontext
def close_db(exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.before_request
def _require_auth():
    ep = request.endpoint
    if ep == "static" or (request.path or "").startswith("/static/"):
        return None
    if ep in ("index", "favicon", "api_explorer"):
        return None
    if ep in ("auth_me", "api_version"):
        return None
    if ep == "auth_login" and request.method == "POST":
        return None
    # Allow API key authentication (for external CLI / LIS integration)
    if _api_key_auth():
        return None

    uid = session.get("user_id")
    if not uid:
        return jsonify({"error": "Unauthorized", "code": "auth_required"}), 401
    urow = get_user_by_id(uid)
    if not urow:
        session.clear()
        return jsonify({"error": "Unauthorized", "code": "auth_required"}), 401
    if urow.get("must_change_password"):
        if ep in ("auth_change_password", "auth_logout", "auth_me"):
            return None
        return jsonify({"error": "Password change required", "code": "must_change_password"}), 403
    return None


def init_db():
    os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)
    conn = sqlite3.connect(DB_FILE)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS orders (
        id              TEXT PRIMARY KEY,
        order_name      TEXT NOT NULL,
        patient_name    TEXT DEFAULT '',
        patient_dob     TEXT DEFAULT '',
        chart_number    TEXT DEFAULT '',
        department      TEXT DEFAULT '',
        doctor_name     TEXT DEFAULT '',
        diagnosis       TEXT DEFAULT '',
        doctor_comment  TEXT DEFAULT '',
        sample_name     TEXT NOT NULL,
        r1_fastq        TEXT NOT NULL,
        r2_fastq        TEXT NOT NULL,
        reference       TEXT DEFAULT 'hg38',
        profile         TEXT DEFAULT 'docker',
        af_threshold    REAL DEFAULT 0.005,
        bed_file        TEXT DEFAULT '',
        bed_primary_file    TEXT DEFAULT '',
        bed_bait_file       TEXT DEFAULT '',
        delete_intermediate TEXT DEFAULT 'Y',
        order_type      TEXT DEFAULT 'baseline',
        baseline_order_id   TEXT DEFAULT '',
        germline_order_id   TEXT DEFAULT '',
        followup_order_ids  TEXT DEFAULT '',
        status          TEXT DEFAULT 'registered',
        nf_run_name     TEXT DEFAULT '',
        nf_work_dir     TEXT DEFAULT '',
        pid             INTEGER DEFAULT 0,
        error_message   TEXT DEFAULT '',
        created_at      TEXT,
        updated_at      TEXT,
        started_at      TEXT,
        completed_at    TEXT,
        created_by_user_id   TEXT DEFAULT '',
        analysis_by_user_id  TEXT DEFAULT '',
        container_name  TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS settings (
        key   TEXT PRIMARY KEY,
        value TEXT
    );
    CREATE TABLE IF NOT EXISTS services (
        id                    TEXT PRIMARY KEY,
        name_en               TEXT NOT NULL,
        name_ko               TEXT DEFAULT '',
        subtitle_ko           TEXT DEFAULT '',
        description_en        TEXT DEFAULT '',
        description_ko        TEXT DEFAULT '',
        color                 TEXT DEFAULT '#2563EB',
        icon                  TEXT DEFAULT 'target',
        panel_type            TEXT NOT NULL DEFAULT 'exome',
        workflow_type         TEXT NOT NULL DEFAULT 'exome',
        supports_longitudinal INTEGER NOT NULL DEFAULT 0,
        is_active             INTEGER NOT NULL DEFAULT 1,
        display_order         INTEGER NOT NULL DEFAULT 0,
        created_at            TEXT NOT NULL,
        updated_at            TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS service_presets (
        id          TEXT PRIMARY KEY,
        service_id  TEXT NOT NULL,
        name        TEXT NOT NULL,
        is_default  INTEGER NOT NULL DEFAULT 0,
        config_json TEXT NOT NULL,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    );
    CREATE UNIQUE INDEX IF NOT EXISTS idx_service_presets_name
        ON service_presets(service_id, name);
    CREATE UNIQUE INDEX IF NOT EXISTS idx_service_presets_default
        ON service_presets(service_id) WHERE is_default=1;
    CREATE TABLE IF NOT EXISTS analysis_cases (
        id            TEXT PRIMARY KEY,
        service_id    TEXT NOT NULL,
        analysis_mode TEXT NOT NULL,
        chart_number  TEXT NOT NULL,
        patient_name  TEXT DEFAULT '',
        patient_dob   TEXT DEFAULT '',
        diagnosis     TEXT DEFAULT '',
        status        TEXT NOT NULL DEFAULT 'active',
        created_at    TEXT NOT NULL,
        updated_at    TEXT NOT NULL,
        created_by    TEXT DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_analysis_cases_service
        ON analysis_cases(service_id, created_at DESC);
    CREATE INDEX IF NOT EXISTS idx_analysis_cases_chart
        ON analysis_cases(chart_number);
    CREATE TABLE IF NOT EXISTS users (
        id                   TEXT PRIMARY KEY,
        password_hash        TEXT NOT NULL,
        role                 TEXT NOT NULL DEFAULT 'user',
        name                 TEXT NOT NULL DEFAULT '',
        affiliation          TEXT DEFAULT '',
        phone                TEXT DEFAULT '',
        email                TEXT DEFAULT '',
        must_change_password INTEGER NOT NULL DEFAULT 1,
        created_at           TEXT,
        created_by           TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS variant_lists (
        id          TEXT PRIMARY KEY,
        list_type   TEXT NOT NULL,   -- 'blacklist' | 'whitelist' | 'onhold'
        entry_type  TEXT NOT NULL DEFAULT 'position',  -- 'cnumber' | 'position'
        cnumber     TEXT DEFAULT '',
        chrom       TEXT DEFAULT '',
        pos         INTEGER DEFAULT 0,
        ref         TEXT DEFAULT '',
        alt         TEXT DEFAULT '',
        gene        TEXT DEFAULT '',
        note        TEXT DEFAULT '',
        created_at  TEXT,
        updated_at  TEXT
    );
    """)
    for col, coldef in [
        ("order_type", "TEXT DEFAULT 'baseline'"),
        ("baseline_order_id", "TEXT DEFAULT ''"),
        ("germline_order_id", "TEXT DEFAULT ''"),
        ("followup_order_ids", "TEXT DEFAULT ''"),
        ("reuse_work_order_id", "TEXT DEFAULT ''"),
        ("created_by_user_id", "TEXT DEFAULT ''"),
        ("analysis_by_user_id", "TEXT DEFAULT ''"),
        ("subsample_info", "TEXT DEFAULT ''"),
        ("use_umi",          "TEXT DEFAULT ''"),
        ("panel_type",       "TEXT DEFAULT 'exome'"),
        ("container_name",   "TEXT DEFAULT ''"),
        ("bed_primary_file", "TEXT DEFAULT ''"),
        ("bed_bait_file",    "TEXT DEFAULT ''"),
        # Resolved reference build, e.g. 'ucsc.hg38.primary.fasta:2580'. The
        # 'reference' label is ambiguous across versions — see _order_reference_build.
        ("reference_build",  "TEXT DEFAULT ''"),
        ("service_id",       "TEXT DEFAULT 'lymphoma'"),
        ("preset_id",        "TEXT DEFAULT ''"),
        ("preset_name",      "TEXT DEFAULT ''"),
        ("preset_snapshot",  "TEXT DEFAULT ''"),
        ("case_id",          "TEXT DEFAULT ''"),
        ("specimen_role",    "TEXT DEFAULT ''"),
        ("followup_sequence", "INTEGER"),
        ("collected_at",     "TEXT DEFAULT ''"),
        ("bam_archive_path", "TEXT DEFAULT ''"),
        ("bam_archive_status", "TEXT DEFAULT ''"),
        ("bam_archive_error", "TEXT DEFAULT ''"),
        # How a queued order should start: start | resume | force
        ("pending_launch", "TEXT DEFAULT ''"),
    ]:
        try:
            conn.execute(f"ALTER TABLE orders ADD COLUMN {col} {coldef}")
        except sqlite3.OperationalError:
            pass
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_orders_case_role "
        "ON orders(case_id, specimen_role, followup_sequence)"
    )

    # variant_lists migrations
    for col, coldef in [
        ("category", "TEXT DEFAULT ''"),
        ("ratio",    "TEXT DEFAULT ''"),
        ("genome",   "TEXT DEFAULT 'hg38'"),   # 'hg38' | 'hg19' | 'any'
    ]:
        try:
            conn.execute(f"ALTER TABLE variant_lists ADD COLUMN {col} {coldef}")
        except sqlite3.OperationalError:
            pass
    # Back-fill genome='any' for cnumber and gene entries (reference-independent)
    conn.execute(
        "UPDATE variant_lists SET genome='any' WHERE entry_type IN ('cnumber','gene') AND (genome IS NULL OR genome='hg38')"
    )

    # Legacy: unused columns / settings keys removed from UI
    try:
        conn.execute("ALTER TABLE orders DROP COLUMN remove_bams")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        "DELETE FROM settings WHERE key IN ('nf_resume', 'remove_bam', 'remove_bams')"
    )
    conn.execute(
        "UPDATE orders SET service_id='lymphoma' "
        "WHERE service_id IS NULL OR TRIM(service_id)=''"
    )
    # Service catalog v2: BRCA belongs to Oncology. Lymphoma MRD is a preset
    # of Lymphoma, never Hematology (the latter is EONE's custom blood panel).
    conn.execute("UPDATE orders SET service_id='oncology' WHERE service_id='brca'")
    conn.execute("UPDATE orders SET service_id='lymphoma' WHERE service_id='lymphoma_mrd'")
    if not conn.execute(
        "SELECT 1 FROM service_presets WHERE service_id='oncology' LIMIT 1"
    ).fetchone():
        conn.execute(
            "UPDATE service_presets SET service_id='oncology' WHERE service_id='brca'"
        )
    else:
        conn.execute("DELETE FROM service_presets WHERE service_id='brca'")

    # Preserve an old MRD preset under Lymphoma. This also repairs the brief
    # v2 migration that incorrectly renamed lymphoma_mrd to hematology.
    legacy_mrd_rows = conn.execute(
        "SELECT id, service_id, name, config_json FROM service_presets "
        "WHERE service_id IN ('lymphoma_mrd','hematology')"
    ).fetchall()
    for preset_id, old_service, old_name, raw_config in legacy_mrd_rows:
        try:
            old_config = json.loads(raw_config or "{}")
            is_mrd = (
                old_service == "lymphoma_mrd"
                or (
                    old_service == "hematology"
                    and old_name == "Default"
                    and old_config.get("reference") == "hg19"
                    and float(old_config.get("af_threshold", -1)) == 0.001
                )
            )
        except (TypeError, ValueError, json.JSONDecodeError):
            is_mrd = old_service == "lymphoma_mrd"
        if not is_mrd:
            continue
        if conn.execute(
            "SELECT 1 FROM service_presets "
            "WHERE service_id='lymphoma' AND name='MRD Default' LIMIT 1"
        ).fetchone():
            conn.execute("DELETE FROM service_presets WHERE id=?", (preset_id,))
        else:
            conn.execute(
                "UPDATE service_presets "
                "SET service_id='lymphoma', name='MRD Default', is_default=0 "
                "WHERE id=?",
                (preset_id,),
            )

    if not conn.execute("SELECT 1 FROM users WHERE id='admin'").fetchone():
        now_u = datetime.now().isoformat()
        conn.execute(
            """INSERT INTO users (id, password_hash, role, name, must_change_password, created_at, created_by)
               VALUES (?,?,?,?,?,?,?)""",
            (
                "admin",
                generate_password_hash("admin1234"),
                "admin",
                "Administrator",
                1,
                now_u,
                "system",
            ),
        )

    # Recovery: set admin password to admin1234 (one-time). Remove env after use.
    if os.environ.get("ROCHE_NXT_RESET_ADMIN_PASSWORD", "").lower() in ("1", "true", "yes"):
        conn.execute(
            "UPDATE users SET password_hash=?, must_change_password=1 WHERE id='admin'",
            (generate_password_hash("admin1234"),),
        )

    cur = conn.execute("SELECT COUNT(*) FROM settings")
    if cur.fetchone()[0] == 0:
        defaults = {
            "max_concurrent_samples": "3",
            "default_af_threshold": "0.005",
            "default_reference": "hg38",
            "default_profile": "docker",
            "delete_intermediate": "Y",
            "fastq_base_dir": "",
        }
        conn.executemany(
            "INSERT INTO settings (key, value) VALUES (?, ?)",
            defaults.items(),
        )

    now_service = datetime.now().isoformat()
    for display_order, definition in enumerate(DEFAULT_SERVICE_CATALOG, start=1):
        workflow_type = "lymphoma" if definition["id"] == "lymphoma" else definition["panel_type"]
        conn.execute(
            """INSERT OR IGNORE INTO services
               (id, name_en, name_ko, subtitle_ko, description_en, description_ko,
                color, icon, panel_type, workflow_type, supports_longitudinal,
                is_active, display_order, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                definition["id"], definition["name_en"], definition.get("name_ko", ""),
                definition.get("subtitle_ko", ""), definition.get("description_en", ""),
                definition.get("description_ko", ""), definition.get("color", "#2563EB"),
                definition.get("icon", "target"), definition.get("panel_type", "exome"),
                workflow_type, int(definition["id"] == "lymphoma"),
                int(definition.get("is_active", 1)), display_order,
                now_service, now_service,
            ),
        )

    setting_values = {
        row[0]: row[1] for row in conn.execute("SELECT key, value FROM settings")
    }
    base_config = dict(PRESET_DEFAULTS)
    for key in PRESET_CONFIG_KEYS:
        if key in setting_values:
            base_config[key] = setting_values[key]
    base_config["reference"] = setting_values.get("default_reference", base_config["reference"])
    base_config["af_threshold"] = float(
        setting_values.get("default_af_threshold", base_config["af_threshold"])
    )
    base_config["use_umi"] = str(
        setting_values.get("enable_umi", base_config["use_umi"])
    ).lower() in ("true", "1", "yes", "on", "y")
    service_overrides = {
        "hematology": {"reference": "hg38", "af_threshold": 0.005, "use_umi": True},
        "lymphoma": {"reference": "hg38", "af_threshold": 0.005, "use_umi": True},
        "oncology": {"reference": "hg38", "af_threshold": 0.2, "use_umi": False},
        "hereditary": {"reference": "hg38", "af_threshold": 0.2, "use_umi": False},
        "rna": {"reference": "hg38", "af_threshold": 0.005, "use_umi": False},
    }
    now_p = datetime.now().isoformat()
    service_ids = [
        row[0] for row in conn.execute(
            "SELECT id FROM services ORDER BY display_order, id"
        )
    ]
    for service_id in service_ids:
        if not conn.execute(
            "SELECT 1 FROM service_presets WHERE service_id=? LIMIT 1", (service_id,)
        ).fetchone():
            config = dict(base_config)
            config.update(service_overrides.get(service_id, {}))
            conn.execute(
                """INSERT INTO service_presets
                   (id, service_id, name, is_default, config_json, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?)""",
                ("preset-" + uuid.uuid4().hex, service_id, "Default", 1,
                 json.dumps(config, ensure_ascii=False, sort_keys=True), now_p, now_p),
            )
    conn.commit()
    conn.close()


def dict_from_row(row):
    return dict(row) if row else None


def _service_from_row(row):
    service = dict_from_row(row)
    if not service:
        return None
    service["supports_longitudinal"] = bool(service["supports_longitudinal"])
    service["is_active"] = bool(service["is_active"])
    return service


def _get_service(db, service_id, active_only=False):
    sql = "SELECT * FROM services WHERE id=?"
    if active_only:
        sql += " AND is_active=1"
    return _service_from_row(db.execute(sql, (service_id,)).fetchone())


def get_user_by_id(user_id):
    if not user_id:
        return None
    db = get_db()
    row = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return dict_from_row(row)


def find_user_for_login(login_id):
    """Resolve user by id case-insensitively (e.g. Admin vs admin)."""
    if not login_id:
        return None
    db = get_db()
    row = db.execute("SELECT * FROM users WHERE LOWER(id)=LOWER(?)", (login_id.strip(),)).fetchone()
    return dict_from_row(row)


def is_admin_user(user_id):
    row = get_user_by_id(user_id)
    return bool(row and row.get("role") == "admin")


def request_sees_all_orders():
    """Admin sessions and the shared LIS/CLI key are not limited to one owner.

    A valid API key has no session user. It is a system credential, so order
    and case queries stay unscoped. Empty created_by values stay visible only
    through this path.
    """
    if _api_key_auth():
        return True
    return is_admin_user(session.get("user_id"))


def _owner_predicate(column):
    """Return (sql, params) restricting a column to the signed-in user."""
    if request_sees_all_orders():
        return "", []
    return f"{column}=?", [session.get("user_id") or ""]


def _iter_order_ids(values):
    found = []
    for value in values:
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            found.extend(_iter_order_ids(value))
            continue
        for part in str(value).split(","):
            part = part.strip()
            if part:
                found.append(part)
    return found


def _assert_orders_visible(db, values):
    """Reject references to orders the caller is not allowed to see."""
    if request_sees_all_orders():
        return
    uid = session.get("user_id") or ""
    for order_id in _iter_order_ids(values):
        row = db.execute(
            "SELECT created_by_user_id FROM orders WHERE id=?", (order_id,)
        ).fetchone()
        if not row or (row["created_by_user_id"] or "") != uid:
            raise ValueError("참조 오더를 찾을 수 없습니다.")


def _reassign_records_to_user(db, user_id, order_id=None, case_id=None):
    """Move an order, or a whole case, to another registered user.

    A case is never split across registrars. Reassigning any order that
    belongs to a case updates the case and every order in it.
    """
    target = find_user_for_login(user_id)
    if not target:
        raise ValueError("등록된 사용자가 아닙니다.")
    owner = target["id"]
    now = datetime.now().isoformat()
    resolved_case = (case_id or "").strip()
    if order_id and not resolved_case:
        row = db.execute(
            "SELECT id, case_id FROM orders WHERE id=?", (order_id,)
        ).fetchone()
        if not row:
            raise LookupError("Order not found")
        resolved_case = (row["case_id"] or "").strip()
        if not resolved_case:
            db.execute(
                "UPDATE orders SET created_by_user_id=?, updated_at=? WHERE id=?",
                (owner, now, order_id),
            )
            return {"user_id": owner, "case_id": "", "updated_orders": 1}
    if not resolved_case:
        raise LookupError("Order not found")
    case = db.execute(
        "SELECT id FROM analysis_cases WHERE id=?", (resolved_case,)
    ).fetchone()
    if not case:
        raise LookupError("Case not found")
    cursor = db.execute(
        "UPDATE orders SET created_by_user_id=?, updated_at=? WHERE case_id=?",
        (owner, now, resolved_case),
    )
    db.execute(
        "UPDATE analysis_cases SET created_by=?, updated_at=? WHERE id=?",
        (owner, now, resolved_case),
    )
    return {
        "user_id": owner,
        "case_id": resolved_case,
        "updated_orders": cursor.rowcount,
    }


@app.before_request
def _enforce_record_scope():
    """Hide another user's order or case when it is opened by id."""
    view_args = request.view_args or {}
    order_id = view_args.get("order_id")
    case_id = view_args.get("case_id")
    if not order_id and not case_id:
        return None
    if request_sees_all_orders():
        return None
    uid = session.get("user_id") or ""
    db = get_db()
    if order_id:
        row = db.execute(
            "SELECT created_by_user_id FROM orders WHERE id=?", (order_id,)
        ).fetchone()
        if row is not None and (row["created_by_user_id"] or "") != uid:
            return jsonify({"error": "Not found"}), 404
    if case_id:
        row = db.execute(
            "SELECT created_by FROM analysis_cases WHERE id=?", (case_id,)
        ).fetchone()
        if row is not None and (row["created_by"] or "") != uid:
            return jsonify({"error": "Not found"}), 404
    return None


def _normalize_preset_config(config, base=None):
    if not isinstance(config, dict):
        raise ValueError("config must be a JSON object")
    unknown = set(config) - PRESET_CONFIG_KEYS
    if unknown:
        raise ValueError("unsupported config keys: " + ", ".join(sorted(unknown)))
    result = dict(PRESET_DEFAULTS if base is None else base)
    result.update(config)
    if result.get("reference") not in ("hg19", "hg38"):
        raise ValueError("config.reference must be 'hg19' or 'hg38'")
    try:
        result["af_threshold"] = float(result["af_threshold"])
    except (TypeError, ValueError):
        raise ValueError("config.af_threshold must be numeric")
    if not 0 <= result["af_threshold"] <= 1:
        raise ValueError("config.af_threshold must be between 0 and 1")
    umi = result.get("use_umi")
    if isinstance(umi, str):
        if umi.strip().lower() not in ("true", "false", "1", "0", "yes", "no", "y", "n"):
            raise ValueError("config.use_umi must be boolean")
        umi = umi.strip().lower() in ("true", "1", "yes", "y")
    if not isinstance(umi, bool):
        raise ValueError("config.use_umi must be boolean")
    result["use_umi"] = umi
    for key in ("bed_file", "bed_primary_file", "bed_bait_file"):
        if result.get(key) is None:
            result[key] = ""
        if not isinstance(result[key], str):
            raise ValueError(f"config.{key} must be a string")
    for key in PRESET_CONFIG_KEYS - {
        "reference", "af_threshold", "use_umi",
        "bed_file", "bed_primary_file", "bed_bait_file",
    }:
        if isinstance(result.get(key), (dict, list)) or result.get(key) is None:
            raise ValueError(f"config.{key} must be a scalar value")
        result[key] = str(result[key])
    return result


def _preset_from_row(row):
    preset = dict_from_row(row)
    if not preset:
        return None
    try:
        config = json.loads(preset.pop("config_json"))
    except (TypeError, ValueError):
        config = {}
    preset["is_default"] = bool(preset["is_default"])
    preset["config"] = config
    preset.update(config)
    return preset


def _resolve_order_preset(db, service_id, preset_id=None):
    if not _get_service(db, service_id, active_only=True):
        raise ValueError("invalid service_id")
    if preset_id:
        row = db.execute(
            "SELECT * FROM service_presets WHERE id=? AND service_id=?",
            (preset_id, service_id),
        ).fetchone()
    else:
        row = db.execute(
            """SELECT * FROM service_presets WHERE service_id=?
               ORDER BY is_default DESC, created_at ASC LIMIT 1""",
            (service_id,),
        ).fetchone()
    if not row:
        raise ValueError("preset_id does not belong to service_id")
    return dict_from_row(row), _normalize_preset_config(json.loads(row["config_json"]))


def _snapshot_with_order_overrides(config, data):
    resolved = dict(config)
    for key in ORDER_PRESET_FIELDS:
        if key not in data:
            continue
        value = data[key]
        if key == "use_umi":
            if isinstance(value, str):
                value = value.strip().lower() in ("y", "yes", "true", "1")
            else:
                value = bool(value)
        resolved[key] = value
    return _normalize_preset_config(resolved)


def _order_values_from_snapshot(snapshot):
    return {
        "reference": snapshot["reference"],
        "af_threshold": snapshot["af_threshold"],
        "use_umi": "Y" if snapshot["use_umi"] else "N",
        "bed_file": snapshot["bed_file"],
        "bed_primary_file": snapshot["bed_primary_file"],
        "bed_bait_file": snapshot["bed_bait_file"],
    }


def _propagate_preset_to_orders(db, preset_id, preset_name, config, now=None):
    """Copy a preset onto every order that still selects it.

    The preset is the source of the order's analysis settings. A later edit of
    one order remains until this preset is saved again. An analysis that has
    already started keeps the parameters it was launched with.
    """
    snapshot = _normalize_preset_config(config)
    resolved = _order_values_from_snapshot(snapshot)
    now = now or datetime.now().isoformat()
    rows = db.execute(
        "SELECT id, case_id, sample_name FROM orders WHERE preset_id=?",
        (preset_id,),
    ).fetchall()
    reference = resolved["reference"]
    for row in rows:
        case_id = (row["case_id"] or "").strip()
        if not case_id:
            continue
        peer = db.execute(
            """SELECT sample_name, reference FROM orders
               WHERE case_id=? AND id!=? AND IFNULL(preset_id, '')!=?
                 AND IFNULL(reference, '')!='' AND reference!=?
               LIMIT 1""",
            (case_id, row["id"], preset_id, reference),
        ).fetchone()
        if peer:
            raise ValueError(
                f"{row['sample_name']}와 같은 Case의 {peer['sample_name']}는 "
                f"Reference {peer['reference']}입니다. Preset Reference를 "
                f"{reference}로 바꾸면 한 Case 안에서 Reference가 달라집니다."
            )
    snapshot_json = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    for row in rows:
        db.execute(
            """UPDATE orders
               SET preset_name=?, preset_snapshot=?,
                   reference=?, af_threshold=?, use_umi=?,
                   bed_file=?, bed_primary_file=?, bed_bait_file=?,
                   updated_at=?
               WHERE id=?""",
            (
                preset_name, snapshot_json,
                resolved["reference"], resolved["af_threshold"], resolved["use_umi"],
                resolved["bed_file"], resolved["bed_primary_file"], resolved["bed_bait_file"],
                now, row["id"],
            ),
        )
    return len(rows)


def _validate_reference_bed_compatibility(reference, values):
    """Reject BED paths whose directory explicitly names a different assembly."""
    reference = str(reference or "").strip().lower()
    for label, value in values:
        path = str(value or "").strip().replace("\\", "/").lower()
        if not path:
            continue
        parts = [part for part in path.split("/") if part]
        bed_reference = "hg38" if "hg38" in parts else ("hg19" if "hg19" in parts else "")
        if bed_reference and bed_reference != reference:
            raise ValueError(
                f"{label} genome build({bed_reference})가 "
                f"Reference({reference})와 일치하지 않습니다."
            )


def _insert_order(db, data, *, validate_longitudinal=True):
    """Insert an order in the caller's transaction and return its id."""
    data = dict(data or {})
    order_type = str(data.get("order_type") or "baseline").strip().lower()
    if order_type == "longitudinal" and not longitudinal_feature_enabled():
        raise ValueError("Longitudinal analysis is disabled")

    reuse_wid = str(data.get("reuse_work_order_id") or "").strip()
    _assert_orders_visible(db, [
        reuse_wid,
        data.get("baseline_order_id"),
        data.get("germline_order_id"),
        data.get("followup_order_ids"),
    ])
    if reuse_wid:
        if order_type != "longitudinal":
            raise ValueError("reuse_work_order_id is only valid for longitudinal orders")
        src = db.execute("SELECT * FROM orders WHERE id=?", (reuse_wid,)).fetchone()
        if not src:
            raise ValueError("reuse_work_order_id order not found")
        src = dict_from_row(src)
        if src.get("status") != "completed":
            raise ValueError("reuse_work_order_id must be completed")
        sample_name, r1_fastq, r2_fastq = (
            src["sample_name"], src["r1_fastq"], src["r2_fastq"],
        )
    else:
        sample_name = str(data.get("sample_name") or "").strip()
        r1_fastq = str(data.get("r1_fastq") or "").strip()
        r2_fastq = str(data.get("r2_fastq") or "").strip()
        if not sample_name or not r1_fastq or not r2_fastq:
            raise ValueError("sample_name, r1_fastq, r2_fastq are required")

    service_id = str(data.get("service_id") or "lymphoma").strip()
    service = _get_service(db, service_id, active_only=True)
    if not service:
        raise ValueError("invalid service_id")
    if order_type == "longitudinal" and not service["supports_longitudinal"]:
        raise ValueError("service does not support longitudinal analysis")
    preset, preset_config = _resolve_order_preset(db, service_id, data.get("preset_id"))
    preset_snapshot = _snapshot_with_order_overrides(preset_config, data)
    resolved = _order_values_from_snapshot(preset_snapshot)
    _validate_reference_bed_compatibility(
        resolved["reference"],
        (
            ("Capture BED", resolved["bed_file"]),
            ("Primary BED", resolved["bed_primary_file"]),
            ("Bait Interval List", resolved["bed_bait_file"]),
        ),
    )

    if order_type == "longitudinal":
        if not data.get("baseline_order_id") or not data.get("germline_order_id"):
            raise ValueError("Longitudinal requires baseline and germline order selection")
        if validate_longitudinal:
            _validate_longitudinal_peers(db, {
                "baseline_order_id": data.get("baseline_order_id"),
                "germline_order_id": data.get("germline_order_id"),
                "reference": resolved["reference"],
            })

    case_id = str(data.get("case_id") or "").strip()
    specimen_role = str(data.get("specimen_role") or "").strip().lower()
    followup_sequence = data.get("followup_sequence")
    if case_id:
        case = db.execute("SELECT * FROM analysis_cases WHERE id=?", (case_id,)).fetchone()
        if not case:
            raise ValueError("case_id not found")
        if not request_sees_all_orders() and (case["created_by"] or "") != (session.get("user_id") or ""):
            raise ValueError("case_id not found")
        if service_id != case["service_id"]:
            raise ValueError("order service_id must match case service_id")
        supplied_chart = str(data.get("chart_number") or "").strip()
        if supplied_chart and supplied_chart != case["chart_number"]:
            raise ValueError("order chart_number must match case chart_number")
        data["chart_number"] = case["chart_number"]
        for field in ("patient_name", "patient_dob", "diagnosis"):
            if not data.get(field):
                data[field] = case[field]
        allowed = {
            "somatic": {"somatic"},
            "longitudinal": {"baseline", "germline", "followup"},
        }[case["analysis_mode"]]
        if specimen_role not in allowed:
            raise ValueError("specimen_role is not valid for this case")
        if specimen_role in ("somatic", "baseline", "germline"):
            duplicate = db.execute(
                "SELECT 1 FROM orders WHERE case_id=? AND specimen_role=? LIMIT 1",
                (case_id, specimen_role),
            ).fetchone()
            if duplicate:
                raise ValueError(f"case already has a {specimen_role} order")
        if specimen_role == "followup":
            try:
                followup_sequence = int(followup_sequence)
            except (TypeError, ValueError):
                raise ValueError("followup_sequence must be an integer")
            if followup_sequence < 1:
                raise ValueError("followup_sequence must be positive")
            if followup_sequence > MAX_CASE_FOLLOWUPS:
                raise ValueError(
                    f"a longitudinal case supports up to {MAX_CASE_FOLLOWUPS} followups"
                )
            if db.execute(
                "SELECT 1 FROM orders WHERE case_id=? AND followup_sequence=? LIMIT 1",
                (case_id, followup_sequence),
            ).fetchone():
                raise ValueError("followup_sequence already exists")

        peer_refs = {
            row["reference"] for row in db.execute(
                "SELECT reference FROM orders WHERE case_id=? AND reference!=''",
                (case_id,),
            ).fetchall()
        }
        if peer_refs and resolved["reference"] not in peer_refs:
            raise ValueError("all orders in a case must use the same reference")
    elif specimen_role or followup_sequence is not None:
        if specimen_role != "somatic" or followup_sequence is not None:
            raise ValueError("case_id is required for case specimen fields")

    followup_ids = data.get("followup_order_ids", "")
    if isinstance(followup_ids, list):
        followup_ids = ",".join(str(item) for item in followup_ids)
    order_id = datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
    now = datetime.now().isoformat()
    db.execute("""
        INSERT INTO orders (id, order_name, patient_name, patient_dob, chart_number,
            department, doctor_name, diagnosis, doctor_comment,
            sample_name, r1_fastq, r2_fastq, reference, profile,
            af_threshold, bed_file, bed_primary_file, bed_bait_file, delete_intermediate,
            order_type, baseline_order_id, germline_order_id, followup_order_ids,
            reuse_work_order_id, use_umi, panel_type,
            service_id, preset_id, preset_name, preset_snapshot,
            case_id, specimen_role, followup_sequence, collected_at,
            status, created_at, updated_at, created_by_user_id)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        order_id, data.get("order_name") or sample_name,
        data.get("patient_name", ""), data.get("patient_dob", ""),
        data.get("chart_number", ""), data.get("department", ""),
        data.get("doctor_name", ""), data.get("diagnosis", ""),
        data.get("doctor_comment", ""), sample_name, r1_fastq, r2_fastq,
        resolved["reference"], data.get("profile", "docker"),
        resolved["af_threshold"], resolved["bed_file"], resolved["bed_primary_file"],
        resolved["bed_bait_file"], data.get("delete_intermediate", "Y"),
        order_type, data.get("baseline_order_id", ""), data.get("germline_order_id", ""),
        followup_ids, reuse_wid, resolved["use_umi"], service["panel_type"],
        service_id, preset["id"], preset["name"],
        json.dumps(preset_snapshot, ensure_ascii=False, sort_keys=True),
        case_id, specimen_role, followup_sequence, data.get("collected_at", ""),
        "registered", now, now, session.get("user_id") or "",
    ))
    return order_id


def _default_bed_label(reference: str, bed_type: str = "capture") -> str:
    """Return the default BED filename shown when no bed file is specified."""
    defaults = {
        "capture": {
            "hg38": "NHL_bed/KAPA_HyperCap_DS_NHL_Panel_capture_targets.bed (기본값)",
            "hg19": "NHL_bed/NHL_hg19_capture_targets.bed (기본값)",
        },
        "primary": {
            "hg38": "NHL_bed/KAPA_HyperCap_DS_NHL_Panel_primary_targets.bed (기본값)",
            "hg19": "NHL_bed/NHL_hg19_primary_targets.bed (기본값)",
        },
        "bait": {
            "hg38": "NHL_bed/KAPA_HyperCap_DS_NHL_Panel_capture_targets_bait.interval_list (기본값)",
            "hg19": "(기본값 없음 — capture BED 사용)",
        },
    }
    return defaults.get(bed_type, defaults["capture"]).get(
        reference, defaults.get(bed_type, defaults["capture"]).get("hg38", "-")
    )


def format_order_snapshot(order):
    """Human-readable lines (Korean labels) for order registration fields."""
    o = dict_from_row(order) if order is not None and not isinstance(order, dict) else order
    if not o:
        return ""

    def val(k, default="-"):
        v = o.get(k)
        if v is None or v == "":
            return default
        return str(v)

    lines = [
        f"오더명: {val('order_name')}",
        f"서비스: {val('service_id')}",
        f"프리셋: {val('preset_name')}",
        f"환자명: {val('patient_name')}",
        f"생년월일: {val('patient_dob')}",
        f"차트번호: {val('chart_number')}",
        f"진료과: {val('department')}",
        f"담당의: {val('doctor_name')}",
        f"진단: {val('diagnosis')}",
        f"의사 코멘트: {val('doctor_comment')}",
        f"샘플명: {val('sample_name')}",
        f"R1 FASTQ: {val('r1_fastq')}",
        f"R2 FASTQ: {val('r2_fastq')}",
        f"레퍼런스: {val('reference')}",
        f"AF threshold: {val('af_threshold')}",
        f"Capture BED: {val('bed_file') if o.get('bed_file') else _default_bed_label(o.get('reference') or 'hg38', 'capture')}",
        f"Primary BED: {val('bed_primary_file') if o.get('bed_primary_file') else _default_bed_label(o.get('reference') or 'hg38', 'primary')}",
        f"Bait Interval List: {val('bed_bait_file') if o.get('bed_bait_file') else _default_bed_label(o.get('reference') or 'hg38', 'bait')}",
        f"중간파일 삭제(work 정리): {val('delete_intermediate')}",
    ]
    if (o.get("order_type") or "").strip().lower() == "longitudinal":
        lines.extend(
            [
                f"Baseline 오더 ID: {val('baseline_order_id')}",
                f"Germline 오더 ID: {val('germline_order_id')}",
                f"Follow-up 오더 ID: {val('followup_order_ids')}",
            ]
        )
    lines.append(f"오더 생성일시: {val('created_at')}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def get_all_settings():
    db = get_db()
    rows = db.execute("SELECT key, value FROM settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


def get_setting(key, default=""):
    db = get_db()
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def longitudinal_feature_enabled():
    """Longitudinal is a permanent capability of the Lymphoma service."""
    return True


def get_or_create_api_key() -> str:
    """Return the stored API key, creating one if it doesn't exist yet."""
    db = get_db()
    row = db.execute("SELECT value FROM settings WHERE key='api_key'").fetchone()
    if row and row["value"]:
        return row["value"]
    key = "rnxt-" + uuid.uuid4().hex
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('api_key', ?)", (key,))
    db.commit()
    return key


def _api_key_auth() -> bool:
    """Return True if the request carries a valid API key."""
    stored = get_setting("api_key", "")
    if not stored:
        return False
    # Accept X-Api-Key header or Authorization: Bearer <key>
    via_header = request.headers.get("X-Api-Key", "")
    via_bearer = ""
    auth_hdr = request.headers.get("Authorization", "")
    if auth_hdr.lower().startswith("bearer "):
        via_bearer = auth_hdr[7:].strip()
    candidate = via_header or via_bearer
    return bool(candidate) and candidate == stored


def docker_container_status(container_name, retries=3):
    """Check Docker container status. Returns 'running', 'exited', or None."""
    delay = 0.2
    for attempt in range(retries):
        try:
            r = subprocess.run(
                ["docker", "inspect", "-f", "{{.State.Status}}", container_name],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode == 0:
                return r.stdout.strip()
        except Exception:
            pass
        if attempt < retries - 1:
            time.sleep(delay)
    return None


def docker_container_exit_code(container_name):
    """Get container exit code. Returns int or None."""
    try:
        r = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.ExitCode}}", container_name],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode == 0:
            return int(r.stdout.strip())
    except Exception:
        pass
    return None


def _cleanup_nf_lock(order_id):
    """Remove Nextflow session LOCK files left behind by abrupt container termination."""
    nxf_home = os.path.join(BASE_DIR, "work", ".nxf_home", order_id)
    pattern = os.path.join(nxf_home, ".nextflow", "cache", "*", "db", "LOCK")
    for lock_file in glob.glob(pattern):
        try:
            os.remove(lock_file)
        except Exception:
            pass


def _nf_log_succeeded(order_id, sample_name):
    """Check Nextflow log to confirm successful pipeline completion.
    Checks both the actual .nextflow.log (in NXF_HOME) and the Docker-cmd log.
    Returns True only when a success marker is found."""
    success_markers = ["Workflow complete", "Workflow completed", "completed successfully"]
    error_markers   = ["ERROR ~", "Script compilation failed"]

    # Primary: the real .nextflow.log written by Nextflow inside NXF_HOME
    nxf_log = os.path.join(BASE_DIR, "work", ".nxf_home", order_id, ".nextflow.log")
    # Fallback: the docker-cmd log (older format; usually only contains the run command)
    cmd_log = os.path.join(LOG_DIR, f"{sample_name}_{order_id}_nf.log")

    for log_path in [nxf_log, cmd_log]:
        if not os.path.isfile(log_path):
            continue
        try:
            with open(log_path, "r", errors="replace") as f:
                content = f.read()
            if any(m in content for m in success_markers):
                return True
            if any(m in content for m in error_markers):
                return False
        except Exception:
            continue
    return False


def _archive_and_remove_container(order_id, sample_name, container_name):
    """Flush docker logs → log file, then remove the stopped container.

    This keeps the log readable via the file-based fallback while preventing
    exited containers from accumulating indefinitely.
    """
    log_path = os.path.join(LOG_DIR, f"{sample_name}_{order_id}_nf.log")
    try:
        r = subprocess.run(
            ["docker", "logs", container_name],
            capture_output=True, text=True, timeout=30,
        )
        output = (r.stdout or "") + (r.stderr or "")
        if output:
            with open(log_path, "a", errors="replace") as f:
                f.write(output)
    except Exception:
        pass
    try:
        subprocess.run(["docker", "rm", container_name],
                       capture_output=True, timeout=15)
    except Exception:
        pass


def _archive_order_bams(db, order_id, sample_name):
    """Copy BAM artifacts to the configured archive, then replace originals with links."""
    if not BAM_BACKUP_HOST_DIR:
        return
    safe_order = re.sub(r"[^A-Za-z0-9_.-]", "_", order_id)
    safe_sample = re.sub(r"[^A-Za-z0-9_.-]", "_", sample_name or "sample")
    archive_rel = os.path.join(safe_order, safe_sample)
    archive_dir = os.path.join(BAM_ARCHIVE_DIR, archive_rel)
    order = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    order = dict_from_row(order)
    root = _order_results_root(order) if order else None
    try:
        os.makedirs(archive_dir, exist_ok=True)
        source_files = []
        if root and os.path.isdir(root):
            source_files = [
                path for path in glob.glob(os.path.join(root, "**", "*"), recursive=True)
                if os.path.isfile(path) and (
                    path.endswith(".bam") or path.endswith(".bai")
                    or path.endswith(".bam.bai") or path.endswith(".md5")
                )
            ]
        archived = 0
        for source in source_files:
            relative_source = os.path.relpath(source, root)
            destination = os.path.join(archive_dir, relative_source)
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            if os.path.islink(source):
                if os.path.isfile(destination):
                    archived += 1
                continue
            temp_destination = destination + ".tmp-" + uuid.uuid4().hex
            shutil.copy2(source, temp_destination)
            if os.path.getsize(temp_destination) != os.path.getsize(source):
                raise RuntimeError(f"archive size verification failed: {relative_source}")
            os.replace(temp_destination, destination)
            os.unlink(source)
            try:
                os.symlink(destination, source)
            except Exception:
                shutil.copy2(destination, source)
                raise
            archived += 1
        if not archived:
            archived = len([
                path for path in glob.glob(os.path.join(archive_dir, "**", "*"), recursive=True)
                if os.path.isfile(path)
            ])
        status = "archived" if archived else "not_found"
        error = "" if archived else "완료 결과에서 BAM/BAI 파일을 찾지 못했습니다."
        db.execute(
            "UPDATE orders SET bam_archive_path=?, bam_archive_status=?, "
            "bam_archive_error=? WHERE id=?",
            (archive_rel, status, error, order_id),
        )
    except Exception as exc:
        db.execute(
            "UPDATE orders SET bam_archive_status='error', bam_archive_error=? WHERE id=?",
            (str(exc), order_id),
        )


def _resolve_exited_status(db, order_id, sample_name, container_name, now, clear_error=False):
    """Determine completed vs failed for an exited container, then archive and remove it."""
    exit_code = docker_container_exit_code(container_name)
    if exit_code == 0 and _nf_log_succeeded(order_id, sample_name):
        db.execute(
            "UPDATE orders SET status='completed', error_message='', "
            "completed_at=?, updated_at=? WHERE id=?",
            (now, now, order_id),
        )
        _archive_order_bams(db, order_id, sample_name)
    else:
        reason = f"Container exited with code {exit_code}"
        if exit_code == 0:
            reason = "Container exited normally but pipeline incomplete (killed?)"
        db.execute(
            "UPDATE orders SET status='failed', error_message=?, updated_at=? WHERE id=?",
            (reason, now, order_id),
        )
    _archive_and_remove_container(order_id, sample_name, container_name)


def sync_order_statuses(db=None):
    """Reconcile DB order statuses with Docker container states.
    Accepts an optional db connection; if None, uses the request-scoped one.
    """
    own_db = False
    if db is None:
        db = get_db()
    now = datetime.now().isoformat()

    running_orders = db.execute(
        "SELECT id, sample_name, nf_run_name, container_name FROM orders WHERE status='running'"
    ).fetchall()
    for order in running_orders:
        # Use stored container_name if available; fall back to computed name
        container_name = (order["container_name"] or "").strip() \
            or f"nxt_{order['sample_name']}_{order['id'][:14]}"
        status = docker_container_status(container_name)
        if status == "running":
            continue
        elif status == "exited":
            _resolve_exited_status(db, order["id"], order["sample_name"], container_name, now)
        elif status is None:
            try:
                r = subprocess.run(
                    ["docker", "inspect", container_name],
                    capture_output=True, text=True, timeout=10,
                )
                err = (r.stderr or "") + (r.stdout or "")
                if r.returncode != 0 and "No such object" in err:
                    _cleanup_nf_lock(order["id"])
                    db.execute(
                        "UPDATE orders SET status='failed', error_message='Container not found', updated_at=? WHERE id=?",
                        (now, order["id"]),
                    )
            except Exception:
                pass

    # Recover false negatives: container was briefly missing but may have reappeared
    recovered = db.execute(
        """SELECT id, sample_name, container_name FROM orders
           WHERE status='failed' AND error_message='Container not found'"""
    ).fetchall()
    for order in recovered:
        cn = (order["container_name"] or "").strip() \
            or f"nxt_{order['sample_name']}_{order['id'][:14]}"
        st = docker_container_status(cn)
        if st == "running":
            db.execute(
                "UPDATE orders SET status='running', error_message='', updated_at=? WHERE id=?",
                (now, order["id"]),
            )
        elif st == "exited":
            _resolve_exited_status(db, order["id"], order["sample_name"], cn, now, clear_error=True)

    # Recover any 'failed' orders where container exited 0 and NF log shows success
    # (handles the case where status was wrongly set before success detection was fixed)
    possibly_succeeded = db.execute(
        """SELECT id, sample_name, container_name FROM orders
           WHERE status='failed' AND (error_message='' OR error_message IS NULL)"""
    ).fetchall()
    for order in possibly_succeeded:
        cn = (order["container_name"] or "").strip() \
            or f"nxt_{order['sample_name']}_{order['id'][:14]}"
        if docker_container_exit_code(cn) == 0 and _nf_log_succeeded(order["id"], order["sample_name"]):
            db.execute(
                "UPDATE orders SET status='completed', updated_at=? WHERE id=?",
                (now, order["id"]),
            )
            _archive_order_bams(db, order["id"], order["sample_name"])

    db.commit()
    if own_db:
        db.close()


def _background_sync_loop():
    """Reconcile running jobs and fill free analysis slots in the background."""
    while True:
        time.sleep(10)
        try:
            conn = sqlite3.connect(DB_FILE)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            sync_order_statuses(db=conn)
            conn.close()
            with app.app_context():
                dispatch_queued_analyses()
        except Exception:
            pass


# Start background sync thread once (daemon so it exits when the main process does)
_sync_thread = threading.Thread(target=_background_sync_loop, daemon=True, name="order-sync")
_sync_thread.start()


# ---------------------------------------------------------------------------
# Nextflow execution
# ---------------------------------------------------------------------------
def prepare_fastq_symlinks(order):
    """Create order-specific directory with symlinks to source FASTQ files."""
    order_id = order["id"]
    order_fastq_dir = os.path.join(FASTQ_DIR, order_id)
    os.makedirs(order_fastq_dir, exist_ok=True)

    source_base = FASTQ_SOURCE_DIR if os.path.isdir(FASTQ_SOURCE_DIR) else FASTQ_DIR
    r1_source = os.path.join(source_base, order["r1_fastq"])
    r2_source = os.path.join(source_base, order["r2_fastq"])
    r1_link = os.path.join(order_fastq_dir, os.path.basename(order["r1_fastq"]))
    r2_link = os.path.join(order_fastq_dir, os.path.basename(order["r2_fastq"]))

    for src, dst in [(r1_source, r1_link), (r2_source, r2_link)]:
        if os.path.lexists(dst):
            os.remove(dst)
        os.symlink(os.path.abspath(src), dst)

    return r1_link, r2_link


def generate_samplesheet(order, r1_path, r2_path):
    """Create a single-sample CSV samplesheet for Nextflow."""
    ss_dir = os.path.join(LOG_DIR, "samplesheets")
    os.makedirs(ss_dir, exist_ok=True)
    ss_path = os.path.join(ss_dir, f"{order['sample_name']}_{order['id']}.csv")
    with open(ss_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["sample_id", "fastq_1", "fastq_2"])
        writer.writerow([order["sample_name"], r1_path, r2_path])
    return ss_path


def purge_order_disk_assets(order):
    """Remove on-disk artifacts for an order: work, NXF_HOME, results, FASTQ symlink dir, logs, samplesheet."""
    order_id = order["id"]
    sample = order["sample_name"]
    reuse_wid = (order.get("reuse_work_order_id") or "").strip()

    dir_candidates = [
        os.path.join(BASE_DIR, "work", order_id),
        os.path.join(BASE_DIR, "work", ".nxf_home", order_id),
        os.path.join(FASTQ_DIR, order_id),
    ]

    # Order-scoped results: results/<order_id>/ (never wipe another order's tree).
    # Skip when this order reuses another order's work (longitudinal companion).
    if not reuse_wid:
        order_res = _order_results_order_dir(order_id)
        if order_res:
            dir_candidates.append(order_res)
        # Legacy shared layout only if no other order still uses this sample_name
        try:
            db = get_db()
            other = db.execute(
                "SELECT id FROM orders WHERE sample_name=? AND id!=? LIMIT 1",
                (sample, order_id),
            ).fetchone()
            if other is None:
                legacy = _legacy_results_root(sample)
                if legacy:
                    dir_candidates.append(legacy)
        except Exception:
            pass

    nfwd = (order.get("nf_work_dir") or "").strip()
    if nfwd and not reuse_wid:
        dir_candidates.append(nfwd)

    seen_real = set()
    for d in dir_candidates:
        if not d:
            continue
        try:
            if not os.path.isdir(d):
                continue
            real = os.path.realpath(d)
            if real in seen_real:
                continue
            seen_real.add(real)
            shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass

    for fpath in (
        os.path.join(LOG_DIR, "samplesheets", f"{sample}_{order_id}.csv"),
        os.path.join(LOG_DIR, f"{sample}_{order_id}_nf.log"),
    ):
        try:
            if os.path.isfile(fpath):
                os.remove(fpath)
        except OSError:
            pass


def _ensure_offline_nextflow(host_root):
    """Expose the Nextflow jar already baked into the analysis image.

    Each run uses a fresh NXF_HOME, so the launcher would otherwise download
    nextflow-*-one.jar from www.nextflow.io. Hospitals have no outbound network.
    """
    nxf_ver = "26.04.2"
    jar_name = f"nextflow-{nxf_ver}-one.jar"
    rel = f".nextflow-offline/framework/{nxf_ver}/{jar_name}"
    dest = os.path.join(BASE_DIR, rel)
    if os.path.isfile(dest) and os.path.getsize(dest) > 1_000_000:
        return f"/work_nxt/{rel}"

    os.makedirs(os.path.dirname(dest), exist_ok=True)
    script = (
        "set -euo pipefail; "
        f"src=$(find /root/.nextflow /opt/nextflow -name '{jar_name}' 2>/dev/null | head -1 || true); "
        'test -n "$src"; '
        f"mkdir -p /work_nxt/.nextflow-offline/framework/{nxf_ver}; "
        'cp -a "$src" /work_nxt/.nextflow-offline/framework/' + nxf_ver + '/; '
        "chmod -R a+rX /work_nxt/.nextflow-offline"
    )
    result = subprocess.run(
        ["docker", "run", "--rm", "--user", "0:0",
         "-v", f"{host_root}:/work_nxt",
         ANALYSIS_IMAGE, "bash", "-lc", script],
        capture_output=True, text=True, timeout=120,
    )
    if result.returncode != 0 or not os.path.isfile(dest):
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(
            "오프라인 Nextflow jar를 분석 이미지에서 꺼내지 못했습니다. "
            f"{detail}"
        )
    return f"/work_nxt/{rel}"


_analysis_slot_lock = threading.Lock()


def _bait_interval_container_path(order, data_host_dir):
    """Keep legacy NHL selections compatible with the primary-only reference."""
    relative_path = str(order.get("bed_bait_file") or "").strip()
    if not relative_path:
        return ""
    filename = os.path.basename(relative_path)
    if (
        str(order.get("reference") or "").strip().lower() == "hg38"
        and relative_path == f"hg38/NHL_bed/{filename}"
        and filename == "KAPA_HyperCap_DS_NHL_Panel_capture_targets_bait.interval_list"
    ):
        compatible = os.path.join(
            data_host_dir, "refs", "hg38_primary", filename,
        )
        if os.path.isfile(compatible):
            return f"/work_nxt_data/refs/hg38_primary/{filename}"
    return f"/work_nxt_bed/{relative_path}"


def _original_fastq_size_info(order):
    """Return current original R1/R2 sizes for QC provenance display."""
    fastq_base = FASTQ_SOURCE_DIR if os.path.isdir(FASTQ_SOURCE_DIR) else (
        FASTQ_HOST_DIR if os.path.isdir(FASTQ_HOST_DIR) else FASTQ_DIR
    )
    sizes = []
    for key in ("r1_fastq", "r2_fastq"):
        value = str(order.get(key) or "").strip()
        path = value if os.path.isabs(value) else os.path.join(fastq_base, value)
        try:
            sizes.append(os.path.getsize(path) if os.path.isfile(path) else 0)
        except OSError:
            sizes.append(0)
    if not any(sizes):
        return {}
    total = sum(sizes)
    return {
        "r1_bytes": sizes[0],
        "r2_bytes": sizes[1],
        "total_bytes": total,
        "r1_gb": round(sizes[0] / 1e9, 2),
        "r2_gb": round(sizes[1] / 1e9, 2),
        "total_gb": round(total / 1e9, 2),
    }


def _subsample_info_from_nf_log(order):
    """Recover the launch decision for runs that stored no subsample_info.

    Those runs passed --subsample true/false, but only an applied subsample
    was written to the order. The QC screen then showed the decision as unknown.
    """
    sample = str(order.get("sample_name") or "").strip()
    order_id = str(order.get("id") or "").strip()
    if not sample or not order_id:
        return {}
    path = os.path.join(LOG_DIR, f"{sample}_{order_id}_nf.log")
    try:
        with open(path, errors="replace") as handle:
            head = handle.read(65536)
    except OSError:
        return {}
    flag = re.search(r"--subsample\s+(true|false)\b", head, re.IGNORECASE)
    if not flag:
        flag = re.search(r"Subsample\s*:\s*(true|false)\b", head, re.IGNORECASE)
    if not flag:
        return {}
    info = {"enabled": flag.group(1).lower() == "true"}
    threshold = re.search(r"--subsample_threshold_gb\s+([0-9]+(?:\.[0-9]+)?)", head)
    if threshold:
        info["threshold_gb"] = float(threshold.group(1))
    target = re.search(r"--seqtk_sample_size\s+(\d+)", head)
    if target:
        info["target_reads"] = int(target.group(1))
    seed = re.search(r"--seqtk_seed\s+(\d+)", head)
    if seed:
        info["seed"] = int(seed.group(1))
    return info


def _order_subsample_info(order):
    """Return stored Downsample provenance enriched with original FASTQ sizes."""
    raw = str(order.get("subsample_info") or "").strip()
    info = {}
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                info = parsed
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    if info.get("enabled") is None:
        for key, value in _subsample_info_from_nf_log(order).items():
            info.setdefault(key, value)
    if "enabled" not in info:
        info["enabled"] = None
    sizes = _original_fastq_size_info(order)
    for key, value in sizes.items():
        info.setdefault(key, value)
    if info.get("enabled") is False and not info.get("reason"):
        total = info.get("total_gb")
        threshold = info.get("threshold_gb")
        try:
            below = total is not None and threshold is not None and float(total) < float(threshold)
        except (TypeError, ValueError):
            below = False
        info["reason"] = "below_threshold" if below else "not_applied"
    return info


def _original_fastqc_stats(results_root):
    """Read exact original input read/base counts from published FastQC ZIPs."""
    if not results_root:
        return {}
    fastqc_dir = os.path.join(results_root, "fastqc")
    zip_paths = sorted(glob.glob(os.path.join(fastqc_dir, "*_fastqc.zip")))
    if not zip_paths:
        return {}

    mates = {}
    total_reads = 0
    total_bases = 0
    bases_estimated = False

    for zip_path in zip_paths:
        try:
            with zipfile.ZipFile(zip_path) as archive:
                data_name = next(
                    (name for name in archive.namelist() if name.endswith("/fastqc_data.txt")),
                    None,
                )
                if not data_name:
                    continue
                text = archive.read(data_name).decode("utf-8", errors="replace")
        except (OSError, zipfile.BadZipFile, KeyError):
            continue

        basic = {}
        length_counts = []
        section = ""
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if line.startswith(">>Basic Statistics"):
                section = "basic"
                continue
            if line.startswith(">>Sequence Length Distribution"):
                section = "lengths"
                continue
            if line.startswith(">>END_MODULE"):
                section = ""
                continue
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if section == "basic" and len(parts) >= 2:
                basic[parts[0]] = parts[1]
            elif section == "lengths" and len(parts) >= 2:
                try:
                    count = float(parts[1])
                    if "-" in parts[0]:
                        low, high = parts[0].split("-", 1)
                        length = (float(low) + float(high)) / 2.0
                        bases_estimated = True
                    else:
                        length = float(parts[0])
                    length_counts.append((length, count))
                except (TypeError, ValueError):
                    continue

        try:
            reads = int(float(basic.get("Total Sequences", 0) or 0))
        except (TypeError, ValueError):
            reads = 0
        bases = int(round(sum(length * count for length, count in length_counts)))
        if bases <= 0 and reads > 0:
            sequence_length = str(basic.get("Sequence length", "") or "")
            try:
                if "-" in sequence_length:
                    low, high = sequence_length.split("-", 1)
                    length = (float(low) + float(high)) / 2.0
                    bases_estimated = True
                else:
                    length = float(sequence_length)
                bases = int(round(reads * length))
            except (TypeError, ValueError):
                bases = 0

        filename = os.path.basename(zip_path)
        mate = "r1" if re.search(r"(?:^|_)R1(?:_|$)", filename, re.IGNORECASE) else (
            "r2" if re.search(r"(?:^|_)R2(?:_|$)", filename, re.IGNORECASE) else filename
        )
        mates[mate] = {
            "reads": reads,
            "bases": bases,
            "throughput_mb": round(bases / 1e6, 1) if bases else None,
        }
        total_reads += reads
        total_bases += bases

    if total_reads <= 0:
        return {}
    return {
        "total_reads": total_reads,
        "total_bases": total_bases,
        "throughput_mb": round(total_bases / 1e6, 1) if total_bases else None,
        "bases_estimated": bases_estimated,
        "mates": mates,
    }


def _wipe_force_outputs(db, order):
    """Remove the previous container, work directory, and results for a from-scratch run."""
    order_id = order["id"]
    sample = order["sample_name"]
    container_name = (order.get("container_name") or "").strip() or f"nxt_{sample}_{order_id[:14]}"
    subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, timeout=10)
    _cleanup_nf_lock(order_id)
    if order.get("nf_work_dir") and os.path.isdir(order["nf_work_dir"]):
        shutil.rmtree(order["nf_work_dir"], ignore_errors=True)
    order_res = _order_results_order_dir(order_id)
    if order_res and os.path.isdir(order_res):
        shutil.rmtree(order_res, ignore_errors=True)
    legacy = _legacy_results_root(sample)
    if legacy and os.path.isdir(legacy):
        other = db.execute(
            "SELECT id FROM orders WHERE sample_name=? AND id!=? LIMIT 1",
            (sample, order_id),
        ).fetchone()
        if other is None:
            shutil.rmtree(legacy, ignore_errors=True)


def start_analysis(
    order, force=False, resume=True, started_by_user_id=None,
    extra_nf_params=None, queue_if_busy=False, launch_mode=None,
):
    """Start a Nextflow analysis via docker run roche_nxt_analysis."""
    db = get_db()
    now = datetime.now().isoformat()
    sample = order["sample_name"]
    order_id = order["id"]
    panel_type = (order.get("panel_type") or "exome").strip().lower()

    max_cpus, max_mem, max_conc = get_resource_limits()

    def _abort_claimed(message):
        db.execute(
            """UPDATE orders
               SET status='failed', error_message=?, updated_at=?
               WHERE id=? AND status='starting'""",
            (str(message)[:800], datetime.now().isoformat(), order_id),
        )
        db.commit()
        raise RuntimeError(message)

    # Force reruns occupy a slot too. The order being replaced is not counted,
    # so restarting a running order does not queue behind itself.
    with _analysis_slot_lock:
        active_count = db.execute(
            """SELECT COUNT(*) c FROM orders
               WHERE status IN ('starting', 'running') AND id!=?""",
            (order_id,),
        ).fetchone()["c"]
        if active_count >= max_conc:
            if queue_if_busy:
                mode = launch_mode or (order.get("pending_launch") or "start")
                db.execute(
                    """UPDATE orders
                       SET status='queued', error_message='', pending_launch=?,
                           updated_at=?, analysis_by_user_id=?
                       WHERE id=?""",
                    (mode, now, started_by_user_id or "", order_id),
                )
                db.commit()
                return None
            raise RuntimeError(
                f"동시 실행 제한 초과: 현재 {active_count}개 실행 중 (최대 {max_conc}개). "
                f"서버 리소스: {max_cpus} CPU, {max_mem} GB 메모리"
            )
        db.execute(
            """UPDATE orders
               SET status='starting', error_message='', pending_launch='', updated_at=?
               WHERE id=?""",
            (now, order_id),
        )
        db.commit()

    if force:
        _wipe_force_outputs(db, order)

    cpus_per_sample = max_cpus // max(1, max_conc)
    mem_per_sample = max_mem // max(1, max_conc)

    container_name = f"nxt_{sample}_{order_id[:14]}"

    if force:
        subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, timeout=10)
    else:
        existing = subprocess.run(
            ["docker", "ps", "-a", "-q", "-f", f"name=^{container_name}$"],
            capture_output=True, text=True, timeout=10,
        )
        if existing.stdout.strip():
            subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, timeout=10)

    host_root = HOST_DIR
    fastq_host_dir = FASTQ_HOST_DIR or os.path.join(host_root, "fastq")
    # DATA_HOST_DIR can point to a separate disk / NAS for reference data.
    # Defaults to HOST_DIR/data so existing single-server setups work unchanged.
    data_host_dir = os.environ.get("DATA_HOST_DIR", "") or os.path.join(host_root, "data")
    bed_host_dir = BED_HOST_DIR or os.path.join(data_host_dir, "bed")

    extra_joined = " ".join(extra_nf_params or [])
    skip_fastq_check = "--precomputed_bam" in extra_joined or "--qc_only" in extra_joined
    # start_analysis runs inside the web container. Host paths (FASTQ_HOST_DIR,
    # BED_HOST_DIR) are only for sibling `docker run -v`. Existence checks must
    # use the container mounts (/fastq_source, /bed_source).
    fastq_check_root = FASTQ_SOURCE_DIR if os.path.isdir(FASTQ_SOURCE_DIR) else fastq_host_dir
    bed_check_root = BED_SOURCE_DIR if os.path.isdir(BED_SOURCE_DIR) else bed_host_dir
    if not skip_fastq_check:
        for fq_name, label in ((order.get("r1_fastq"), "R1 FASTQ"), (order.get("r2_fastq"), "R2 FASTQ")):
            if not fq_name:
                continue
            fq_path = os.path.join(fastq_check_root, fq_name)
            if not os.path.isfile(fq_path):
                _abort_claimed(f"{label}를 찾을 수 없습니다: {fq_name}")

    if panel_type != "rna":
        for key, label in (
            ("bed_file", "Capture BED"),
            ("bed_primary_file", "Primary BED"),
            ("bed_bait_file", "Bait interval list"),
        ):
            rel = (order.get(key) or "").strip()
            if not rel:
                continue
            bed_path = os.path.join(bed_check_root, rel)
            if not os.path.isfile(bed_path):
                _abort_claimed(
                    f"{label}를 찾을 수 없습니다: {rel} "
                    f"(BED mount={bed_check_root})"
                )

    host_samplesheet_dir = os.path.join(host_root, "log", "samplesheets")
    os.makedirs(os.path.join(LOG_DIR, "samplesheets"), exist_ok=True)

    reuse_wid = (order.get("reuse_work_order_id") or "").strip()
    longitudinal_reuse = bool(
        reuse_wid and order.get("order_type") == "longitudinal"
    )

    # Longitudinal + reuse: must use the *same* --input path and NXF_HOME as the completed
    # run. A copy named S5_<new_order>.csv breaks Nextflow cache keys; a fresh NXF_HOME has
    # no session history. Share work/{reuse_id} and work/.nxf_home/{reuse_id} with S5.
    if longitudinal_reuse:
        ss_name = f"{sample}_{reuse_wid}.csv"
        ss_host_path = os.path.join(LOG_DIR, "samplesheets", ss_name)
        ss_container_path = f"/work_nxt/log/samplesheets/{ss_name}"
        if not os.path.isfile(ss_host_path):
            r1_container = f"/work_nxt_fastq_source/{order['r1_fastq']}"
            r2_container = f"/work_nxt_fastq_source/{order['r2_fastq']}"
            with open(ss_host_path, "w", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["sample_id", "fastq_1", "fastq_2"])
                writer.writerow([sample, r1_container, r2_container])
        work_dir_rel = f"work/{reuse_wid}"
        nxf_home_rel = f"work/.nxf_home/{reuse_wid}"
    else:
        ss_name = f"{sample}_{order_id}.csv"
        ss_host_path = os.path.join(LOG_DIR, "samplesheets", ss_name)
        ss_container_path = f"/work_nxt/log/samplesheets/{ss_name}"
        r1_container = f"/work_nxt_fastq_source/{order['r1_fastq']}"
        r2_container = f"/work_nxt_fastq_source/{order['r2_fastq']}"
        with open(ss_host_path, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["sample_id", "fastq_1", "fastq_2"])
            writer.writerow([sample, r1_container, r2_container])
        work_dir_rel = f"work/{order_id}"
        nxf_home_rel = f"work/.nxf_home/{order_id}"

    # Always generate a fresh timestamped run name to avoid "already used" collisions.
    # Nextflow -resume finds the cache from the work-dir, not from the run name.
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    run_name = f"run_{sample}_{order_id[:14]}_{ts}"

    os.makedirs(os.path.join(BASE_DIR, work_dir_rel), exist_ok=True)
    os.makedirs(os.path.join(BASE_DIR, nxf_home_rel), exist_ok=True)
    nxf_bin = _ensure_offline_nextflow(host_root)
    order_outdir_host = _order_scoped_results_root(order_id, sample)
    if order_outdir_host:
        os.makedirs(order_outdir_host, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    outdir_container = f"/work_nxt/results/{order_id}"

    settings = get_all_settings()
    try:
        preset_snapshot = json.loads(order.get("preset_snapshot") or "{}")
        if not isinstance(preset_snapshot, dict):
            preset_snapshot = {}
    except (TypeError, ValueError):
        preset_snapshot = {}
    effective_settings = dict(settings)
    effective_settings.update({
        key: value for key, value in preset_snapshot.items()
        if key in PRESET_CONFIG_KEYS
    })

    af = order.get("af_threshold")
    if af is None:
        af = preset_snapshot.get("af_threshold", 0.005)
    ref = order.get("reference") or preset_snapshot.get("reference") or "hg38"
    if ref not in ("hg38", "hg19"):
        ref = "hg38"

    # Immutable order snapshot takes precedence over mutable global settings.
    bl_seqtk_size    = effective_settings.get("seqtk_sample_size",    "40000000")
    bl_seqtk_seed    = effective_settings.get("seqtk_seed",           "12345")
    bl_fastp_options = effective_settings.get("fastp_options",         "-g -W 5 -q 20 -u 40 -x -3 -l 75 -c")
    bl_min_reads     = effective_settings.get("min_reads",             "1")
    bl_min_bq        = effective_settings.get("min_base_quality",      "20")
    bl_max_rer       = effective_settings.get("max_read_error_rate",   "0.025")
    bl_max_ber       = effective_settings.get("max_base_error_rate",   "0.1")
    bl_max_ncf       = effective_settings.get("max_no_call_fraction",  "0.1")

    # ── Subsampling: check FASTQ file sizes ──────────────────────────────────
    enable_sub = str(effective_settings.get("enable_subsampling", "false")).lower() in ("true", "1", "yes")
    sub_threshold_gb = float(effective_settings.get("subsample_threshold_gb", "20") or "20")
    do_subsample = False
    subsample_info_dict = _original_fastq_size_info(order)
    if subsample_info_dict:
        do_subsample = bool(
            enable_sub
            and subsample_info_dict["total_gb"] >= sub_threshold_gb
        )
        subsample_info_dict.update({
            "enabled": do_subsample,
            "configured": enable_sub,
            "reason": "applied" if do_subsample else (
                "below_threshold" if enable_sub else "disabled"
            ),
            "threshold_gb": sub_threshold_gb,
            "target_reads": int(bl_seqtk_size),
            "seed": int(bl_seqtk_seed),
        })
    # QC-only/precomputed reruns must preserve the provenance of the original
    # FASTQ analysis instead of replacing it with the rerun's --subsample flag.
    if not skip_fastq_check:
        sub_info_json = (
            json.dumps(subsample_info_dict) if subsample_info_dict else ""
        )
        db.execute(
            "UPDATE orders SET subsample_info=? WHERE id=?",
            (sub_info_json, order_id),
        )
        db.commit()
    else:
        do_subsample = False

    uid_gid = subprocess.run(["id", "-u"], capture_output=True, text=True).stdout.strip()
    gid = subprocess.run(["id", "-g"], capture_output=True, text=True).stdout.strip()

    # UMI mode resolution: per-order override > global setting (default true)
    snapshot_umi = preset_snapshot.get("use_umi")
    enable_umi_global = (
        bool(snapshot_umi) if isinstance(snapshot_umi, bool)
        else str(settings.get("enable_umi", "true")).lower() in ("true", "1", "yes")
    )
    order_use_umi = (order.get("use_umi") or "").strip().upper()
    if order_use_umi == "Y":
        use_umi_flag = True
    elif order_use_umi == "N":
        use_umi_flag = False
    else:
        use_umi_flag = enable_umi_global
    umi_structure = effective_settings.get("umi_read_structure", "3M3S+T 3M3S+T")

    if panel_type == "rna":
        # ── RNAseq pipeline ────────────────────────────────────────────────
        # RNA-specific reference paths: use settings value if explicitly set,
        # otherwise fall back to the default container-side paths under /work_nxt_data
        _rna_data = "/work_nxt_data"
        _rna_defaults = {
            "star_index": f"{_rna_data}/refs/{ref}/star_index",
            "gtf":        f"{_rna_data}/refs/{ref}/gencode.v44.annotation.gtf",
            "bed12":      f"{_rna_data}/refs/{ref}/genes.bed12",
            "ctat_lib":   f"{_rna_data}/refs/{ref}/ctat_lib/ctat_genome_lib_build_dir",
        }
        rna_star_index = str(effective_settings.get("rna_star_index", "")).strip() or _rna_defaults["star_index"]
        rna_gtf        = str(effective_settings.get("rna_gtf",        "")).strip() or _rna_defaults["gtf"]
        rna_bed12      = str(effective_settings.get("rna_bed12",      "")).strip() or _rna_defaults["bed12"]
        rna_ctat_lib   = str(effective_settings.get("rna_ctat_lib",   "")).strip() or _rna_defaults["ctat_lib"]
        rna_fastp_opts = str(effective_settings.get("rna_fastp_options", "-g -W 5 -q 20 -u 40 -x -3 -l 50 -c")).strip()
        nf_cmd = [
            "nextflow", "run", "/work_nxt/workflows/rnaseq.nf",
            "-c", "/work_nxt/conf/rnaseq.config",
            "-profile", "local",
            "-name", run_name,
            "-work-dir", f"/work_nxt/{work_dir_rel}",
            "--input", ss_container_path,
            "--outdir", outdir_container,
            "--reference", ref,
            "--data_dir", "/work_nxt_data",
            "--max_cpus",   str(cpus_per_sample),
            "--max_memory", str(mem_per_sample),
            "--fastp_options", rna_fastp_opts,
            "--star_index", rna_star_index,
            "--gtf",        rna_gtf,
            "--bed12",      rna_bed12,
            "--ctat_lib",   rna_ctat_lib,
        ]
    else:
        # ── Exome (ctDNA) pipeline — existing logic ────────────────────────
        nf_cmd = [
            "nextflow", "run", "/work_nxt/main.nf",
            "-profile", "local",
            "-name", run_name,
            "-work-dir", f"/work_nxt/{work_dir_rel}",
            "--input", ss_container_path,
            "--outdir", outdir_container,
            "--reference", ref,
            "--af_threshold", str(af),
            "--data_dir", "/work_nxt_data",
            # UMI mode
            "--use_umi",            "true" if use_umi_flag else "false",
            "--umi_read_structure", umi_structure,
            # Subsampling flag (determined by file-size check above)
            "--subsample", "true" if do_subsample else "false",
            "--subsample_threshold_gb", str(sub_threshold_gb),
            # Baseline params from settings DB
            "--seqtk_sample_size",    bl_seqtk_size,
            "--seqtk_seed",           bl_seqtk_seed,
            "--fastp_options",        bl_fastp_options,
            "--min_reads",            bl_min_reads,
            "--min_base_quality",     bl_min_bq,
            "--max_read_error_rate",  bl_max_rer,
            "--max_base_error_rate",  bl_max_ber,
            "--max_no_call_fraction", bl_max_ncf,
        ]

    if resume and not force:
        nf_cmd.append("-resume")

    if panel_type == "rna":
        # RNAseq pipeline: skip exome-specific flags
        if extra_nf_params:
            nf_cmd.extend(extra_nf_params)
    else:
        # Exome-specific options — BED files
        # Capture BED (VarDict variant calling)
        if order.get("bed_file"):
            nf_cmd.extend(["--target_bed", f"/work_nxt_bed/{order['bed_file']}"])
        # Primary BED (on-target reads)
        if order.get("bed_primary_file"):
            nf_cmd.extend(["--primary_bed", f"/work_nxt_bed/{order['bed_primary_file']}"])
        # Bait interval list (HsMetrics BAIT and TARGET)
        if order.get("bed_bait_file"):
            nf_cmd.extend([
                "--bait_intervals",
                _bait_interval_container_path(order, data_host_dir),
            ])

        if order.get("delete_intermediate") == "Y":
            nf_cmd.append("--delete_intermediate")

        nf_cmd.extend(["--max_cpus", str(cpus_per_sample), "--max_memory", str(mem_per_sample)])

    if panel_type != "rna" and order.get("order_type") == "longitudinal":
        nf_cmd.extend(["--run_select_reporter", "true", "--run_longitudinal", "true"])

        # Select Reporter parameters from immutable preset snapshot, then settings.
        nf_cmd.extend([
            "--sr_germline_cutoff", str(effective_settings.get("sr_germline_cutoff", "0.005")),
            "--sr_min_af",          str(effective_settings.get("sr_min_af",          "0.005")),
            "--sr_max_af",          str(effective_settings.get("sr_max_af",          "0.35")),
            "--sr_min_dp",          str(effective_settings.get("sr_min_dp",          "1000")),
            "--sr_min_vd",          str(effective_settings.get("sr_min_vd",          "15")),
            "--sr_min_mq",          str(effective_settings.get("sr_min_mq",          "55")),
            "--sr_min_qual",        str(effective_settings.get("sr_min_qual",        "45")),
            "--sr_min_sbf",         str(effective_settings.get("sr_min_sbf",         "1e-05")),
            "--sr_max_nm",          str(effective_settings.get("sr_max_nm",          "4")),
            "--la_reads_threshold", str(effective_settings.get("la_reads_threshold", "1000")),
            "--la_pvalue_threshold",str(effective_settings.get("la_pvalue_threshold","0.001")),
            "--la_vaf_threshold",   str(effective_settings.get("la_vaf_threshold",   "0.1")),
            "--la_n_sim",           str(effective_settings.get("la_n_sim",           "10000")),
            "--la_blist_type",      str(effective_settings.get("la_blist_type",      "variant")),
        ])

        # Fail fast if Baseline/Germline artifacts are missing or mixed-assembly.
        # Nextflow used to fall back to the Followup's own VCF/BAM in that case.
        db_conn = get_db()
        bl_order, gm_order = _validate_longitudinal_peers(db_conn, order)
        bl_ann_host, gm_bam_host, gm_bai_host = _resolve_longitudinal_input_files(bl_order, gm_order)
        nf_cmd.extend([
            "--longitudinal_baseline_ann_txt", _host_to_work_nxt(bl_ann_host),
            "--longitudinal_germline_bam", _host_to_work_nxt(gm_bam_host),
            "--longitudinal_germline_bai", _host_to_work_nxt(gm_bai_host),
        ])

    if panel_type != "rna" and extra_nf_params:
        nf_cmd.extend(extra_nf_params)

    docker_cmd = [
        "docker", "run", "-d",
        "--user", f"{uid_gid}:{gid}",
        "-e", f"HOME=/work_nxt/{nxf_home_rel}",
        "-e", f"NXF_HOME=/work_nxt/{nxf_home_rel}",
        "-e", "NXF_ANSI_LOG=false",
        "-e", "NXF_OFFLINE=true",
        "-e", "NXF_DISABLE_CHECK_LATEST=true",
        "-e", f"NXF_BIN={nxf_bin}",
        "-w", f"/work_nxt/{nxf_home_rel}",
        "-v", f"{host_root}:/work_nxt",
        "-v", f"{fastq_host_dir}:/work_nxt_fastq_source:ro",
        "-v", f"{data_host_dir}:/work_nxt_data:ro",
        "-v", f"{bed_host_dir}:/work_nxt_bed:ro",
    ]
    if BAM_BACKUP_HOST_DIR:
        docker_cmd.extend(["-v", f"{BAM_BACKUP_HOST_DIR}:{BAM_ARCHIVE_DIR}"])
    docker_cmd.extend(["--name", container_name, ANALYSIS_IMAGE])
    docker_cmd += nf_cmd

    log_path = os.path.join(LOG_DIR, f"{sample}_{order_id}_nf.log")
    with open(log_path, "w") as lf:
        lf.write(f"# Docker command:\n# {' '.join(docker_cmd)}\n\n")

    result = subprocess.run(docker_cmd, capture_output=True, text=True, timeout=30)
    if result.returncode != 0:
        _abort_claimed(result.stderr.strip() or "Docker run failed")

    container_id = result.stdout.strip()[:12]

    analyst = started_by_user_id if started_by_user_id else ""
    db.execute(
        "UPDATE orders SET status='running', nf_run_name=?, nf_work_dir=?, container_name=?, pid=0, started_at=?, updated_at=?, analysis_by_user_id=? WHERE id=?",
        (run_name, os.path.join(BASE_DIR, work_dir_rel), container_name, now, now, analyst, order_id),
    )
    db.commit()
    return container_id


def dispatch_queued_analyses():
    """Start queued orders FIFO until all configured analysis slots are occupied."""
    db = get_db()
    _, _, max_conc = get_resource_limits()
    started = []
    while True:
        active_count = db.execute(
            "SELECT COUNT(*) c FROM orders WHERE status IN ('starting', 'running')"
        ).fetchone()["c"]
        if active_count >= max_conc:
            break
        row = db.execute(
            """SELECT * FROM orders
               WHERE status='queued'
               ORDER BY updated_at ASC, created_at ASC, id ASC
               LIMIT 1"""
        ).fetchone()
        if not row:
            break
        order = dict_from_row(row)
        mode = (order.get("pending_launch") or "start")
        try:
            container_id = start_analysis(
                order,
                force=(mode == "force"),
                resume=(mode != "force"),
                started_by_user_id=order.get("analysis_by_user_id") or "",
                queue_if_busy=True,
                launch_mode=mode,
            )
            if container_id is None:
                break
            started.append(order["id"])
        except Exception as exc:
            db.execute(
                """UPDATE orders
                   SET status='failed', error_message=?, updated_at=?
                   WHERE id=?""",
                (str(exc), datetime.now().isoformat(), order["id"]),
            )
            db.commit()
    return started


# ---------------------------------------------------------------------------
# FASTQ / BED file browsing
# ---------------------------------------------------------------------------
def browse_fastq(subdir=""):
    base = FASTQ_SOURCE_DIR if os.path.isdir(FASTQ_SOURCE_DIR) else FASTQ_DIR
    target = os.path.join(base, subdir) if subdir else base
    target = os.path.abspath(target)
    if not target.startswith(os.path.abspath(base)):
        target, subdir = base, ""

    dirs, samples = [], {}
    if not os.path.exists(target):
        return {"directories": dirs, "samples": [], "current_path": subdir, "parent_path": None}

    for item in sorted(os.listdir(target)):
        full = os.path.join(target, item)
        if item.startswith("."):
            continue
        if os.path.isdir(full):
            dirs.append({"name": item, "path": os.path.join(subdir, item) if subdir else item})

    patterns = [
        r"(.+)_R([12])_\d+\.fastq[-\d]*\.gz$",
        r"(.+)_R([12])_\d+\.(fastq|fq)\.gz$",
        r"(.+)_R([12])_\d+\.(fastq|fq)$",
        r"(.+)_R([12])\.(fastq|fq)\.gz$",
        r"(.+)_R([12])\.(fastq|fq)$",
        r"(.+)_([12])\.(fastq|fq)\.gz$",
        r"(.+)_([12])\.(fastq|fq)$",
    ]

    fq_files = []
    for ext in ("*.fastq*.gz", "*.fq*.gz", "*.fastq", "*.fq"):
        fq_files.extend(glob.glob(os.path.join(target, ext)))

    for f in fq_files:
        bn = os.path.basename(f)
        for pat in patterns:
            m = re.match(pat, bn)
            if m:
                sname, rnum = m.group(1), m.group(2)
                samples.setdefault(sname, {})
                key = "r1" if rnum == "1" else "r2"
                samples[sname][key] = bn
                break

    pairs = []
    for sname, files in samples.items():
        if "r1" in files and "r2" in files:
            r1p = os.path.join(subdir, files["r1"]) if subdir else files["r1"]
            r2p = os.path.join(subdir, files["r2"]) if subdir else files["r2"]
            try:
                sz1 = os.path.getsize(os.path.join(target, files["r1"]))
                sz2 = os.path.getsize(os.path.join(target, files["r2"]))
            except OSError:
                sz1 = sz2 = 0
            pairs.append({"name": sname, "r1": r1p, "r2": r2p, "size_r1": sz1, "size_r2": sz2})

    return {
        "directories": dirs,
        "samples": sorted(pairs, key=lambda x: x["name"]),
        "current_path": subdir,
        "parent_path": os.path.dirname(subdir) if subdir else None,
    }


def browse_bed(subdir="", all_files=False):
    base = BED_SOURCE_DIR if os.path.isdir(BED_SOURCE_DIR) else os.path.join(DATA_DIR, "bed")
    target = os.path.join(base, subdir) if subdir else base
    target = os.path.abspath(target)
    if not target.startswith(os.path.abspath(base)):
        target, subdir = base, ""

    dirs, files = [], []
    if os.path.exists(target):
        for item in sorted(os.listdir(target)):
            if item.startswith("."):
                continue
            full = os.path.join(target, item)
            rel = os.path.join(subdir, item) if subdir else item
            if os.path.isdir(full):
                dirs.append({"name": item, "path": rel})
            elif all_files or item.endswith(".bed"):
                files.append({"name": item, "path": rel, "size": os.path.getsize(full)})

    return {
        "directories": dirs,
        "files": files,
        "current_path": subdir,
        "parent_path": os.path.dirname(subdir) if subdir else None,
    }


def browse_host_directory(container_root, host_root, subdir=""):
    """List directories below one configured bind mount without allowing escape."""
    base = os.path.realpath(container_root)
    relative = os.path.normpath(str(subdir or "").strip()).lstrip(os.sep)
    if relative == ".":
        relative = ""
    target = os.path.realpath(os.path.join(base, relative))
    try:
        inside_root = os.path.commonpath((base, target)) == base
    except ValueError:
        inside_root = False
    if not inside_root:
        raise ValueError("허용된 디렉토리 범위를 벗어날 수 없습니다.")

    directories = []
    if os.path.isdir(target):
        for name in sorted(os.listdir(target)):
            if name.startswith("."):
                continue
            full = os.path.join(target, name)
            if not os.path.isdir(full):
                continue
            resolved = os.path.realpath(full)
            try:
                if os.path.commonpath((base, resolved)) != base:
                    continue
            except ValueError:
                continue
            child = os.path.join(relative, name) if relative else name
            directories.append({"name": name, "path": child})

    return {
        "directories": directories,
        "current_path": relative,
        "current_host_path": (
            os.path.join(host_root, relative) if relative else host_root
        ),
        "parent_path": os.path.dirname(relative) if relative else None,
    }


# ---------------------------------------------------------------------------
# Routes — Auth & admin users
# ---------------------------------------------------------------------------
@app.route("/api/auth/me")
def auth_me():
    uid = session.get("user_id")
    if not uid:
        return jsonify({"authenticated": False})
    row = get_user_by_id(uid)
    if not row:
        session.clear()
        return jsonify({"authenticated": False})
    return jsonify({
        "authenticated": True,
        "user_id": row["id"],
        "name": row.get("name") or "",
        "affiliation": row.get("affiliation") or "",
        "phone": row.get("phone") or "",
        "email": row.get("email") or "",
        "role": row.get("role") or "user",
        "must_change_password": bool(row.get("must_change_password")),
    })


@app.route("/api/auth/login", methods=["POST"])
def auth_login():
    data = request.json or {}
    user_id = (data.get("user_id") or data.get("username") or "").strip()
    password = data.get("password") or ""
    if not user_id or not password:
        return jsonify({"success": False, "error": "ID와 비밀번호를 입력하세요."}), 400
    row = find_user_for_login(user_id)
    if not row or not check_password_hash(row["password_hash"], password):
        return jsonify({"success": False, "error": "로그인 정보가 올바르지 않습니다."}), 401
    session["user_id"] = row["id"]
    session.permanent = True
    return jsonify({
        "success": True,
        "user_id": row["id"],
        "role": row.get("role"),
        "must_change_password": bool(row.get("must_change_password")),
    })


@app.route("/api/auth/logout", methods=["POST"])
def auth_logout():
    session.clear()
    return jsonify({"success": True})


@app.route("/api/auth/api_key", methods=["GET"])
def auth_get_api_key():
    """Return (or auto-create) the API key for external CLI integration."""
    if not is_admin_user(session.get("user_id")):
        return jsonify({"error": "관리자만 API Key를 조회할 수 있습니다."}), 403
    return jsonify({"api_key": get_or_create_api_key()})


@app.route("/api/auth/api_key/regenerate", methods=["POST"])
def auth_regenerate_api_key():
    """Generate a new API key, invalidating the previous one."""
    if not is_admin_user(session.get("user_id")):
        return jsonify({"error": "관리자만 API Key를 재발급할 수 있습니다."}), 403
    new_key = "rnxt-" + uuid.uuid4().hex
    db = get_db()
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('api_key', ?)", (new_key,))
    db.commit()
    return jsonify({"api_key": new_key})


@app.route("/api/auth/change-password", methods=["POST"])
def auth_change_password():
    uid = session.get("user_id")
    if not uid:
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    data = request.json or {}
    current = data.get("current_password") or ""
    new_pw = data.get("new_password") or ""
    if len(new_pw) < 4:
        return jsonify({"success": False, "error": "새 비밀번호는 4자 이상이어야 합니다."}), 400
    row = get_user_by_id(uid)
    if not row or not check_password_hash(row["password_hash"], current):
        return jsonify({"success": False, "error": "현재 비밀번호가 올바르지 않습니다."}), 400
    db = get_db()
    db.execute(
        "UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?",
        (generate_password_hash(new_pw), uid),
    )
    db.commit()
    return jsonify({"success": True})


@app.route("/api/admin/users")
def api_admin_users_list():
    uid = session.get("user_id")
    if not is_admin_user(uid):
        return jsonify({"success": False, "error": "Forbidden"}), 403
    db = get_db()
    rows = db.execute(
        "SELECT id, name, affiliation, phone, email, role, must_change_password, created_at, created_by "
        "FROM users ORDER BY created_at DESC"
    ).fetchall()
    return jsonify({"success": True, "users": [dict_from_row(r) for r in rows]})


DEFAULT_USER_PASSWORD = "user1234"


@app.route("/api/admin/users/<user_id>/reset-password", methods=["POST"])
def api_admin_users_reset_password(user_id):
    """Admin-only: force-reset a general user's password.

    The next login will be prompted to change the password (must_change_password=1).
    To keep the attack surface small this endpoint refuses to:
      - reset an admin's password (including the admin's own)
      - reset a non-existent user
    """
    acting_uid = session.get("user_id")
    if not is_admin_user(acting_uid):
        return jsonify({"success": False, "error": "Forbidden"}), 403

    target_id = (user_id or "").strip()
    if not target_id:
        return jsonify({"success": False, "error": "사용자 ID가 필요합니다."}), 400

    target = get_user_by_id(target_id)
    if not target:
        return jsonify({"success": False, "error": "존재하지 않는 사용자입니다."}), 404

    if (target.get("role") or "") == "admin":
        return jsonify({
            "success": False,
            "error": "관리자 계정의 비밀번호는 이 기능으로 초기화할 수 없습니다.",
        }), 403

    data = request.json or {}
    new_pw = (data.get("new_password") or "").strip() or DEFAULT_USER_PASSWORD
    if len(new_pw) < 4:
        return jsonify({"success": False, "error": "비밀번호는 4자 이상이어야 합니다."}), 400

    db = get_db()
    db.execute(
        "UPDATE users SET password_hash=?, must_change_password=1 WHERE id=?",
        (generate_password_hash(new_pw), target_id),
    )
    db.commit()

    return jsonify({
        "success": True,
        "user_id": target_id,
        "temporary_password": new_pw,
        "must_change_password": True,
    })


@app.route("/api/admin/users", methods=["POST"])
def api_admin_users_create():
    uid = session.get("user_id")
    if not is_admin_user(uid):
        return jsonify({"success": False, "error": "Forbidden"}), 403
    data = request.json or {}
    new_id = (data.get("user_id") or data.get("id") or "").strip()
    name = (data.get("name") or "").strip()
    if not new_id or not name:
        return jsonify({"success": False, "error": "사용자 ID와 이름은 필수입니다."}), 400
    db = get_db()
    if db.execute("SELECT 1 FROM users WHERE id=?", (new_id,)).fetchone():
        return jsonify({"success": False, "error": "이미 존재하는 ID입니다."}), 400
    now = datetime.now().isoformat()
    default_pw = DEFAULT_USER_PASSWORD
    db.execute(
        """INSERT INTO users (id, password_hash, role, name, affiliation, phone, email,
           must_change_password, created_at, created_by)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (
            new_id,
            generate_password_hash(default_pw),
            "user",
            name,
            (data.get("affiliation") or "").strip(),
            (data.get("phone") or "").strip(),
            (data.get("email") or "").strip(),
            1,
            now,
            uid,
        ),
    )
    db.commit()
    return jsonify({"success": True, "user_id": new_id})


def _profile_from_row(row):
    return {
        "id": row["id"],
        "user_id": row["id"],
        "name": row.get("name") or "",
        "affiliation": row.get("affiliation") or "",
        "phone": row.get("phone") or "",
        "email": row.get("email") or "",
        "role": row.get("role") or "user",
        "must_change_password": bool(row.get("must_change_password")),
    }


def _save_user_profile(db, actor_id, user_id, data):
    """Update profile fields. Role changes are limited to an admin actor."""
    target = find_user_for_login(user_id)
    if not target:
        raise LookupError("존재하지 않는 사용자입니다.")
    actor_is_admin = is_admin_user(actor_id)
    if not actor_is_admin and actor_id != target["id"]:
        raise PermissionError("본인 정보만 수정할 수 있습니다.")

    name = str(data.get("name") if "name" in data else target.get("name") or "").strip()
    if not name:
        raise ValueError("이름은 필수입니다.")
    affiliation = str(
        data.get("affiliation") if "affiliation" in data else target.get("affiliation") or ""
    ).strip()
    phone = str(data.get("phone") if "phone" in data else target.get("phone") or "").strip()
    email = str(data.get("email") if "email" in data else target.get("email") or "").strip()
    role = target.get("role") or "user"
    if "role" in data and data.get("role") is not None:
        requested = str(data.get("role") or "").strip().lower()
        if requested not in ("admin", "user"):
            raise ValueError("역할은 관리자 또는 일반만 선택할 수 있습니다.")
        if requested != role and not actor_is_admin:
            raise PermissionError("역할은 관리자만 변경할 수 있습니다.")
        if actor_is_admin:
            role = requested
    if role != "admin" and (target.get("role") or "") == "admin":
        others = db.execute(
            "SELECT COUNT(*) c FROM users WHERE role='admin' AND id!=?",
            (target["id"],),
        ).fetchone()["c"]
        if others < 1:
            raise ValueError("마지막 관리자의 역할은 바꿀 수 없습니다.")
    db.execute(
        "UPDATE users SET name=?, affiliation=?, phone=?, email=?, role=? WHERE id=?",
        (name, affiliation, phone, email, role, target["id"]),
    )
    updated = dict_from_row(
        db.execute("SELECT * FROM users WHERE id=?", (target["id"],)).fetchone()
    )
    return _profile_from_row(updated)


@app.route("/api/users/<user_id>", methods=["PUT"])
def api_update_user(user_id):
    actor = session.get("user_id")
    if not actor:
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    db = get_db()
    try:
        profile = _save_user_profile(db, actor, user_id, request.json or {})
        db.commit()
    except LookupError as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 404
    except PermissionError as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 403
    except ValueError as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 400
    return jsonify({"success": True, "user": profile})


# ---------------------------------------------------------------------------
# Routes — Pages
# ---------------------------------------------------------------------------
@app.route("/favicon.ico")
def favicon():
    """Some browsers only request /favicon.ico; serve icon with no-cache headers."""
    path = os.path.join(app.static_folder, "leaninbio-icon.png")
    if not os.path.isfile(path):
        return ("", 404)
    resp = make_response(send_file(path, mimetype="image/png", max_age=0))
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    return resp


@app.after_request
def _static_no_cache_for_icons(response):
    """Prevent aggressive favicon caching when served from /static/ in dev."""
    if request.path.startswith("/static/") and "leaninbio-icon" in request.path:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@app.route("/")
def index():
    return render_template(
        "index.html",
        has_auth_session=bool(session.get("user_id")),
        app_version=APP_VERSION,
    )


@app.route("/api/version")
def api_version():
    return jsonify({"version": APP_VERSION})


@app.route("/developer")
def api_explorer():
    """API Explorer — 3rd party developer guide (no auth required)."""
    return render_template("api_explorer.html", app_version=APP_VERSION)


@app.route("/api/developer/download/<filename>")
def developer_download(filename):
    """Serve developer-facing helper files for download (no auth required)."""
    allowed = {
        "roche_client": ("roche_client.py", "roche_client.py"),
        "cli_guide":    ("CLI_GUIDE.md",     "CLI_GUIDE.md"),
    }
    if filename not in allowed:
        return jsonify({"error": "Not found"}), 404

    src_name, dl_name = allowed[filename]

    # BASE_DIR = /roche_nxt (= $HOST_DIR bind-mounted into container)
    # tools/ and docs/ live directly under the install root.
    search_paths = [
        os.path.join(BASE_DIR, "tools", src_name),
        os.path.join(BASE_DIR, "docs",  src_name),
        os.path.join(BASE_DIR, src_name),
    ]
    for path in search_paths:
        if os.path.isfile(path):
            return send_file(
                path,
                as_attachment=True,
                download_name=dl_name,
                mimetype="text/plain",
            )
    return jsonify({
        "error": f"{src_name} not found. "
                 f"Make sure the source package (Roche_nxt_vX.X.X.tar.gz) has been extracted "
                 f"into the install directory ({BASE_DIR})."
    }), 404


@app.route("/api/features")
def api_features():
    chain_ready = os.path.isfile(LIFTOVER_CHAIN_HG38_TO_HG19)
    return jsonify({
        "longitudinal": longitudinal_feature_enabled(),
        "igv": True,
        "hg19_view": bool(chain_ready),
        "hg19_chain_missing": not chain_ready,
    })


@app.route("/api/system_resources")
def api_system_resources():
    """Return detected system resources and current effective limits."""
    sys_cpus, sys_mem = detect_system_resources()
    max_cpus, max_mem, max_conc = get_resource_limits()
    cpus_per_sample = max_cpus // max(1, max_conc)
    mem_per_sample = max_mem // max(1, max_conc)
    db = get_db()
    running = db.execute(
        "SELECT COUNT(*) c FROM orders WHERE status IN ('starting', 'running')"
    ).fetchone()["c"]
    return jsonify({
        "system_cpus": sys_cpus,
        "system_memory_gb": sys_mem,
        "max_cpus": max_cpus,
        "max_memory_gb": max_mem,
        "max_concurrent_samples": max_conc,
        "cpus_per_sample": cpus_per_sample,
        "memory_per_sample_gb": mem_per_sample,
        "currently_running": running,
        "estimated_cpus_per_sample": ESTIMATED_CPUS_PER_SAMPLE,
        "estimated_mem_per_sample": ESTIMATED_MEM_GB_PER_SAMPLE,
    })


# ---------------------------------------------------------------------------
# Routes — Dashboard API
# ---------------------------------------------------------------------------
@app.route("/api/dashboard")
def api_dashboard():
    db = get_db()
    sync_order_statuses()
    owner_sql, owner_params = _owner_predicate("created_by_user_id")

    def _count(status=None):
        clauses, params = [], []
        if status:
            clauses.append("status=?")
            params.append(status)
        if owner_sql:
            clauses.append(owner_sql)
            params.extend(owner_params)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return db.execute("SELECT COUNT(*) c FROM orders" + where, params).fetchone()["c"]

    total = _count()
    running = _count("running")
    completed = _count("completed")
    failed = _count("failed")
    queued = _count("queued")
    registered = _count("registered")

    recent_owner, recent_params = _owner_predicate("o.created_by_user_id")
    recent_where = ("WHERE " + recent_owner) if recent_owner else ""
    recent = db.execute(
        f"""SELECT o.id, o.order_name, o.sample_name, o.status, o.updated_at,
                  o.panel_type, o.service_id,
                  COALESCE(s.name_en, o.service_id) AS service_name,
                  COALESCE(s.color, '#64748B') AS service_color
           FROM orders o
           LEFT JOIN services s ON s.id=o.service_id
           {recent_where}
           ORDER BY o.updated_at DESC LIMIT 10""",
        recent_params,
    ).fetchall()
    queued_clauses = ["o.status='queued'"]
    queued_params = []
    if recent_owner:
        queued_clauses.append(recent_owner)
        queued_params.extend(recent_params)
    queued_orders = db.execute(
        f"""SELECT o.id, o.order_name, o.sample_name, o.updated_at, o.service_id,
                  COALESCE(s.name_en, o.service_id) AS service_name,
                  COALESCE(s.color, '#64748B') AS service_color
           FROM orders o
           LEFT JOIN services s ON s.id=o.service_id
           WHERE {" AND ".join(queued_clauses)}
           ORDER BY o.updated_at ASC, o.created_at ASC, o.id ASC""",
        queued_params,
    ).fetchall()

    return jsonify({
        "total": total, "running": running, "completed": completed,
        "failed": failed, "queued": queued, "registered": registered,
        "recent": [dict_from_row(r) for r in recent],
        "queued_orders": [dict_from_row(r) for r in queued_orders],
    })


@app.route("/api/resources")
def api_resources():
    cpu = psutil.cpu_percent(interval=0.5)
    mem = psutil.virtual_memory()

    run_path = BASE_DIR if os.path.exists(BASE_DIR) else "/"
    disk_run = psutil.disk_usage(run_path)

    # FASTQ disk usage must be measured on a path visible inside the container.
    # FASTQ_HOST_DIR is the host path (e.g. /data/Output) and usually does not
    # exist in-container; the bind mount is FASTQ_SOURCE_DIR (/fastq_source).
    if os.path.isdir(FASTQ_SOURCE_DIR):
        fastq_path = FASTQ_SOURCE_DIR
    elif FASTQ_HOST_DIR and os.path.exists(FASTQ_HOST_DIR):
        fastq_path = FASTQ_HOST_DIR
    else:
        fastq_path = run_path
    disk_fastq = psutil.disk_usage(fastq_path)

    # BAM archive is always represented on the dashboard. In Compose,
    # /bam_archive is mounted either from the configured host directory or
    # from the local default directory; outside Compose, fall back safely.
    if os.path.isdir(BAM_ARCHIVE_DIR):
        bam_path = BAM_ARCHIVE_DIR
    elif BAM_BACKUP_HOST_DIR and os.path.exists(BAM_BACKUP_HOST_DIR):
        bam_path = BAM_BACKUP_HOST_DIR
    else:
        bam_path = run_path
    disk_bam = psutil.disk_usage(bam_path)

    # 실행 중인 분석 컨테이너 수 (nxt_ 접두어)
    try:
        nxt_result = subprocess.run(
            ["docker", "ps", "--filter", "name=nxt_", "--format", "{{.Names}}"],
            capture_output=True, text=True, timeout=5,
        )
        running_analyses = len([l for l in nxt_result.stdout.strip().splitlines() if l])
    except Exception:
        running_analyses = 0

    return jsonify({
        "cpu_percent": cpu,
        "cpu_count": psutil.cpu_count(),
        "mem_total_gb": round(mem.total / 1e9, 1),
        "mem_used_gb": round(mem.used / 1e9, 1),
        "mem_percent": mem.percent,
        # 실행환경 디스크
        "disk_total_gb":   round(disk_run.total / 1e9, 1),
        "disk_used_gb":    round(disk_run.used  / 1e9, 1),
        "disk_percent":    disk_run.percent,
        # Fastq 디스크 (실행환경과 같은 파티션이면 동일 값)
        "disk_fastq_total_gb":  round(disk_fastq.total / 1e9, 1),
        "disk_fastq_used_gb":   round(disk_fastq.used  / 1e9, 1),
        "disk_fastq_percent":   disk_fastq.percent,
        "disk_fastq_same":      os.path.realpath(fastq_path) == os.path.realpath(run_path)
                                or disk_run.total == disk_fastq.total,
        # BAM archive disk (uses the default local mount when no custom path is set)
        "disk_bam_total_gb": round(disk_bam.total / 1e9, 1),
        "disk_bam_used_gb": round(disk_bam.used / 1e9, 1),
        "disk_bam_percent": disk_bam.percent,
        "disk_bam_same": os.path.realpath(bam_path) == os.path.realpath(run_path)
                         or disk_run.total == disk_bam.total,
        "running_analyses": running_analyses,
    })


# ---------------------------------------------------------------------------
# Routes — Orders API
# ---------------------------------------------------------------------------
@app.route("/api/services")
def api_services():
    db = get_db()
    include_inactive = request.args.get("include_inactive", "").lower() in ("1", "true", "yes")
    if include_inactive and not is_admin_user(session.get("user_id")):
        include_inactive = False
    where = "" if include_inactive else " WHERE is_active=1"
    service_rows = db.execute(
        "SELECT * FROM services" + where + " ORDER BY display_order, name_en COLLATE NOCASE"
    ).fetchall()
    result = []
    for service_row in service_rows:
        service = _service_from_row(service_row)
        rows = db.execute(
            """SELECT * FROM service_presets WHERE service_id=?
               ORDER BY is_default DESC, name COLLATE NOCASE, created_at""",
            (service["id"],),
        ).fetchall()
        service["presets"] = [_preset_from_row(row) for row in rows]
        result.append(service)
    return jsonify({"services": result})


_SERVICE_MUTABLE_FIELDS = (
    "name_en", "name_ko", "subtitle_ko", "description_en", "description_ko",
    "color", "icon", "panel_type", "workflow_type", "supports_longitudinal",
    "is_active", "display_order",
)
_SERVICE_WORKFLOWS = {"exome", "rna", "lymphoma"}
_SERVICE_ICONS = {"droplet", "network", "target", "dna"}


def _service_mutation_payload(data, existing=None):
    if not isinstance(data, dict):
        raise ValueError("JSON object required")
    result = dict(existing or {})
    result.update({key: data[key] for key in _SERVICE_MUTABLE_FIELDS if key in data})
    service_id = str(data.get("id", result.get("id", ""))).strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,49}", service_id):
        raise ValueError("id must be 2-50 lowercase letters, numbers, or underscores")
    name_en = str(result.get("name_en") or "").strip()
    if not name_en or len(name_en) > 100:
        raise ValueError("name_en is required and must be at most 100 characters")
    panel_type = str(result.get("panel_type") or "exome").strip().lower()
    workflow_type = str(result.get("workflow_type") or panel_type).strip().lower()
    if panel_type not in ("exome", "rna"):
        raise ValueError("panel_type must be exome or rna")
    if workflow_type not in _SERVICE_WORKFLOWS:
        raise ValueError("unsupported workflow_type")
    icon = str(result.get("icon") or "target").strip().lower()
    if icon not in _SERVICE_ICONS:
        raise ValueError("unsupported icon")
    color = str(result.get("color") or "#2563EB").strip().upper()
    if not re.fullmatch(r"#[0-9A-F]{6}", color):
        raise ValueError("color must be a six-digit hex value")

    def as_bool(value, default=False):
        if value is None:
            return default
        if isinstance(value, str):
            if value.lower() not in ("true", "false", "1", "0"):
                raise ValueError("boolean field has an invalid value")
            return value.lower() in ("true", "1")
        return bool(value)

    try:
        display_order = int(result.get("display_order", 0))
    except (TypeError, ValueError):
        raise ValueError("display_order must be an integer")
    return {
        "id": service_id, "name_en": name_en,
        "name_ko": str(result.get("name_ko") or "").strip(),
        "subtitle_ko": str(result.get("subtitle_ko") or "").strip(),
        "description_en": str(result.get("description_en") or "").strip(),
        "description_ko": str(result.get("description_ko") or "").strip(),
        "color": color, "icon": icon, "panel_type": panel_type,
        "workflow_type": workflow_type,
        "supports_longitudinal": as_bool(result.get("supports_longitudinal"), False),
        "is_active": as_bool(result.get("is_active"), True),
        "display_order": display_order,
    }


@app.route("/api/services", methods=["POST"])
def api_create_service():
    if not is_admin_user(session.get("user_id")):
        return jsonify({"success": False, "error": "Admin only"}), 403
    db = get_db()
    try:
        data = dict(request.json or {})
        if "display_order" not in data:
            data["display_order"] = db.execute(
                "SELECT COALESCE(MAX(display_order),0)+1 FROM services"
            ).fetchone()[0]
        service = _service_mutation_payload(data)
        now = datetime.now().isoformat()
        db.execute(
            """INSERT INTO services
               (id,name_en,name_ko,subtitle_ko,description_en,description_ko,
                color,icon,panel_type,workflow_type,supports_longitudinal,
                is_active,display_order,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            tuple(service[key] for key in (
                "id","name_en","name_ko","subtitle_ko","description_en","description_ko",
                "color","icon","panel_type","workflow_type","supports_longitudinal",
                "is_active","display_order",
            )) + (now, now),
        )
        config = _normalize_preset_config(PRESET_DEFAULTS)
        preset_id = "preset-" + uuid.uuid4().hex
        db.execute(
            """INSERT INTO service_presets
               (id,service_id,name,is_default,config_json,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?)""",
            (preset_id, service["id"], "Default", 1,
             json.dumps(config, ensure_ascii=False, sort_keys=True), now, now),
        )
        db.commit()
    except (ValueError, sqlite3.IntegrityError) as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 400
    return jsonify({"success": True, "service": _get_service(db, service["id"])}), 201


@app.route("/api/services/<service_id>", methods=["PUT"])
def api_update_service(service_id):
    if not is_admin_user(session.get("user_id")):
        return jsonify({"success": False, "error": "Admin only"}), 403
    db = get_db()
    existing = _get_service(db, service_id)
    if not existing:
        return jsonify({"success": False, "error": "Service not found"}), 404
    try:
        data = dict(request.json or {})
        if "id" in data and data["id"] != service_id:
            raise ValueError("service id cannot be changed")
        data["id"] = service_id
        service = _service_mutation_payload(data, existing)
        fields = list(_SERVICE_MUTABLE_FIELDS)
        db.execute(
            "UPDATE services SET " + ",".join(field + "=?" for field in fields)
            + ",updated_at=? WHERE id=?",
            tuple(int(service[field]) if field in ("supports_longitudinal", "is_active")
                  else service[field] for field in fields)
            + (datetime.now().isoformat(), service_id),
        )
        db.commit()
    except (ValueError, sqlite3.IntegrityError) as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 400
    return jsonify({"success": True, "service": _get_service(db, service_id)})


@app.route("/api/services/<service_id>", methods=["DELETE"])
def api_disable_service(service_id):
    if not is_admin_user(session.get("user_id")):
        return jsonify({"success": False, "error": "Admin only"}), 403
    db = get_db()
    if not _get_service(db, service_id):
        return jsonify({"success": False, "error": "Service not found"}), 404
    db.execute(
        "UPDATE services SET is_active=0,updated_at=? WHERE id=?",
        (datetime.now().isoformat(), service_id),
    )
    db.commit()
    return jsonify({"success": True})


def _preset_mutation_payload(data, existing=None):
    if not isinstance(data, dict):
        raise ValueError("JSON object required")
    service_id = data.get("service_id", existing["service_id"] if existing else "")
    if not _get_service(get_db(), service_id):
        raise ValueError("invalid service_id")
    name = str(data.get("name", existing["name"] if existing else "")).strip()
    if not name or len(name) > 100:
        raise ValueError("name is required and must be at most 100 characters")
    old_config = json.loads(existing["config_json"]) if existing else None
    config_input = data.get("config", old_config)
    config = _normalize_preset_config(config_input, old_config)
    _validate_reference_bed_compatibility(
        config.get("reference"),
        (
            ("Capture BED", config.get("bed_file")),
            ("Primary BED", config.get("bed_primary_file")),
            ("Bait Interval List", config.get("bed_bait_file")),
        ),
    )
    default_value = data.get("is_default", existing["is_default"] if existing else False)
    if isinstance(default_value, str):
        if default_value.strip().lower() not in ("true", "false", "1", "0"):
            raise ValueError("is_default must be boolean")
        default_value = default_value.strip().lower() in ("true", "1")
    if not isinstance(default_value, (bool, int)) or default_value not in (True, False, 1, 0):
        raise ValueError("is_default must be boolean")
    is_default = bool(default_value)
    return service_id, name, is_default, config


@app.route("/api/service-presets", methods=["POST"])
def api_create_service_preset():
    if not is_admin_user(session.get("user_id")):
        return jsonify({"success": False, "error": "Admin only"}), 403
    db = get_db()
    try:
        service_id, name, is_default, config = _preset_mutation_payload(request.json)
        if not db.execute(
            "SELECT 1 FROM service_presets WHERE service_id=? LIMIT 1", (service_id,)
        ).fetchone():
            is_default = True
        now = datetime.now().isoformat()
        preset_id = "preset-" + uuid.uuid4().hex
        if is_default:
            db.execute("UPDATE service_presets SET is_default=0 WHERE service_id=?", (service_id,))
        db.execute(
            """INSERT INTO service_presets
               (id, service_id, name, is_default, config_json, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?)""",
            (preset_id, service_id, name, int(is_default),
             json.dumps(config, ensure_ascii=False, sort_keys=True), now, now),
        )
        db.commit()
    except (ValueError, TypeError, json.JSONDecodeError, sqlite3.IntegrityError) as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 400
    row = db.execute("SELECT * FROM service_presets WHERE id=?", (preset_id,)).fetchone()
    return jsonify({"success": True, "preset": _preset_from_row(row)}), 201


@app.route("/api/service-presets/<preset_id>", methods=["PUT"])
def api_update_service_preset(preset_id):
    if not is_admin_user(session.get("user_id")):
        return jsonify({"success": False, "error": "Admin only"}), 403
    db = get_db()
    existing = db.execute("SELECT * FROM service_presets WHERE id=?", (preset_id,)).fetchone()
    if not existing:
        return jsonify({"success": False, "error": "Preset not found"}), 404
    existing = dict_from_row(existing)
    try:
        service_id, name, is_default, config = _preset_mutation_payload(request.json, existing)
        if service_id != existing["service_id"]:
            raise ValueError("service_id cannot be changed")
        if existing["is_default"] and not is_default:
            raise ValueError("default preset cannot be unset; set another preset as default")
        now = datetime.now().isoformat()
        if is_default:
            db.execute(
                "UPDATE service_presets SET is_default=0, updated_at=? WHERE service_id=? AND id!=?",
                (now, service_id, preset_id),
            )
        db.execute(
            """UPDATE service_presets
               SET name=?, is_default=?, config_json=?, updated_at=? WHERE id=?""",
            (name, int(is_default), json.dumps(config, ensure_ascii=False, sort_keys=True),
             now, preset_id),
        )
        updated_orders = _propagate_preset_to_orders(db, preset_id, name, config, now)
        db.commit()
    except (ValueError, TypeError, json.JSONDecodeError, sqlite3.IntegrityError) as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 400
    row = db.execute("SELECT * FROM service_presets WHERE id=?", (preset_id,)).fetchone()
    return jsonify({
        "success": True,
        "preset": _preset_from_row(row),
        "updated_orders": updated_orders,
    })


@app.route("/api/service-presets/<preset_id>", methods=["DELETE"])
def api_delete_service_preset(preset_id):
    if not is_admin_user(session.get("user_id")):
        return jsonify({"success": False, "error": "Admin only"}), 403
    db = get_db()
    row = db.execute("SELECT * FROM service_presets WHERE id=?", (preset_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Preset not found"}), 404
    count = db.execute(
        "SELECT COUNT(*) FROM service_presets WHERE service_id=?", (row["service_id"],)
    ).fetchone()[0]
    if row["is_default"] or count <= 1:
        return jsonify({
            "success": False,
            "error": "The default or only preset cannot be deleted",
        }), 400
    db.execute("DELETE FROM service_presets WHERE id=?", (preset_id,))
    db.commit()
    return jsonify({"success": True})


def _enrich_order_artifacts(order):
    """Attach result availability flags used by list and Case action controls."""
    order = dict(order)
    sample = order.get("sample_name", "")
    order_id = order.get("id", "")
    root = _order_results_root(order)
    order["has_vcf"] = bool(
        glob.glob(os.path.join(root, "**", f"{sample}*.vcf"), recursive=True)
    ) if root else False
    order["has_log"] = bool(
        os.path.isfile(os.path.join(LOG_DIR, f"{sample}_{order_id}_nf.log"))
        or glob.glob(os.path.join(LOG_DIR, f"{sample}_*_nf.log"))
    )
    qc_dir = os.path.join(root, "QC_report") if root else ""
    order["has_qc"] = bool(qc_dir and os.path.isdir(qc_dir) and os.listdir(qc_dir))
    order["has_expression"] = bool(
        root and glob.glob(os.path.join(root, "expression_plots", f"{sample}_expression_summary.tsv"))
    )
    state = _qc_detail_state(order)
    order["qc_detail_status"] = state["status"]
    order["qc_detail_progress"] = state["progress"]
    order["qc_detail_message"] = state["message"]
    return order


def _qc_detail_dir(order):
    root = _order_results_root(order)
    if not root:
        return None
    return os.path.join(root, "qc_detail")


def _qc_detail_state(order):
    directory = _qc_detail_dir(order)
    path = os.path.join(directory, "status.json") if directory else ""
    if not path or not os.path.isfile(path):
        return {"status": "", "progress": 0, "message": ""}
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {"status": "", "progress": 0, "message": ""}
    return {
        "status": str(data.get("status") or ""),
        "progress": int(data.get("progress") or 0),
        "message": str(data.get("message") or ""),
    }


def _qc_detail_container(order_id):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "", str(order_id))[:24]
    return f"qcd_{safe}"


def _case_orders(db, case_id):
    rows = db.execute(
        """SELECT * FROM orders WHERE case_id=?
           ORDER BY CASE specimen_role
               WHEN 'somatic' THEN 0 WHEN 'baseline' THEN 1
               WHEN 'germline' THEN 2 ELSE 3 END,
               COALESCE(followup_sequence, 0), collected_at, created_at""",
        (case_id,),
    ).fetchall()
    return [_enrich_order_artifacts(dict_from_row(row)) for row in rows]


def _case_readiness(case, orders):
    by_role = {}
    for order in orders:
        by_role.setdefault(order.get("specimen_role"), []).append(order)
    if case["analysis_mode"] == "somatic":
        somatic = (by_role.get("somatic") or [None])[0]
        missing = [] if somatic else ["somatic"]
        return {
            "can_run": bool(somatic),
            "missing": missing,
            "somatic_status": somatic.get("status") if somatic else None,
        }

    baseline = (by_role.get("baseline") or [None])[0]
    germline = (by_role.get("germline") or [None])[0]
    missing = []
    if not baseline:
        missing.append("baseline")
    elif baseline.get("status") != "completed":
        missing.append("baseline_completed")
    if not germline:
        missing.append("germline")
    elif germline.get("status") != "completed":
        missing.append("germline_completed")
    if baseline and germline and baseline.get("reference") != germline.get("reference"):
        missing.append("matching_reference")
    return {
        "can_run": not missing,
        "missing": missing,
        "baseline_status": baseline.get("status") if baseline else None,
        "germline_status": germline.get("status") if germline else None,
    }


def _case_response(db, case):
    case = dict_from_row(case) if not isinstance(case, dict) else dict(case)
    orders = _case_orders(db, case["id"])
    result = dict(case)
    result["somatic"] = next((o for o in orders if o["specimen_role"] == "somatic"), None)
    result["baseline"] = next((o for o in orders if o["specimen_role"] == "baseline"), None)
    result["germline"] = next((o for o in orders if o["specimen_role"] == "germline"), None)
    result["followups"] = [o for o in orders if o["specimen_role"] == "followup"]
    result["readiness"] = _case_readiness(case, orders)
    for followup in result["followups"]:
        followup["can_run"] = result["readiness"]["can_run"]
        followup["readiness"] = dict(result["readiness"])
    return result


def _case_order_payload(case, nested, role, **extra):
    if not isinstance(nested, dict):
        raise ValueError(f"{role} order payload must be an object")
    payload = dict(nested)
    payload.update({
        "case_id": case["id"],
        "specimen_role": role,
        "service_id": case["service_id"],
        "patient_name": case["patient_name"],
        "patient_dob": case["patient_dob"],
        "chart_number": case["chart_number"],
        "diagnosis": case["diagnosis"],
        "department": case.get("department", ""),
        "doctor_name": case.get("doctor_name", ""),
        "doctor_comment": case.get("doctor_comment", ""),
    })
    payload.update(extra)
    return payload


def _case_clinical_context(db, case):
    """Patient fields live on the case; clinical fields live on its orders."""
    context = dict_from_row(case) if not isinstance(case, dict) else dict(case)
    sibling = db.execute(
        """SELECT department, doctor_name, doctor_comment, patient_name,
                  patient_dob, diagnosis
           FROM orders WHERE case_id=?
           ORDER BY created_at LIMIT 1""",
        (context["id"],),
    ).fetchone()
    if sibling:
        for field in (
            "department", "doctor_name", "doctor_comment",
            "patient_name", "patient_dob", "diagnosis",
        ):
            if not context.get(field) and sibling[field]:
                context[field] = sibling[field]
    return context


def _detach_order_references(db, order_id):
    """Drop links from other orders so a deleted sample can be replaced."""
    rows = db.execute(
        """SELECT id, baseline_order_id, germline_order_id, followup_order_ids,
                  reuse_work_order_id
           FROM orders
           WHERE id!=?
             AND (baseline_order_id=? OR germline_order_id=? OR reuse_work_order_id=?
                  OR instr(COALESCE(followup_order_ids, ''), ?) > 0)""",
        (order_id, order_id, order_id, order_id, order_id),
    ).fetchall()
    now = datetime.now().isoformat()
    for row in rows:
        followups = [
            part.strip()
            for part in str(row["followup_order_ids"] or "").split(",")
            if part.strip() and part.strip() != order_id
        ]
        db.execute(
            """UPDATE orders
               SET baseline_order_id=?, germline_order_id=?, followup_order_ids=?,
                   reuse_work_order_id=?, updated_at=?
               WHERE id=?""",
            (
                "" if row["baseline_order_id"] == order_id else (row["baseline_order_id"] or ""),
                "" if row["germline_order_id"] == order_id else (row["germline_order_id"] or ""),
                ",".join(followups),
                "" if row["reuse_work_order_id"] == order_id else (row["reuse_work_order_id"] or ""),
                now,
                row["id"],
            ),
        )


def _relink_case_followups(db, case_id):
    """Point follow-ups at the baseline and germline currently in the case."""
    baseline = db.execute(
        "SELECT id FROM orders WHERE case_id=? AND specimen_role='baseline'",
        (case_id,),
    ).fetchone()
    germline = db.execute(
        "SELECT id FROM orders WHERE case_id=? AND specimen_role='germline'",
        (case_id,),
    ).fetchone()
    now = datetime.now().isoformat()
    if baseline:
        db.execute(
            """UPDATE orders SET baseline_order_id=?, updated_at=?
               WHERE case_id=? AND specimen_role='followup'""",
            (baseline["id"], now, case_id),
        )
    if germline:
        db.execute(
            """UPDATE orders SET germline_order_id=?, updated_at=?
               WHERE case_id=? AND specimen_role='followup'""",
            (germline["id"], now, case_id),
        )


def _stop_order_container(order):
    if order.get("status") != "running":
        return
    container_name = (order.get("container_name") or "").strip() or (
        f"nxt_{order['sample_name']}_{order['id'][:14]}"
    )
    try:
        subprocess.run(
            ["docker", "rm", "-f", container_name],
            capture_output=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    _cleanup_nf_lock(order["id"])


def _remove_order(db, order):
    """Delete one order, its result files, and references held by other orders."""
    order = dict_from_row(order) if not isinstance(order, dict) else order
    _stop_order_container(order)
    purge_order_disk_assets(order)
    _detach_order_references(db, order["id"])
    db.execute("DELETE FROM orders WHERE id=?", (order["id"],))
    case_id = (order.get("case_id") or "").strip()
    if case_id:
        db.execute(
            "UPDATE analysis_cases SET updated_at=? WHERE id=?",
            (datetime.now().isoformat(), case_id),
        )


@app.route("/api/cases", methods=["POST"])
def api_create_case():
    data = request.json or {}
    chart_number = str(data.get("chart_number") or "").strip()
    service_id = str(data.get("service_id") or "lymphoma").strip()
    analysis_mode = str(data.get("analysis_mode") or "somatic").strip().lower()
    db = get_db()
    service = _get_service(db, service_id, active_only=True)
    if not service or not service["supports_longitudinal"]:
        return jsonify({
            "success": False,
            "error": "service does not support longitudinal cases",
        }), 400
    if analysis_mode not in ("somatic", "longitudinal"):
        return jsonify({"success": False, "error": "invalid analysis_mode"}), 400
    patient_name = str(data.get("patient_name") or "").strip()
    if analysis_mode == "longitudinal" and (not chart_number or not patient_name):
        return jsonify({
            "success": False,
            "error": "longitudinal cases require patient_name and chart_number",
        }), 400
    if analysis_mode == "somatic" and not chart_number:
        return jsonify({"success": False, "error": "chart_number is required"}), 400

    case_id = "case-" + uuid.uuid4().hex
    now = datetime.now().isoformat()
    case = {
        "id": case_id, "service_id": service_id, "analysis_mode": analysis_mode,
        "chart_number": chart_number,
        "patient_name": patient_name,
        "patient_dob": str(data.get("patient_dob") or "").strip(),
        "diagnosis": str(data.get("diagnosis") or "").strip(),
        "department": str(data.get("department") or "").strip(),
        "doctor_name": str(data.get("doctor_name") or "").strip(),
        "doctor_comment": str(data.get("doctor_comment") or "").strip(),
    }
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """INSERT INTO analysis_cases
               (id, service_id, analysis_mode, chart_number, patient_name,
                patient_dob, diagnosis, status, created_at, updated_at, created_by)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (case_id, service_id, analysis_mode, chart_number, case["patient_name"],
             case["patient_dob"], case["diagnosis"], data.get("status") or "active",
             now, now, session.get("user_id") or ""),
        )
        order_ids = {}
        roles = ("baseline", "germline") if analysis_mode == "longitudinal" else ("somatic",)
        for role in roles:
            payload = _case_order_payload(
                case, data.get(role), role, order_type="baseline",
            )
            order_ids[role] = _insert_order(db, payload)
        db.commit()
    except (ValueError, RuntimeError, TypeError, json.JSONDecodeError,
            sqlite3.IntegrityError) as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 400
    return jsonify({"success": True, "case_id": case_id, "order_ids": order_ids}), 201


@app.route("/api/cases")
def api_cases():
    service_id = str(request.args.get("service_id") or "lymphoma").strip()
    db = get_db()
    service = _get_service(db, service_id)
    if not service or not service["supports_longitudinal"]:
        return jsonify({"error": "service does not support longitudinal cases"}), 400
    analysis_mode = str(request.args.get("analysis_mode") or "").strip().lower()
    if analysis_mode and analysis_mode not in ("somatic", "longitudinal"):
        return jsonify({"error": "invalid analysis_mode"}), 400
    sql = "SELECT * FROM analysis_cases WHERE service_id=?"
    params = [service_id]
    if analysis_mode:
        sql += " AND analysis_mode=?"
        params.append(analysis_mode)
    owner_sql, owner_params = _owner_predicate("created_by")
    if owner_sql:
        sql += " AND " + owner_sql
        params.extend(owner_params)
    cases = db.execute(sql + " ORDER BY created_at DESC", params).fetchall()
    result = []
    for row in cases:
        detail = _case_response(db, row)
        followups = detail.pop("followups")
        detail.pop("somatic")
        detail.pop("baseline")
        detail.pop("germline")
        role_statuses = {
            order["specimen_role"]: order["status"]
            for order in _case_orders(db, detail["id"])
            if order["specimen_role"] != "followup"
        }
        latest = followups[-1] if followups else None
        detail.update({
            "role_statuses": role_statuses,
            "somatic_status": role_statuses.get("somatic"),
            "baseline_status": role_statuses.get("baseline"),
            "germline_status": role_statuses.get("germline"),
            "followup_count": len(followups),
            "followup_slots": [
                {
                    "order_id": followup["id"],
                    "sequence": followup["followup_sequence"],
                    "sample_name": followup.get("sample_name"),
                    "collected_at": followup.get("collected_at"),
                    "status": followup["status"],
                }
                for followup in followups
                if 1 <= (followup.get("followup_sequence") or 0) <= MAX_CASE_FOLLOWUPS
            ],
            "latest_followup": ({
                "order_id": latest["id"],
                "sequence": latest["followup_sequence"],
                "date": latest.get("collected_at") or latest.get("created_at"),
                "status": latest["status"],
            } if latest else None),
            "latest_followup_date": (
                (latest.get("collected_at") or latest.get("created_at")) if latest else None
            ),
            "latest_followup_status": latest["status"] if latest else None,
        })
        result.append(detail)
    return jsonify(result)


@app.route("/api/cases/<case_id>")
def api_get_case(case_id):
    db = get_db()
    case = db.execute("SELECT * FROM analysis_cases WHERE id=?", (case_id,)).fetchone()
    if not case:
        return jsonify({"error": "Case not found"}), 404
    return jsonify(_case_response(db, case))


@app.route("/api/cases/<case_id>", methods=["DELETE"])
def api_delete_case(case_id):
    """Remove a longitudinal case and every sample and result stored in it."""
    db = get_db()
    case = db.execute("SELECT * FROM analysis_cases WHERE id=?", (case_id,)).fetchone()
    if not case:
        return jsonify({"success": False, "error": "Case not found"}), 404
    try:
        db.execute("BEGIN IMMEDIATE")
        orders = db.execute(
            "SELECT * FROM orders WHERE case_id=?", (case_id,)
        ).fetchall()
        removed = []
        for row in orders:
            order = dict_from_row(row)
            _remove_order(db, order)
            removed.append({
                "id": order["id"],
                "specimen_role": order.get("specimen_role") or "",
                "sample_name": order.get("sample_name") or "",
                "order_name": order.get("order_name") or "",
                "followup_sequence": order.get("followup_sequence"),
            })
        db.execute("DELETE FROM analysis_cases WHERE id=?", (case_id,))
        db.commit()
    except Exception as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 500
    return jsonify({"success": True, "deleted_orders": removed})


@app.route("/api/cases/<case_id>/specimens", methods=["POST"])
def api_create_case_specimen(case_id):
    """Register one Baseline, Germline, or Somatic sample into an existing case."""
    data = request.json or {}
    role = str(data.get("role") or "").strip().lower()
    if role not in ("baseline", "germline", "somatic"):
        return jsonify({
            "success": False,
            "error": "role must be baseline, germline, or somatic",
        }), 400
    nested = data.get("order")
    if nested is None:
        nested = {key: value for key, value in data.items() if key != "role"}
    if not isinstance(nested, dict):
        return jsonify({"success": False, "error": "order payload must be an object"}), 400

    db = get_db()
    case_row = db.execute(
        "SELECT * FROM analysis_cases WHERE id=?", (case_id,)
    ).fetchone()
    if not case_row:
        return jsonify({"success": False, "error": "Case not found"}), 404
    case = _case_clinical_context(db, case_row)
    if case["analysis_mode"] == "longitudinal" and role == "somatic":
        return jsonify({
            "success": False,
            "error": "Longitudinal 오더에는 Baseline 또는 Germline 샘플을 등록하세요.",
        }), 400
    if case["analysis_mode"] != "longitudinal" and role != "somatic":
        return jsonify({
            "success": False,
            "error": "이 Case에는 해당 샘플을 등록할 수 없습니다.",
        }), 400
    service = _get_service(db, case["service_id"])
    if not service or not service["supports_longitudinal"]:
        return jsonify({
            "success": False,
            "error": "service does not support longitudinal cases",
        }), 400
    nested = dict(nested)
    try:
        db.execute("BEGIN IMMEDIATE")
        if role in ("baseline", "germline"):
            peer = db.execute(
                """SELECT reference FROM orders
                   WHERE case_id=? AND specimen_role IN ('baseline', 'germline')
                     AND specimen_role!=? AND COALESCE(reference, '')!=''
                   LIMIT 1""",
                (case_id, role),
            ).fetchone()
            if peer:
                requested = str(nested.get("reference") or "").strip()
                if requested and requested != peer["reference"]:
                    raise ValueError(
                        "같은 Case의 Baseline과 Germline은 동일한 Reference를 사용해야 합니다."
                    )
                nested["reference"] = peer["reference"]
        payload = _case_order_payload(
            case, nested, role, order_type="baseline",
        )
        order_id = _insert_order(db, payload)
        _relink_case_followups(db, case_id)
        db.execute(
            "UPDATE analysis_cases SET updated_at=? WHERE id=?",
            (datetime.now().isoformat(), case_id),
        )
        db.commit()
    except (ValueError, RuntimeError, TypeError, json.JSONDecodeError,
            sqlite3.IntegrityError) as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 400
    order = dict_from_row(
        db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    )
    return jsonify({"success": True, "order_id": order_id, "order": order}), 201


@app.route("/api/cases/<case_id>/owner", methods=["POST"])
def api_reassign_case_owner(case_id):
    if not is_admin_user(session.get("user_id")):
        return jsonify({"success": False, "error": "관리자만 오더 등록자를 변경할 수 있습니다."}), 403
    data = request.json or {}
    db = get_db()
    try:
        result = _reassign_records_to_user(
            db, data.get("user_id") or "", case_id=case_id,
        )
        db.commit()
    except ValueError as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 400
    except LookupError as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 404
    return jsonify({"success": True, **result})


@app.route("/api/cases/<case_id>/followups", methods=["POST"])
def api_create_case_followup(case_id):
    db = get_db()
    case_row = db.execute("SELECT * FROM analysis_cases WHERE id=?", (case_id,)).fetchone()
    if not case_row:
        return jsonify({"success": False, "error": "Case not found"}), 404
    case = dict_from_row(case_row)
    if case["analysis_mode"] != "longitudinal":
        return jsonify({"success": False, "error": "Followups require a longitudinal case"}), 400
    service = _get_service(db, case["service_id"])
    if not service or not service["supports_longitudinal"]:
        return jsonify({
            "success": False, "error": "service does not support longitudinal cases"
        }), 400
    nested = (request.json or {}).get("followup")
    if nested is None:
        nested = request.json or {}
    try:
        db.execute("BEGIN IMMEDIATE")
        baseline = db.execute(
            "SELECT * FROM orders WHERE case_id=? AND specimen_role='baseline'",
            (case_id,),
        ).fetchone()
        germline = db.execute(
            "SELECT * FROM orders WHERE case_id=? AND specimen_role='germline'",
            (case_id,),
        ).fetchone()
        if not baseline or not germline:
            raise ValueError("case requires baseline and germline orders")
        if baseline["status"] != "completed" or germline["status"] != "completed":
            raise ValueError(
                "Baseline과 Germline 분석이 모두 완료된 후 Follow-up을 등록할 수 있습니다."
            )
        requested_reference = str(nested.get("reference") or baseline["reference"]).strip()
        if requested_reference != baseline["reference"] or requested_reference != germline["reference"]:
            raise ValueError(
                "Follow-up Reference는 Baseline 및 Germline과 동일해야 합니다."
            )
        nested["reference"] = requested_reference
        sequence = db.execute(
            "SELECT COALESCE(MAX(followup_sequence), 0) + 1 FROM orders WHERE case_id=?",
            (case_id,),
        ).fetchone()[0]
        prior_ids = [
            row["id"] for row in db.execute(
                """SELECT id FROM orders
                   WHERE case_id=? AND specimen_role='followup'
                   ORDER BY followup_sequence, created_at""",
                (case_id,),
            ).fetchall()
        ]
        payload = _case_order_payload(
            case, nested, "followup", order_type="longitudinal",
            followup_sequence=sequence, baseline_order_id=baseline["id"],
            germline_order_id=germline["id"], followup_order_ids=prior_ids,
        )
        for field in (
            "patient_name", "patient_dob", "chart_number", "department",
            "doctor_name", "diagnosis", "doctor_comment",
        ):
            if not payload.get(field):
                payload[field] = baseline[field] or ""
        order_id = _insert_order(db, payload, validate_longitudinal=False)
        db.execute(
            "UPDATE analysis_cases SET updated_at=? WHERE id=?",
            (datetime.now().isoformat(), case_id),
        )
        db.commit()
    except (ValueError, RuntimeError, TypeError, json.JSONDecodeError,
            sqlite3.IntegrityError) as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 400
    order = dict_from_row(db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())
    readiness = _case_readiness(case, _case_orders(db, case_id))
    return jsonify({
        "success": True, "order_id": order_id, "followup_sequence": sequence,
        "can_run": readiness["can_run"], "readiness": readiness, "order": order,
    }), 201


@app.route("/api/cases/<case_id>/longitudinal_data")
def api_case_longitudinal_data(case_id):
    db = get_db()
    case_row = db.execute("SELECT * FROM analysis_cases WHERE id=?", (case_id,)).fetchone()
    if not case_row:
        return jsonify({"error": "Case not found"}), 404
    case = dict_from_row(case_row)
    if case["analysis_mode"] != "longitudinal":
        return jsonify({"error": "Not a longitudinal case"}), 400

    followups = []
    rows = db.execute(
        """SELECT * FROM orders WHERE case_id=? AND specimen_role='followup'
           ORDER BY followup_sequence, collected_at, created_at""",
        (case_id,),
    ).fetchall()
    for row in rows:
        order = dict_from_row(row)
        candidates = _glob_in_order_results(
            order, os.path.join("**", f"{order['sample_name']}_longitudinal_analysis.csv")
        )
        csv_rows = None
        if candidates and os.path.isfile(candidates[0]):
            with open(candidates[0], "r", errors="replace") as handle:
                csv_rows = list(csv.DictReader(handle))
        followups.append({
            "order_id": order["id"], "order_name": order["order_name"],
            "sample_name": order["sample_name"], "status": order["status"],
            "followup_sequence": order["followup_sequence"],
            "collected_at": order.get("collected_at") or order.get("created_at"),
            "data": csv_rows,
        })
    detail = _case_response(db, case)
    return jsonify({
        "success": True, "case_id": case_id, "case": case,
        "baseline": detail["baseline"], "germline": detail["germline"],
        "followups": followups, "readiness": detail["readiness"],
    })


@app.route("/api/orders")
def api_orders():
    db = get_db()
    sync_order_statuses()
    status_filter = request.args.get("status")
    service_filter = request.args.get("service_id", "")
    order_view = str(request.args.get("view") or "").strip().lower()
    if order_view not in ("", "somatic", "legacy_longitudinal"):
        return jsonify({"error": "invalid order view"}), 400
    service_ids = [item.strip() for item in service_filter.split(",") if item.strip()]
    clauses, params = [], []
    if status_filter:
        clauses.append("status=?")
        params.append(status_filter)
    if service_ids:
        clauses.append("service_id IN (%s)" % ",".join("?" for _ in service_ids))
        params.extend(service_ids)
    if order_view == "somatic":
        clauses.append("COALESCE(order_type, 'baseline')!='longitudinal'")
        clauses.append(
            "(COALESCE(specimen_role, '') IN ('', 'somatic') "
            "AND COALESCE(case_id, '') NOT IN "
            "(SELECT id FROM analysis_cases WHERE analysis_mode='longitudinal'))"
        )
    elif order_view == "legacy_longitudinal":
        clauses.append("order_type='longitudinal'")
        clauses.append("COALESCE(case_id, '')=''")
    owner_sql, owner_params = _owner_predicate("created_by_user_id")
    if owner_sql:
        clauses.append(owner_sql)
        params.extend(owner_params)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = db.execute(
        "SELECT * FROM orders" + where + " ORDER BY created_at DESC", params
    ).fetchall()

    result = []
    for r in rows:
        result.append(_enrich_order_artifacts(dict_from_row(r)))
    return jsonify(result)


@app.route("/api/orders/completed_list")
def api_completed_list():
    """Return completed orders that can serve as Baseline/Germline/Followup references."""
    db = get_db()
    owner_sql, owner_params = _owner_predicate("created_by_user_id")
    where = "status='completed'"
    if owner_sql:
        where += " AND " + owner_sql
    rows = db.execute(
        "SELECT id, order_name, patient_name, sample_name, chart_number, order_type, "
        "service_id, status, created_at "
        "FROM orders WHERE " + where + " ORDER BY created_at DESC",
        owner_params,
    ).fetchall()
    return jsonify([dict_from_row(r) for r in rows])


@app.route("/api/orders", methods=["POST"])
def api_create_order():
    data = request.json or {}
    db = get_db()
    try:
        order_id = _insert_order(db, data)
        db.commit()
    except (ValueError, RuntimeError, TypeError, json.JSONDecodeError, sqlite3.IntegrityError) as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 400
    return jsonify({"success": True, "order_id": order_id})


@app.route("/api/orders/<order_id>")
def api_get_order(order_id):
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"error": "Not found"}), 404
    order = dict_from_row(row)
    build = _order_reference_build(order, db)
    order["reference_build"] = build
    order["reference_build_label"] = _reference_build_label(build)
    return jsonify(order)


@app.route("/api/orders/<order_id>/owner", methods=["POST"])
def api_reassign_order_owner(order_id):
    if not is_admin_user(session.get("user_id")):
        return jsonify({"success": False, "error": "관리자만 오더 등록자를 변경할 수 있습니다."}), 403
    data = request.json or {}
    db = get_db()
    try:
        result = _reassign_records_to_user(
            db, data.get("user_id") or "", order_id=order_id,
        )
        db.commit()
    except ValueError as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 400
    except LookupError as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 404
    return jsonify({"success": True, **result})


@app.route("/api/orders/<order_id>", methods=["PUT"])
def api_update_order(order_id):
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404
    if row["status"] not in ("registered", "failed", "cancelled", "completed"):
        return jsonify({
            "success": False,
            "error": "실행 중이거나 대기 중인 오더는 수정할 수 없습니다.",
        }), 400

    data = request.json or {}
    now = datetime.now().isoformat()
    try:
        _assert_orders_visible(db, [
            data.get("baseline_order_id") if "baseline_order_id" in data else None,
            data.get("germline_order_id") if "germline_order_id" in data else None,
            data.get("followup_order_ids") if "followup_order_ids" in data else None,
            data.get("reuse_work_order_id") if "reuse_work_order_id" in data else None,
        ])
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400

    order_type = data.get("order_type", row["order_type"])
    if order_type == "longitudinal" and not longitudinal_feature_enabled():
        if (row["order_type"] or "") != "longitudinal":
            return jsonify({"success": False, "error": "Longitudinal 분석이 설정에서 비활성화되어 있습니다."}), 403
    reuse_wid = (data.get("reuse_work_order_id") or "").strip() if "reuse_work_order_id" in data else None
    if reuse_wid is not None and reuse_wid:
        if order_type != "longitudinal":
            return jsonify({"success": False, "error": "reuse_work_order_id는 Longitudinal에서만 사용할 수 있습니다."}), 400
        src = db.execute("SELECT * FROM orders WHERE id=?", (reuse_wid,)).fetchone()
        if not src:
            return jsonify({"success": False, "error": "reuse_work_order_id: 오더를 찾을 수 없습니다."}), 400
        src = dict_from_row(src)
        if src.get("status") != "completed":
            return jsonify({"success": False, "error": "재사용할 오더는 분석 완료(completed) 상태여야 합니다."}), 400
        data["sample_name"] = src["sample_name"]
        data["r1_fastq"] = src["r1_fastq"]
        data["r2_fastq"] = src["r2_fastq"]

    sets = ["updated_at=?"]
    params = [now]

    preset_inputs_supplied = any(key in data for key in ORDER_PRESET_FIELDS)
    preset_selection_changed = "service_id" in data or "preset_id" in data
    if preset_inputs_supplied or preset_selection_changed:
        service_id = str(data.get("service_id", row["service_id"] or "lymphoma")).strip()
        requested_preset_id = data.get("preset_id") if "preset_id" in data else row["preset_id"]
        if "service_id" in data and service_id != row["service_id"] and "preset_id" not in data:
            requested_preset_id = None
        try:
            preset, preset_config = _resolve_order_preset(db, service_id, requested_preset_id)
            base_config = preset_config
            if preset_inputs_supplied and not preset_selection_changed and row["preset_snapshot"]:
                try:
                    base_config = _normalize_preset_config(json.loads(row["preset_snapshot"]))
                except (ValueError, TypeError, json.JSONDecodeError):
                    base_config = preset_config
            snapshot = _snapshot_with_order_overrides(base_config, data)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            return jsonify({"success": False, "error": str(exc)}), 400
        resolved = _order_values_from_snapshot(snapshot)
        selected_service = _get_service(db, service_id, active_only=True)
        preset_updates = {
            "service_id": service_id,
            "preset_id": preset["id"],
            "preset_name": preset["name"],
            "preset_snapshot": json.dumps(snapshot, ensure_ascii=False, sort_keys=True),
            **resolved,
        }
        if preset_selection_changed:
            preset_updates["panel_type"] = selected_service["panel_type"]
        for col, val in preset_updates.items():
            sets.append(f"{col}=?")
            params.append(val)

    editable = [
        "order_name", "patient_name", "patient_dob", "chart_number",
        "department", "doctor_name", "diagnosis", "doctor_comment",
        "sample_name", "r1_fastq", "r2_fastq", "profile", "delete_intermediate",
        "order_type", "baseline_order_id", "germline_order_id", "followup_order_ids",
        "reuse_work_order_id",
    ]
    for col in editable:
        if col in data:
            val = data[col]
            if col == "followup_order_ids" and isinstance(val, list):
                val = ",".join(val)
            sets.append(f"{col}=?")
            params.append(val)

    merged = dict_from_row(row)
    for col, val in zip(
        [s.split("=")[0] for s in sets if s != "updated_at=?"],
        params[1:],
    ):
        if col != "id":
            merged[col] = val
    try:
        _validate_reference_bed_compatibility(
            merged.get("reference"),
            (
                ("Capture BED", merged.get("bed_file")),
                ("Primary BED", merged.get("bed_primary_file")),
                ("Bait Interval List", merged.get("bed_bait_file")),
            ),
        )
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    if (merged.get("order_type") or "") == "longitudinal":
        try:
            _validate_longitudinal_peers(db, merged)
        except RuntimeError as exc:
            return jsonify({"success": False, "error": str(exc)}), 400

    params.append(order_id)
    db.execute(f"UPDATE orders SET {', '.join(sets)} WHERE id=?", params)
    db.commit()
    return jsonify({"success": True})


@app.route("/api/orders/<order_id>/start", methods=["POST"])
def api_start_order(order_id):
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404
    order = dict_from_row(row)
    try:
        cid = start_analysis(
            order,
            force=False,
            resume=True,
            started_by_user_id=session.get("user_id") or "",
            queue_if_busy=True,
            launch_mode="start",
        )
        if cid is None:
            return jsonify({
                "success": True,
                "queued": True,
                "message": "실행 슬롯이 모두 사용 중이어서 대기열에 등록했습니다.",
            })
        return jsonify({
            "success": True,
            "queued": False,
            "container_id": cid,
            "message": "Nextflow 분석을 시작했습니다.",
        })
    except Exception as e:
        now = datetime.now().isoformat()
        db.execute("UPDATE orders SET status='failed', error_message=?, updated_at=? WHERE id=?",
                   (str(e), now, order_id))
        db.commit()
        return jsonify({"success": False, "error": str(e)})


@app.route("/api/orders/<order_id>/stop", methods=["POST"])
def api_stop_order(order_id):
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404
    now = datetime.now().isoformat()
    container_name = (row["container_name"] or "").strip() or f"nxt_{row['sample_name']}_{order_id[:14]}"
    subprocess.run(["docker", "stop", container_name], capture_output=True, timeout=30)
    _archive_and_remove_container(order_id, row["sample_name"], container_name)
    _cleanup_nf_lock(order_id)
    db.execute("UPDATE orders SET status='cancelled', updated_at=? WHERE id=?", (now, order_id))
    db.commit()
    return jsonify({"success": True})


@app.route("/api/orders/<order_id>/rerun", methods=["POST"])
def api_rerun_order(order_id):
    """Rerun with Nextflow resume — leverages cached results."""
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404
    order = dict_from_row(row)
    try:
        cid = start_analysis(
            order,
            force=False,
            resume=True,
            started_by_user_id=session.get("user_id") or "",
            queue_if_busy=True,
            launch_mode="resume",
        )
        if cid is None:
            return jsonify({
                "success": True,
                "queued": True,
                "message": "실행 슬롯이 모두 사용 중이어서 대기열에 등록했습니다.",
            })
        return jsonify({"success": True, "queued": False, "container_id": cid})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


@app.route("/api/orders/<order_id>/force", methods=["POST"])
def api_force_order(order_id):
    """Force run from the beginning — wipe work dir and results."""
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404
    order = dict_from_row(row)
    if (order.get("reuse_work_order_id") or "").strip():
        return jsonify({
            "success": False,
            "error": "완료 오더 work 재사용(Longitudinal) 모드에서는 강제 재실행을 사용할 수 없습니다. 재실행(Rerun)으로 이어서 실행하세요.",
        }), 400
    try:
        cid = start_analysis(
            order,
            force=True,
            resume=False,
            started_by_user_id=session.get("user_id") or "",
            queue_if_busy=True,
            launch_mode="force",
        )
        if cid is None:
            return jsonify({
                "success": True,
                "queued": True,
                "message": "실행 슬롯이 모두 사용 중이어서 대기열에 등록했습니다. 자리가 나면 처음부터 실행합니다.",
            })
        return jsonify({"success": True, "queued": False, "container_id": cid})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


@app.route("/api/orders/<order_id>/rerun_qc", methods=["POST"])
def api_rerun_qc(order_id):
    """Re-run QC_REPORT only using existing BAM files and (optionally updated) BED settings.

    Finds the published deduped BAM in results/<order_id>/<sample>/output/bam/
    (or legacy results/<sample>/) and launches Nextflow with --qc_only mode.
    Variant calls are NOT repeated.
    Returns 409 if no BAM is found (user must do a full force-rerun instead).
    """
    _require_auth()
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404
    order = dict_from_row(row)

    sample = order["sample_name"]
    ref    = order.get("reference") or "hg38"

    # Locate existing deduped BAM (clipped_sorted = UMI deduped final BAM)
    bam_candidates = _glob_in_order_results(order, os.path.join("output", "bam", "*_clipped_sorted.bam"))
    if not bam_candidates:
        return jsonify({
            "success": False,
            "error": f"기존 BAM 파일을 찾을 수 없습니다 (results/.../{sample}/output/bam/). 처음부터 재실행하세요.",
        }), 409

    deduped_bam = bam_candidates[0]
    container_bam = _host_to_work_nxt(deduped_bam)

    extra_nf = ["--qc_only", "true", "--qc_deduped_bam", container_bam]
    aligned_candidates = _glob_in_order_results(order, os.path.join("output", "bam", "*_aligned_sorted.bam"))
    if not aligned_candidates:
        aligned_candidates = glob.glob(
            os.path.join(BASE_DIR, "work", order_id, "**", f"{sample}_aligned_sorted.bam"),
            recursive=True,
        )
    if aligned_candidates:
        extra_nf += ["--qc_aligned_bam", _host_to_work_nxt(aligned_candidates[0])]

    try:
        cid = start_analysis(
            order,
            force=False,
            resume=False,
            started_by_user_id=session.get("user_id") or "",
            extra_nf_params=extra_nf,
        )
        return jsonify({
            "success": True,
            "container_id": cid,
            "bam": deduped_bam,
            "aligned_bam_present": bool(aligned_candidates),
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


@app.route("/api/orders/<order_id>/check_bam", methods=["GET"])
def api_check_bam(order_id):
    """Check whether a published BAM exists for this order (used by UI to decide rerun options)."""
    _require_auth()
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"exists": False}), 404
    order = dict_from_row(row)
    bam_candidates = _glob_in_order_results(order, os.path.join("output", "bam", "*_clipped_sorted.bam"))
    return jsonify({"exists": bool(bam_candidates),
                    "bam": bam_candidates[0] if bam_candidates else None})


@app.route("/api/orders/<order_id>/report_status", methods=["POST"])
def api_report_status(order_id):
    """External-integration endpoint: let an external CLI/program update an order's status.

    This allows a fully external Nextflow run (not managed by this Web UI's Docker control)
    to feed its lifecycle back into the order DB so that results are visible in the UI.

    Allowed transitions:
      registered → running   (analysis just started externally)
      running    → completed (analysis finished successfully)
      running    → failed    (analysis finished with error)
      registered → completed (shortcut: external run already done before this call)
      registered → failed

    Body (JSON):
      status        required  "running" | "completed" | "failed"
      error_message optional  error text when status="failed"
      nf_work_dir   optional  absolute host path to Nextflow work/ dir
      container_name optional container name for log lookup (if any)

    Returns { "success": true } on success.
    """
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404

    data = request.json or {}
    new_status = (data.get("status") or "").strip().lower()
    if new_status not in ("running", "completed", "failed"):
        return jsonify({"success": False, "error": "status must be 'running', 'completed', or 'failed'"}), 400

    current_status = row["status"]
    allowed_from = {
        "running":   ("registered",),
        "completed": ("registered", "running"),
        "failed":    ("registered", "running"),
    }
    if current_status not in allowed_from[new_status]:
        return jsonify({
            "success": False,
            "error": f"Cannot transition from '{current_status}' to '{new_status}'",
        }), 400

    now = datetime.now().isoformat()
    sets = ["status=?", "updated_at=?"]
    params = [new_status, now]

    if new_status == "running":
        sets.append("error_message=''")
    if new_status == "completed":
        sets.extend(["completed_at=?", "error_message=''"])
        params.append(now)
    if new_status == "failed":
        err = (data.get("error_message") or "").strip()
        sets.append("error_message=?")
        params.append(err)

    if "nf_work_dir" in data and data["nf_work_dir"]:
        sets.append("nf_work_dir=?")
        params.append(str(data["nf_work_dir"]))
    if "container_name" in data and data["container_name"]:
        sets.append("container_name=?")
        params.append(str(data["container_name"]))

    params.append(order_id)
    db.execute(f"UPDATE orders SET {', '.join(sets)} WHERE id=?", params)
    if new_status == "completed":
        _archive_order_bams(db, order_id, row["sample_name"])
    db.commit()
    return jsonify({"success": True, "order_id": order_id, "status": new_status})


@app.route("/api/orders/<order_id>/reannotate", methods=["POST"])
def api_reannotate(order_id):
    """Re-run SnpEff → SnpSift → VariantsToTable using the published *_vardict.vcf.
    Works regardless of delete_intermediate setting — only published VCF is needed.
    """
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404
    order = dict_from_row(row)

    if order.get("status") == "running":
        return jsonify({"success": False, "error": "분석이 진행 중입니다. 완료 후 시도하세요."}), 400

    sample = order["sample_name"]

    # Find published VarDict VCF
    vcf_candidates = _glob_in_order_results(order, os.path.join("**", f"{sample}_vardict.vcf"))
    if not vcf_candidates:
        return jsonify({"success": False, "error": f"Published VarDict VCF를 찾을 수 없습니다: {sample}_vardict.vcf"}), 404

    vcf_host = vcf_candidates[0]
    vcf_container = _host_to_work_nxt(vcf_host)

    try:
        start_analysis(
            order,
            force=False,
            resume=False,
            started_by_user_id=session.get("user_id") or "",
            extra_nf_params=["--reannotate_vcf", vcf_container],
        )
        return jsonify({"success": True, "message": "Reannotation을 시작했습니다. SnpEff → SnpSift → VariantsToTable만 재실행합니다."})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/orders/<order_id>/delete", methods=["DELETE"])
def api_delete_order(order_id):
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404
    try:
        db.execute("BEGIN IMMEDIATE")
        _remove_order(db, dict_from_row(row))
        db.commit()
    except Exception as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 500
    return jsonify({"success": True})


# ---------------------------------------------------------------------------
# Routes — Logs
# ---------------------------------------------------------------------------
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\r")


def _clean_nf_log(raw: str) -> str:
    """Strip ANSI escapes and collapse repeated Nextflow progress blocks."""
    text = _ANSI_RE.sub("", raw)
    lines = text.split("\n")

    messages = []
    progress = {}
    last_executor_line = ""

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("executor >"):
            last_executor_line = stripped
            continue
        if stripped.startswith("[") and ("|" in stripped) and ("of" in stripped or "cached" in stripped):
            key = stripped.split("]")[0] + "]"
            progress[key] = stripped
            continue
        if stripped.startswith("Plus ") and "more processes waiting" in stripped:
            progress["__plus__"] = stripped
            continue
        messages.append(line)

    result_lines = []
    for line in messages:
        result_lines.append(line)

    if progress:
        result_lines.append("")
        if last_executor_line:
            result_lines.append(last_executor_line)
        for key in sorted(progress.keys()):
            if key != "__plus__":
                result_lines.append(progress[key])
        if "__plus__" in progress:
            result_lines.append(progress["__plus__"])

    return "\n".join(result_lines)


@app.route("/api/orders/<order_id>/logs")
def api_order_logs(order_id):
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404

    order_snapshot = format_order_snapshot(row)
    owner_user_id = (row["created_by_user_id"] or "").strip()
    created_by = owner_user_id or "-"
    analysis_by = (row["analysis_by_user_id"] or "").strip() or "-"

    sample = row["sample_name"]
    tail = int(request.args.get("tail", "500"))

    # Use stored container_name; fall back to computed name
    container_name = (row["container_name"] or "").strip() \
        or f"nxt_{sample}_{order_id[:14]}"
    raw = ""
    try:
        r = subprocess.run(
            ["docker", "logs", "--tail", str(tail), container_name],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode == 0 and (r.stdout or r.stderr):
            raw = r.stdout + r.stderr
    except Exception:
        pass

    if not raw:
        log_candidates = [
            os.path.join(LOG_DIR, f"{sample}_{order_id}_nf.log"),
            os.path.join(LOG_DIR, f"{sample}.log"),
        ]
        for lf in log_candidates:
            if os.path.isfile(lf):
                try:
                    with open(lf, "r", errors="replace") as f:
                        raw = f.read()
                except Exception:
                    pass
                break

    log_text = "No logs available yet."
    if raw:
        log_text = _clean_nf_log(raw)

    return jsonify({
        "success": True,
        "order_snapshot": order_snapshot,
        "created_by_user_id": created_by,
        "owner_user_id": owner_user_id,
        "case_id": (row["case_id"] or "").strip(),
        "analysis_by_user_id": analysis_by,
        "logs": log_text,
    })


# ---------------------------------------------------------------------------
# Routes — Files
# ---------------------------------------------------------------------------
@app.route("/api/fastq_files")
def api_fastq_files():
    return jsonify(browse_fastq(request.args.get("path", "")))


@app.route("/api/bed_files")
def api_bed_files():
    all_files = request.args.get("all", "false").lower() == "true"
    return jsonify(browse_bed(request.args.get("path", ""), all_files=all_files))


@app.route("/api/host_directories")
def api_host_directories():
    if not is_admin_user(session.get("user_id")):
        return jsonify({"error": "관리자만 데이터 경로를 변경할 수 있습니다."}), 403
    kind = str(request.args.get("kind") or "").strip().lower()
    env = read_env_file()
    configured_paths = {
        "fastq": env.get("FASTQ_HOST_DIR") or FASTQ_HOST_DIR,
        "bed": env.get("BED_HOST_DIR") or BED_HOST_DIR,
        "bam": env.get("BAM_BACKUP_HOST_DIR") or BAM_BACKUP_HOST_DIR,
    }
    if kind not in configured_paths:
        return jsonify({"error": "지원하지 않는 디렉토리 종류입니다."}), 400
    browser_host_root = (
        env.get("HOST_BROWSER_ROOT") or HOST_BROWSER_ROOT
        or os.path.dirname(HOST_DIR)
    )
    requested_path = request.args.get("path")
    if requested_path is None:
        configured = str(configured_paths[kind] or "").strip()
        try:
            if configured and os.path.commonpath(
                (os.path.normpath(browser_host_root), os.path.normpath(configured))
            ) == os.path.normpath(browser_host_root):
                requested_path = os.path.relpath(configured, browser_host_root)
            else:
                requested_path = ""
        except ValueError:
            requested_path = ""
    try:
        return jsonify(browse_host_directory(
            HOST_BROWSER_DIR, browser_host_root, requested_path,
        ))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/results_image/<path:rel_path>")
def api_results_image(rel_path):
    """Serve result image files (e.g. expression plots) by relative path under RESULTS_DIR."""
    _require_auth()
    # Prevent directory traversal
    safe_path = os.path.normpath(os.path.join(RESULTS_DIR, rel_path))
    if not safe_path.startswith(os.path.normpath(RESULTS_DIR)):
        return jsonify({"error": "forbidden"}), 403
    if not os.path.isfile(safe_path):
        return jsonify({"error": "not found"}), 404
    mime = "image/png"
    if safe_path.endswith(".jpg") or safe_path.endswith(".jpeg"):
        mime = "image/jpeg"
    elif safe_path.endswith(".svg"):
        mime = "image/svg+xml"
    elif safe_path.endswith(".html"):
        mime = "text/html"
    return send_file(safe_path, mimetype=mime)


def _download_file_for_order(order, file_type):
    """Resolve a downloadable artifact for an order. Returns (filepath|None, flask_response|None)."""
    sample_name = order["sample_name"]
    order_id = order["id"]
    root = _order_results_root(order)
    fp = ""

    if file_type == "vcf":
        hits = _glob_in_order_results(order, os.path.join("**", f"{sample_name}*.vcf"))
        fp = hits[0] if hits else ""
    elif file_type == "txt":
        hits = _glob_in_order_results(order, os.path.join("**", f"{sample_name}*annotated*.txt"))
        fp = hits[0] if hits else ""
    elif file_type == "log":
        preferred = os.path.join(LOG_DIR, f"{sample_name}_{order_id}_nf.log")
        if os.path.isfile(preferred):
            fp = preferred
        else:
            candidates = glob.glob(os.path.join(LOG_DIR, f"{sample_name}_*_nf.log"))
            fp = candidates[0] if candidates else ""
    elif file_type == "counts":
        if root:
            p = os.path.join(root, "featureCounts", f"{sample_name}_counts.txt")
            fp = p if os.path.isfile(p) else ""
    elif file_type == "expression":
        if root:
            p = os.path.join(root, "expression_plots", f"{sample_name}_expression_summary.tsv")
            fp = p if os.path.isfile(p) else ""
    elif file_type == "multiqc":
        # Per-order outdir first, then legacy top-level MultiQC
        candidates = []
        if order_id:
            candidates.extend(glob.glob(os.path.join(RESULTS_DIR, order_id, "MultiQC", "multiqc_report.html")))
        if root:
            candidates.extend(glob.glob(os.path.join(root, "..", "MultiQC", "multiqc_report.html")))
        candidates.extend(glob.glob(os.path.join(RESULTS_DIR, "MultiQC", "multiqc_report.html")))
        fp = next((c for c in candidates if os.path.isfile(c)), "")
    elif file_type == "rna_qc_json":
        if root:
            p = os.path.join(root, "QC_report", f"{sample_name}_rna_qc.json")
            fp = p if os.path.isfile(p) else ""
    elif file_type == "fusion":
        if root:
            fusion_dir = os.path.join(root, "star_fusion")
            for pat in [
                f"{sample_name}_star-fusion.fusion_predictions.abridged.coding_effect.tsv",
                f"{sample_name}_star-fusion.fusion_predictions.abridged.tsv",
            ]:
                candidate = os.path.join(fusion_dir, pat)
                if os.path.isfile(candidate):
                    fp = candidate
                    break
    elif file_type == "expression_xlsx":
        import io
        tsv = ""
        if root:
            p = os.path.join(root, "expression_plots", f"{sample_name}_expression_summary.tsv")
            if os.path.isfile(p):
                tsv = p
        if not tsv:
            return None, (jsonify({"error": "Expression file not found"}), 404)
        import pandas as pd
        df = pd.read_csv(tsv, sep="\t")
        df = df[df["count"] > 0].copy()
        df.sort_values("TPM", ascending=False, inplace=True)
        col_map = {"gene_id": "Gene ID", "gene_symbol": "Gene Symbol",
                   "length": "Length (bp)", "count": "Raw Count",
                   "CPM": "CPM", "TPM": "TPM", "log2CPM": "log2(CPM+1)"}
        df.rename(columns={k: v for k, v in col_map.items() if k in df.columns}, inplace=True)
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="Expression")
            ws = writer.sheets["Expression"]
            for col in ws.columns:
                max_len = max((len(str(cell.value or "")) for cell in col), default=10)
                ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 40)
        buf.seek(0)
        resp = make_response(buf.read())
        resp.headers["Content-Type"] = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        resp.headers["Content-Disposition"] = f'attachment; filename="{sample_name}_expression.xlsx"'
        return None, resp
    else:
        return None, (jsonify({"error": "Invalid file type"}), 400)

    if fp and os.path.isfile(fp):
        return fp, None
    return None, (jsonify({"error": "File not found"}), 404)


@app.route("/api/orders/<order_id>/download/<file_type>")
def api_order_download(order_id, file_type):
    """Download order-scoped result artifacts (preferred over sample-only download)."""
    try:
        db = get_db()
        row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        if not row:
            return jsonify({"error": "Order not found"}), 404
        order = dict_from_row(row)
        fp, special = _download_file_for_order(order, file_type)
        if special is not None:
            if isinstance(special, tuple):
                return special
            return special
        return send_file(fp, as_attachment=True)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/download/<sample_name>/<file_type>")
def api_download(sample_name, file_type):
    """Legacy sample-keyed download (ambiguous when multiple orders share a sample).

    Resolves the newest results root for the sample. Prefer
    /api/orders/<order_id>/download/<file_type>.
    """
    try:
        # Prefer a DB order with this sample (newest completed/running)
        db = get_db()
        row = db.execute(
            "SELECT * FROM orders WHERE sample_name=? ORDER BY updated_at DESC LIMIT 1",
            (sample_name,),
        ).fetchone()
        if row:
            fp, special = _download_file_for_order(dict_from_row(row), file_type)
            if special is not None:
                if isinstance(special, tuple):
                    return special
                return special
            if fp:
                return send_file(fp, as_attachment=True)

        # Fallback: scan disk without an order row
        if file_type == "vcf":
            hits = _glob_under_sample_results(sample_name, os.path.join("**", f"{sample_name}*.vcf"))
            fp = hits[0] if hits else ""
        elif file_type == "txt":
            hits = _glob_under_sample_results(sample_name, os.path.join("**", f"{sample_name}*annotated*.txt"))
            fp = hits[0] if hits else ""
        elif file_type == "log":
            candidates = glob.glob(os.path.join(LOG_DIR, f"{sample_name}_*_nf.log"))
            fp = candidates[0] if candidates else ""
        else:
            hits = _glob_under_sample_results(sample_name, os.path.join("**", "*"))
            fp = ""
            # limited fallbacks for RNA
            if file_type == "expression":
                hits = _glob_under_sample_results(
                    sample_name, os.path.join("expression_plots", f"{sample_name}_expression_summary.tsv")
                )
                fp = hits[0] if hits else ""
            elif file_type == "counts":
                hits = _glob_under_sample_results(
                    sample_name, os.path.join("featureCounts", f"{sample_name}_counts.txt")
                )
                fp = hits[0] if hits else ""
            else:
                return jsonify({"error": "File not found"}), 404
        if fp and os.path.isfile(fp):
            return send_file(fp, as_attachment=True)
        return jsonify({"error": "File not found"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _qc_detail_payload(order):
    directory = _qc_detail_dir(order)
    state = _qc_detail_state(order)
    report = None
    log_text = ""
    if directory:
        report_path = os.path.join(directory, "dbg_qc.json")
        log_path = os.path.join(directory, "qc_detail.log")
        if state["status"] == "completed" and os.path.isfile(report_path):
            try:
                with open(report_path, encoding="utf-8") as handle:
                    report = json.load(handle)
            except (OSError, json.JSONDecodeError):
                report = None
        if os.path.isfile(log_path):
            with open(log_path, encoding="utf-8", errors="replace") as handle:
                lines = handle.readlines()
            log_text = "".join(lines[-80:])
    return {
        "success": True,
        "status": state["status"],
        "progress": state["progress"],
        "message": state["message"],
        "log": log_text,
        "report": report,
    }


@app.route("/api/orders/<order_id>/qc_detail")
def api_qc_detail(order_id):
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404
    return jsonify(_qc_detail_payload(dict_from_row(row)))


@app.route("/api/orders/<order_id>/qc_detail/start", methods=["POST"])
def api_qc_detail_start(order_id):
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404
    order = dict_from_row(row)
    if (order.get("panel_type") or "exome") == "rna":
        return jsonify({"success": False, "error": "RNA 오더는 QC Detail을 지원하지 않습니다."}), 400
    root = _order_results_root(order)
    if not root or not os.path.isdir(root):
        return jsonify({"success": False, "error": "분석 결과 폴더가 없습니다."}), 400
    name = _qc_detail_container(order_id)
    running = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Running}}", name],
        capture_output=True, text=True, timeout=15,
    )
    if running.stdout.strip() == "true":
        return jsonify({"success": True, "already_running": True, "message": "QC Detail이 이미 실행 중입니다."})
    try:
        snapshot = json.loads(order.get("preset_snapshot") or "{}")
        if not isinstance(snapshot, dict):
            snapshot = {}
    except (TypeError, json.JSONDecodeError):
        snapshot = {}
    try:
        subsample = json.loads(order.get("subsample_info") or "{}")
        if not isinstance(subsample, dict):
            subsample = {}
    except (TypeError, json.JSONDecodeError):
        subsample = {}
    ref = order.get("reference") or "hg38"
    fasta = _GENOME_FASTA.get(ref)
    if not fasta or not os.path.isfile(fasta):
        return jsonify({"success": False, "error": f"Reference FASTA를 찾을 수 없습니다: {ref}"}), 400
    genome = "/work_nxt_data/" + os.path.relpath(fasta, DATA_DIR)
    r1 = str(order.get("r1_fastq") or "").strip()
    r2 = str(order.get("r2_fastq") or "").strip()
    if not r1 or not r2:
        return jsonify({"success": False, "error": "FASTQ 경로가 없습니다."}), 400
    use_umi = str(order.get("use_umi") or "").strip().upper()
    if use_umi in ("Y", "N"):
        umi_on = use_umi == "Y"
    else:
        umi_on = bool(snapshot.get("use_umi", True))
    structure = str(snapshot.get("umi_read_structure") or "3M3S+T 3M3S+T")
    cpus, _, _ = get_resource_limits()
    directory = os.path.join(root, "qc_detail")
    os.makedirs(directory, exist_ok=True)
    rel_out = os.path.relpath(directory, BASE_DIR)
    job = {
        "out_dir": "/work_nxt/" + rel_out.replace(os.sep, "/"),
        "r1": "/work_nxt_fastq_source/" + r1.lstrip("/"),
        "r2": "/work_nxt_fastq_source/" + r2.lstrip("/"),
        "genome": genome,
        "bed": ("/work_nxt_bed/" + order["bed_file"]) if order.get("bed_file") else "",
        "threads": max(2, min(16, (cpus or 4) // 2)),
        "subsample": bool(subsample.get("enabled")),
        "seqtk_seed": subsample.get("seed") or snapshot.get("seqtk_seed") or "12345",
        "seqtk_sample_size": subsample.get("target_reads") or snapshot.get("seqtk_sample_size") or "40000000",
        "umi_trim": _import_qc_detail_trim(structure) if umi_on else 0,
        "fastp_options": snapshot.get("fastp_options") or "-g -W 5 -q 20 -u 40 -x -3 -l 75 -c",
        "stored_fastp": "/work_nxt/" + os.path.relpath(
            os.path.join(root, "trimming", "fastp.json"), BASE_DIR
        ).replace(os.sep, "/"),
    }
    with open(os.path.join(directory, "job.json"), "w", encoding="utf-8") as handle:
        json.dump(job, handle, ensure_ascii=False, indent=2)
    with open(os.path.join(directory, "status.json"), "w", encoding="utf-8") as handle:
        json.dump({"status": "running", "progress": 0, "message": "QC Detail 시작"}, handle)
    host_root = HOST_DIR
    fastq_host_dir = FASTQ_HOST_DIR or os.path.join(host_root, "fastq")
    data_host_dir = os.environ.get("DATA_HOST_DIR", "") or os.path.join(host_root, "data")
    bed_host_dir = BED_HOST_DIR or os.path.join(data_host_dir, "bed")
    uid = subprocess.run(["id", "-u"], capture_output=True, text=True).stdout.strip() or "0"
    gid = subprocess.run(["id", "-g"], capture_output=True, text=True).stdout.strip() or "0"
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=20)
    started = subprocess.run(
        ["docker", "run", "-d", "--name", name, "--user", f"{uid}:{gid}",
         "-v", f"{host_root}:/work_nxt",
         "-v", f"{fastq_host_dir}:/work_nxt_fastq_source:ro",
         "-v", f"{data_host_dir}:/work_nxt_data:ro",
         "-v", f"{bed_host_dir}:/work_nxt_bed:ro",
         ANALYSIS_IMAGE, "python3", "/work_nxt/bin/qc_detail.py",
         job["out_dir"] + "/job.json"],
        capture_output=True, text=True, timeout=60,
    )
    if started.returncode != 0:
        detail = (started.stderr or started.stdout or "").strip()
        with open(os.path.join(directory, "status.json"), "w", encoding="utf-8") as handle:
            json.dump({"status": "failed", "progress": 0, "message": detail[:400]}, handle)
        return jsonify({"success": False, "error": detail or "QC Detail 컨테이너를 시작하지 못했습니다."}), 500
    return jsonify({"success": True, "message": "QC Detail 계산을 시작했습니다."})


def _import_qc_detail_trim(structure):
    import sys
    sys_path = os.path.join(BASE_DIR, "bin")
    if sys_path not in sys.path:
        sys.path.insert(0, sys_path)
    import qc_detail
    return qc_detail.parse_umi_trim(structure)


@app.route("/api/orders/<order_id>/qc_detail/stop", methods=["POST"])
def api_qc_detail_stop(order_id):
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404
    order = dict_from_row(row)
    name = _qc_detail_container(order_id)
    subprocess.run(["docker", "kill", name], capture_output=True, timeout=20)
    directory = _qc_detail_dir(order)
    if directory:
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "status.json"), "w", encoding="utf-8") as handle:
            json.dump({"status": "cancelled", "progress": 0, "message": "QC Detail 중지"}, handle)
    return jsonify({"success": True})


def _qc_source_manifest(qc_dir, sample):
    """Read which BAM this QC run actually measured.

    mode final_bam_only means the first-pass BAM was missing, so the aligned
    metric files were left as they were.
    """
    path = os.path.join(qc_dir or "", f"{sample}_qc_source.json")
    if not qc_dir or not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _pct_bases_around_median(per_base_path, median, territory):
    """White Paper coverage bins from a CollectHsMetrics per-base file."""
    try:
        median = float(median)
        territory = float(territory)
    except (TypeError, ValueError):
        return None
    if median <= 0 or territory <= 0 or not os.path.isfile(per_base_path):
        return None
    low_2, high_2 = median / 2.0, median * 2.0
    low_10, high_10 = median / 10.0, median * 10.0
    floor = 0.2 * median
    in_2 = in_10 = above = 0
    with open(per_base_path, "r", errors="replace") as handle:
        for line in handle:
            if not line or line.startswith("chrom"):
                continue
            parts = line.split("\t")
            if len(parts) < 4:
                continue
            try:
                coverage = float(parts[3])
            except ValueError:
                continue
            if low_2 <= coverage <= high_2:
                in_2 += 1
            if low_10 <= coverage <= high_10:
                in_10 += 1
            if coverage >= floor:
                above += 1
    return {
        "pct_bases_2fold": round(in_2 / territory * 100.0, 2),
        "pct_bases_10fold": round(in_10 / territory * 100.0, 2),
        "pct_bases_gt_0_2_median": round(above / territory * 100.0, 2),
    }


def _ontarget_summary_counts(result, qc_source):
    """Headline on-target counts and the read total they must be divided by.

    After a final-BAM-only refresh the aligned CountReads still belong to the
    previous BED. The headline uses the recomputed final-BAM counts instead.
    """
    if (qc_source or {}).get("mode") == "final_bam_only":
        capture = result.get("ontarget_umi_deduped_capture")
        if capture is None:
            capture = result.get("ontarget_umi_deduped")
        primary = result.get("ontarget_umi_deduped_primary")
        total = (result.get("alignment_umi_deduped") or {}).get("total_reads") or 0
        return capture, primary, total, "umi_deduped"
    capture = result.get("ontarget_aligned_capture")
    if capture is None:
        capture = result.get("ontarget_aligned")
    primary = result.get("ontarget_aligned_primary")
    total = (result.get("alignment_aligned") or {}).get("total_reads") or 0
    return capture, primary, total, "aligned"


@app.route("/api/orders/<order_id>/qc_data")
def api_qc_data(order_id):
    """Collect all QC metrics for the given order."""
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"error": "Order not found"}), 404
    order = dict_from_row(row)
    sample = order["sample_name"]
    root = _order_results_root(order) or ""

    qc_dir = os.path.join(root, "QC_report") if root else ""
    trim_dir = os.path.join(root, "trimming") if root else ""

    def _parse_picard(filepath):
        """Parse a Picard-style metrics file: return list of dicts (one per data row)."""
        if not os.path.isfile(filepath):
            return None
        rows = []
        header = None
        in_metrics = False
        with open(filepath, "r", errors="replace") as fh:
            for line in fh:
                line = line.rstrip("\n")
                if line.startswith("## METRICS CLASS"):
                    in_metrics = True
                    continue
                if line.startswith("## HISTOGRAM"):
                    break
                if in_metrics:
                    if header is None:
                        header = line.split("\t")
                    elif line.strip():
                        vals = line.split("\t")
                        rows.append(dict(zip(header, vals)))
                    else:
                        break
        return rows if rows else None

    def _read_count(filepath):
        if not os.path.isfile(filepath):
            return None
        with open(filepath, "r") as fh:
            text = fh.read().strip()
        for line in text.split("\n"):
            line = line.strip()
            if not line:
                continue
            if line.startswith("Tool returned:"):
                val = line.split(":", 1)[1].strip()
                if val:
                    try:
                        return int(val)
                    except ValueError:
                        continue
            else:
                try:
                    return int(line)
                except ValueError:
                    continue
        return None

    result = {
        "success": True,
        "order_id": order_id,
        "sample_name": sample,
        "order_name": order.get("order_name", ""),
    }

    # Downsample provenance plus current original FASTQ sizes. Historical
    # orders without stored provenance are explicitly reported as unknown.
    result["subsample_info"] = _order_subsample_info(order)

    # 1. fastp
    fastp_path = os.path.join(trim_dir, "fastp.json")
    if os.path.isfile(fastp_path):
        try:
            with open(fastp_path, "r") as fh:
                fj = json.load(fh)
            s_before = fj.get("summary", {}).get("before_filtering", {})
            s_after = fj.get("summary", {}).get("after_filtering", {})
            result["fastp"] = {
                "before_total_reads": s_before.get("total_reads", 0),
                "before_total_bases": s_before.get("total_bases", 0),
                "before_q20_rate": s_before.get("q20_rate", 0),
                "before_q30_rate": s_before.get("q30_rate", 0),
                "before_gc_content": s_before.get("gc_content", 0),
                "after_total_reads": s_after.get("total_reads", 0),
                "after_total_bases": s_after.get("total_bases", 0),
                "after_q20_rate": s_after.get("q20_rate", 0),
                "after_q30_rate": s_after.get("q30_rate", 0),
                "after_gc_content": s_after.get("gc_content", 0),
                "after_read1_mean_length": s_after.get("read1_mean_length", 0),
                "after_read2_mean_length": s_after.get("read2_mean_length", 0),
            }
            fc = fj.get("filtering_result", {})
            if fc:
                result["fastp"]["passed_filter_reads"] = fc.get("passed_filter_reads", 0)
                result["fastp"]["low_quality_reads"] = fc.get("low_quality_reads", 0)
                result["fastp"]["too_short_reads"] = fc.get("too_short_reads", 0)
                result["fastp"]["adapter_trimmed_reads"] = fj.get("adapter_cutting", {}).get("adapter_trimmed_reads", 0)
        except Exception:
            pass

    # FastQC runs on the original FASTQs before optional seqtk downsampling.
    # Compare those exact input counts with fastp's post-downsampling input.
    original_qc = _original_fastqc_stats(root)
    if original_qc:
        result["original_fastq_qc"] = original_qc
        sub_info = result["subsample_info"]
        processed_reads = int((result.get("fastp") or {}).get("before_total_reads") or 0)
        processed_bases = int((result.get("fastp") or {}).get("before_total_bases") or 0)
        original_reads = int(original_qc.get("total_reads") or 0)
        original_bases = int(original_qc.get("total_bases") or 0)
        if processed_reads > 0:
            sub_info["processed_reads"] = processed_reads
        if processed_bases > 0:
            sub_info["processed_bases"] = processed_bases
            sub_info["processed_throughput_mb"] = round(processed_bases / 1e6, 1)
        if sub_info.get("enabled") is True and original_reads > 0 and processed_reads > 0:
            retained_pct = min(100.0, processed_reads / original_reads * 100.0)
            sub_info["retained_pct"] = round(retained_pct, 2)
            sub_info["reduced_pct"] = round(max(0.0, 100.0 - retained_pct), 2)
        elif sub_info.get("enabled") is False:
            sub_info["retained_pct"] = 100.0
            sub_info["reduced_pct"] = 0.0
        if original_bases > 0:
            sub_info["original_throughput_mb"] = round(original_bases / 1e6, 1)

    # 2. Alignment summary (umi_deduped and aligned)
    for label in ["umi_deduped", "aligned"]:
        fp = os.path.join(qc_dir, f"{sample}_alignment_metrics_{label}.txt")
        rows = _parse_picard(fp)
        if rows:
            pair_row = next((r for r in rows if r.get("CATEGORY") == "PAIR"), rows[-1])
            result[f"alignment_{label}"] = {
                "total_reads": pair_row.get("TOTAL_READS", ""),
                "pf_reads_aligned": pair_row.get("PF_READS_ALIGNED", ""),
                "pct_pf_reads_aligned": pair_row.get("PCT_PF_READS_ALIGNED", ""),
                "pf_mismatch_rate": pair_row.get("PF_MISMATCH_RATE", ""),
                "pct_chimeras": pair_row.get("PCT_CHIMERAS", ""),
                "pct_adapter": pair_row.get("PCT_ADAPTER", ""),
                "mean_read_length": pair_row.get("MEAN_READ_LENGTH", ""),
                "pct_reads_aligned_in_pairs": pair_row.get("PCT_READS_ALIGNED_IN_PAIRS", ""),
                "strand_balance": pair_row.get("STRAND_BALANCE", ""),
            }

    # 3. Insert size
    for label in ["umi_deduped", "aligned"]:
        fp = os.path.join(qc_dir, f"{sample}_insert_size_metrics_{label}.txt")
        rows = _parse_picard(fp)
        if rows:
            r0 = rows[0]
            result[f"insert_size_{label}"] = {
                "median_insert_size": r0.get("MEDIAN_INSERT_SIZE", ""),
                "mean_insert_size": r0.get("MEAN_INSERT_SIZE", ""),
                "standard_deviation": r0.get("STANDARD_DEVIATION", ""),
                "min_insert_size": r0.get("MIN_INSERT_SIZE", ""),
                "max_insert_size": r0.get("MAX_INSERT_SIZE", ""),
                "mode_insert_size": r0.get("MODE_INSERT_SIZE", ""),
                "read_pairs": r0.get("READ_PAIRS", ""),
            }

    # 4. MarkDuplicates
    fp = os.path.join(qc_dir, f"{sample}_markduplicates_metrics_gatk.txt")
    rows = _parse_picard(fp)
    if rows:
        r0 = rows[0]
        result["duplicates"] = {
            "read_pairs_examined": r0.get("READ_PAIRS_EXAMINED", ""),
            "read_pair_duplicates": r0.get("READ_PAIR_DUPLICATES", ""),
            "read_pair_optical_duplicates": r0.get("READ_PAIR_OPTICAL_DUPLICATES", ""),
            "unpaired_reads_examined": r0.get("UNPAIRED_READS_EXAMINED", ""),
            "percent_duplication": r0.get("PERCENT_DUPLICATION", ""),
            "estimated_library_size": r0.get("ESTIMATED_LIBRARY_SIZE", ""),
        }

    # 5. On-target reads — two BED regions: capture (experiment success) and primary (analytical)
    for bed_region in ["capture", "primary"]:
        for bam_label in ["umi_deduped", "aligned"]:
            fp = os.path.join(qc_dir, f"{sample}_ontarget_reads_{bam_label}_{bed_region}.txt")
            # Backwards-compat: fall back to old filename (no bed_region suffix) for capture
            if not os.path.isfile(fp) and bed_region == "capture":
                fp = os.path.join(qc_dir, f"{sample}_ontarget_reads_{bam_label}.txt")
            count = _read_count(fp)
            if count is not None:
                result[f"ontarget_{bam_label}_{bed_region}"] = count
        # Keep legacy keys so older result directories still work
    # Legacy fallback: populate old keys if new ones not found
    for label in ["umi_deduped", "aligned"]:
        if f"ontarget_{label}_capture" in result and f"ontarget_{label}" not in result:
            result[f"ontarget_{label}"] = result[f"ontarget_{label}_capture"]

    # 6. HS metrics
    for label in ["umi_deduped", "aligned"]:
        fp = os.path.join(qc_dir, f"{sample}_hs_metrics_{label}.txt")
        rows = _parse_picard(fp)
        if rows:
            r0 = rows[0]
            result[f"hs_metrics_{label}"] = {
                "mean_target_coverage": r0.get("MEAN_TARGET_COVERAGE", ""),
                "median_target_coverage": r0.get("MEDIAN_TARGET_COVERAGE", ""),
                "max_target_coverage": r0.get("MAX_TARGET_COVERAGE", ""),
                "pct_selected_bases": r0.get("PCT_SELECTED_BASES", ""),
                "fold_enrichment": r0.get("FOLD_ENRICHMENT", ""),
                "zero_cvg_targets_pct": r0.get("ZERO_CVG_TARGETS_PCT", ""),
                "fold_80_base_penalty": r0.get("FOLD_80_BASE_PENALTY", ""),
                "pct_target_bases_1x": r0.get("PCT_TARGET_BASES_1X", ""),
                "pct_target_bases_10x": r0.get("PCT_TARGET_BASES_10X", ""),
                "pct_target_bases_20x": r0.get("PCT_TARGET_BASES_20X", ""),
                "pct_target_bases_30x": r0.get("PCT_TARGET_BASES_30X", ""),
                "pct_target_bases_50x": r0.get("PCT_TARGET_BASES_50X", ""),
                "pct_target_bases_100x": r0.get("PCT_TARGET_BASES_100X", ""),
                "pct_target_bases_250x": r0.get("PCT_TARGET_BASES_250X", ""),
                "pct_target_bases_500x": r0.get("PCT_TARGET_BASES_500X", ""),
                "pct_target_bases_1000x": r0.get("PCT_TARGET_BASES_1000X", ""),
                "total_reads": r0.get("TOTAL_READS", ""),
                "pf_unique_reads": r0.get("PF_UNIQUE_READS", ""),
                "on_target_bases": r0.get("ON_TARGET_BASES", ""),
                "pf_bases_aligned": r0.get("PF_BASES_ALIGNED", ""),
                "target_territory": r0.get("TARGET_TERRITORY", ""),
                "bait_territory": r0.get("BAIT_TERRITORY", ""),
                "on_bait_bases": r0.get("ON_BAIT_BASES", ""),
                "pct_usable_bases_on_target": r0.get("PCT_USABLE_BASES_ON_TARGET", ""),
            }

    hs_umi = result.get("hs_metrics_umi_deduped")
    if hs_umi:
        depth_bins = _pct_bases_around_median(
            os.path.join(qc_dir, f"{sample}_per_base_coverage_umi_deduped.txt"),
            hs_umi.get("median_target_coverage"),
            hs_umi.get("target_territory"),
        )
        if depth_bins:
            result["coverage_depth_bins"] = depth_bins

    # 7. Mismatch rate
    fp = os.path.join(qc_dir, f"{sample}_mismatch_rate.csv")
    if os.path.isfile(fp):
        try:
            with open(fp, "r") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    result["mismatch_rate"] = {k: v for k, v in row.items()}
                    break
        except Exception:
            pass

    # 7b. UMI QC (family size / clip / UMI duplication)
    umi_json = os.path.join(qc_dir, f"{sample}_umi_qc.json")
    if os.path.isfile(umi_json):
        try:
            with open(umi_json, "r") as fh:
                result["umi_qc"] = json.load(fh)
        except Exception:
            pass
    else:
        # Fallback: build a minimal summary from published group TSV alone
        group_tsv = os.path.join(qc_dir, f"{sample}_umi_group_data.tsv")
        if os.path.isfile(group_tsv):
            try:
                hist = []
                total = 0
                singleton = 0
                weighted = 0
                with open(group_tsv, "r") as fh:
                    reader = csv.DictReader(fh, delimiter="\t")
                    for row in reader:
                        fs = int(row["family_size"])
                        c = int(row["count"])
                        total += c
                        weighted += fs * c
                        if fs == 1:
                            singleton = c
                        if fs <= 20:
                            hist.append({"family_size": fs, "count": c})
                result["umi_qc"] = {
                    "sample_id": sample,
                    "umi_families": {
                        "total_families": total,
                        "singleton_families": singleton,
                        "singleton_fraction": (singleton / total) if total else None,
                        "mean_family_size": (weighted / total) if total else None,
                        "family_size_histogram": hist,
                    },
                    "clipov": {},
                    "reads": {},
                }
            except Exception:
                pass

    # ── 8. RNA-seq QC (parsed from _rna_qc.json generated by RNASEQ_QC_SUMMARY) ──
    rna_qc_path = os.path.join(qc_dir, f"{sample}_rna_qc.json")
    if os.path.isfile(rna_qc_path):
        try:
            with open(rna_qc_path, "r") as fh:
                rna_qc = json.load(fh)
            result["rna_qc"] = rna_qc
            # Flatten STAR summary for easy access in UI
            star = rna_qc.get("star", {})
            result["rna_star"] = {
                "total_reads":            star.get("total_reads", ""),
                "uniquely_mapped":         star.get("uniquely_mapped", ""),
                "uniquely_mapped_pct":     star.get("uniquely_mapped_pct", ""),
                "multi_mapped":            star.get("multi_mapped", ""),
                "multi_mapped_pct":        star.get("multi_mapped_pct", ""),
                "unmapped_too_short_pct":  star.get("unmapped_too_short_pct", ""),
                "avg_mapped_length":       star.get("avg_mapped_length", ""),
                "mismatch_rate_per_base":  star.get("mismatch_rate_per_base", ""),
                "splices_total":           star.get("splices_total", ""),
                "splices_annotated":       star.get("splices_annotated", ""),
            }
            # featureCounts assignment summary
            fc = rna_qc.get("featurecounts", {})
            result["rna_featurecounts"] = fc
            # flagstat
            result["rna_flagstat"] = rna_qc.get("flagstat", {})
            # fastp (override/supplement existing fastp block if present)
            if not result.get("fastp") and rna_qc.get("fastp"):
                result["fastp"] = rna_qc["fastp"]
        except Exception:
            pass

    # ── 9. RNA expression summary (top genes, CPM/TPM table) ─────────────────
    expr_dir = os.path.join(root, "expression_plots") if root else ""
    expr_summary_path = os.path.join(expr_dir, f"{sample}_expression_summary.tsv") if expr_dir else ""
    if expr_summary_path and os.path.isfile(expr_summary_path):
        try:
            import csv as _csv
            with open(expr_summary_path, "r") as fh:
                reader = _csv.DictReader(fh, delimiter="\t")
                rows = []
                for i, row in enumerate(reader):
                    if i >= 200:  # Return top 200 genes for UI display
                        break
                    rows.append(dict(row))
            result["rna_expression"] = {
                "top_genes": rows,
                "total_genes": sum(1 for _ in open(expr_summary_path)) - 1,
            }
        except Exception:
            pass

    # ── 10. RNA expression plot images (relative paths for UI) ───────────────
    if expr_dir and os.path.isdir(expr_dir):
        plot_files = glob.glob(os.path.join(expr_dir, f"{sample}_*.png"))
        result["rna_plots"] = [
            os.path.relpath(p, RESULTS_DIR) for p in sorted(plot_files)
        ]
        interactive_files = glob.glob(os.path.join(expr_dir, f"{sample}_interactive_*.html"))
        result["rna_interactive_plots"] = [
            os.path.relpath(p, RESULTS_DIR) for p in sorted(interactive_files)
        ]

    # ── 11. STAR-Fusion results ───────────────────────────────────────────────
    fusion_dir = os.path.join(root, "star_fusion") if root else ""
    # Prefer coding_effect abridged file; fall back to plain abridged
    for fusion_pattern in [
        f"{sample}_star-fusion.fusion_predictions.abridged.coding_effect.tsv",
        f"{sample}_star-fusion.fusion_predictions.abridged.tsv",
    ]:
        fusion_path = os.path.join(fusion_dir, fusion_pattern)
        if os.path.isfile(fusion_path):
            try:
                fusions = []
                with open(fusion_path) as fh:
                    header = None
                    for line in fh:
                        line = line.rstrip("\n")
                        if line.startswith("#"):
                            header = line.lstrip("#").split("\t")
                            continue
                        if header is None:
                            continue
                        parts = line.split("\t")
                        row = dict(zip(header, parts))
                        fusions.append(row)
                result["rna_fusion"] = {
                    "fusions": fusions,
                    "count": len(fusions),
                    "source_file": fusion_pattern,
                }
            except Exception:
                pass
            break

    # Check which QC files exist
    result["has_qc"] = os.path.isdir(qc_dir) and bool(os.listdir(qc_dir))
    result["panel_type"] = order.get("panel_type", "exome")
    qc_source = _qc_source_manifest(qc_dir, sample)
    result["qc_source"] = qc_source

    # ── Computed QC summary (6 key metrics) ──────────────────────────────────
    try:
        fp_s   = result.get("fastp", {})
        al_s   = result.get("alignment_aligned", {})
        dup_s  = result.get("duplicates", {})
        hs_s   = result.get("hs_metrics_umi_deduped") or result.get("hs_metrics_aligned") or {}
        ot_capture, ot_primary, ontarget_total, ontarget_source = _ontarget_summary_counts(
            result, qc_source
        )

        before_bases = float(fp_s.get("before_total_bases") or 0)
        before_reads = float(fp_s.get("before_total_reads") or 0)
        pf_aligned   = float(al_s.get("pf_reads_aligned") or 0)
        total_reads  = float(ontarget_total or 0)
        dup_pct      = float(dup_s.get("percent_duplication") or 0)
        mean_cov     = float(hs_s.get("mean_target_coverage") or 0)
        pct_100x     = float(hs_s.get("pct_target_bases_100x") or 0)
        # PCT_SELECTED_BASES: bases on-target ±250bp / total usable bases (bait proximity metric)
        pct_selected = float(hs_s.get("pct_selected_bases") or 0)

        summary = {}
        if before_bases > 0:
            summary["throughput_mb"] = round(before_bases / 1e6, 1)
        if pf_aligned > 0 and before_reads > 0:
            summary["mapped_pct"] = round(pf_aligned / before_reads * 100, 2)
        if ot_capture is not None and total_reads > 0:
            # Capture BED-based on-target reads %
            summary["ontarget_pct"] = round(float(ot_capture) / total_reads * 100, 2)
            summary["ontarget_source"] = ontarget_source
        if ot_primary is not None and total_reads > 0:
            # Primary BED-based on-target reads %
            summary["ontarget_primary_pct"] = round(float(ot_primary) / total_reads * 100, 2)
            summary["ontarget_source"] = ontarget_source
        if pct_selected > 0:
            # PCT_SELECTED_BASES: bases within capture ±250bp / usable bases
            summary["selected_bases_pct"] = round(pct_selected * 100, 2)
        if mean_cov > 0:
            summary["ontarget_coverage_x"] = round(mean_cov, 1)
        if pct_100x > 0:
            summary["uniformity_100x"] = round(pct_100x * 100, 2)
        if dup_pct >= 0 and dup_s:
            summary["duplicated_pct"] = round(dup_pct * 100, 2)

        if summary:
            result["qc_summary"] = summary
    except Exception:
        pass

    return jsonify(result)


@app.route("/api/orders/<order_id>/qc_report.txt")
def _fmt_throughput(mb):
    """Show megabases, or gigabases with two decimals from 1000 Mb upward."""
    try:
        mb = float(mb)
    except (TypeError, ValueError):
        return ""
    if mb >= 1000:
        return f"{mb / 1000:.2f} Gb"
    return f"{mb:,.1f} Mb"


def api_qc_report_txt(order_id):
    """Generate a plain-text QC summary report for download."""
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return ("Order not found", 404)
    order = dict_from_row(row)

    # Reuse api_qc_data logic by calling it internally
    from flask import current_app
    with current_app.test_request_context(f"/api/orders/{order_id}/qc_data"):
        resp = api_qc_data(order_id)
        if hasattr(resp, "get_json"):
            d = resp.get_json()
        else:
            import json as _json
            d = _json.loads(resp.data)

    lines = []
    def h(title):
        lines.append("")
        lines.append("=" * 60)
        lines.append(f"  {title}")
        lines.append("=" * 60)
    def row_kv(k, v):
        lines.append(f"  {k:<40} {v}")

    _build = _order_reference_build(order, db)
    lines.append("Roche_nxt QC Summary Report")
    lines.append(f"Sample  : {d.get('sample_name','')}")
    lines.append(f"Order   : {d.get('order_name','')}")
    lines.append(f"Order ID: {order_id}")
    lines.append(
        f"Reference: {order.get('reference') or 'hg38'}"
        f" ({_reference_build_label(_build)})"
    )
    lines.append(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    # QC Key Metrics Summary
    qs = d.get("qc_summary")
    if qs:
        h("QC Key Metrics")
        if "throughput_mb" in qs:
            throughput_label = (
                "Throughput (Downsampled)"
                if (d.get("subsample_info") or {}).get("enabled") is True
                else "Throughput"
            )
            row_kv(throughput_label, _fmt_throughput(qs["throughput_mb"]))
            original_throughput = (d.get("original_fastq_qc") or {}).get("throughput_mb")
            if original_throughput is not None:
                approx = "~" if (d.get("original_fastq_qc") or {}).get("bases_estimated") else ""
                row_kv("Throughput (Original)", f"{approx}{_fmt_throughput(original_throughput)}")
        if "mapped_pct"          in qs: row_kv("Alignment Rate (%)",                    f"{qs['mapped_pct']:.2f}%")
        if "selected_bases_pct"  in qs: row_kv("On-Target % (Capture ±250bp)",         f"{qs['selected_bases_pct']:.2f}%")
        if "ontarget_pct"        in qs: row_kv("On-Target Reads (%, Capture)",          f"{qs['ontarget_pct']:.2f}%")
        if "ontarget_primary_pct" in qs: row_kv("On-Target Reads (%, Primary)",        f"{qs['ontarget_primary_pct']:.2f}%")
        if qs.get("ontarget_source") == "umi_deduped":
            row_kv("On-target source", "final BAM (first-pass metrics kept)")
        if "ontarget_coverage_x" in qs: row_kv("On-Target Coverage (x)",               f"{qs['ontarget_coverage_x']:.1f}x")
        if "uniformity_100x"     in qs: row_kv("Coverage Uniformity (>=100x, %)",      f"{qs['uniformity_100x']:.2f}%")
        if "duplicated_pct"      in qs: row_kv("Duplication (%)",                       f"{qs['duplicated_pct']:.2f}%")

    # Downsampling provenance and original FASTQ size
    sub = d.get("subsample_info")
    if sub:
        h("Downsampling / Original FASTQ")
        status = sub.get("enabled")
        if status is True:
            downsample_label = "Applied"
        elif status is False:
            downsample_label = "Not applied"
        else:
            downsample_label = "Not recorded"
        row_kv("Downsampling", downsample_label)
        row_kv("Original R1 size (GB)", sub.get("r1_gb", ""))
        row_kv("Original R2 size (GB)", sub.get("r2_gb", ""))
        row_kv("Original total size (GB)", sub.get("total_gb", ""))
        if status is False:
            row_kv("Threshold (GB)", sub.get("threshold_gb", ""))
            if sub.get("reason") == "below_threshold":
                row_kv("Reason", "Original FASTQ is below the threshold")
            elif sub.get("reason") == "disabled":
                row_kv("Reason", "Downsampling is turned off")
            else:
                row_kv("Reason", "Original FASTQ was used")
        if status is True:
            row_kv("Threshold (GB)", sub.get("threshold_gb", ""))
            row_kv("Target reads", sub.get("target_reads", ""))
            row_kv("Seed", sub.get("seed", ""))
            if sub.get("retained_pct") is not None:
                row_kv("Original reads retained (%)", f"{sub['retained_pct']:.2f}%")
                row_kv("Reads reduced (%)", f"{sub.get('reduced_pct', 0):.2f}%")
        original_qc = d.get("original_fastq_qc") or {}
        if original_qc.get("total_reads") is not None:
            row_kv("Original total reads", f"{original_qc['total_reads']:,}")
        if original_qc.get("throughput_mb") is not None:
            approx = "~" if original_qc.get("bases_estimated") else ""
            row_kv("Original throughput", f"{approx}{_fmt_throughput(original_qc['throughput_mb'])}")

    # fastp
    fp = d.get("fastp")
    if fp:
        h("Adapter Trimming (fastp)")
        reads_label = (
            "Reads before filtering (Downsampled)"
            if (d.get("subsample_info") or {}).get("enabled") is True
            else "Reads before filtering"
        )
        row_kv(reads_label, fp.get("before_total_reads",""))
        original_reads = (d.get("original_fastq_qc") or {}).get("total_reads")
        if original_reads is not None:
            row_kv("Reads before filtering (Original)", original_reads)
        row_kv("Reads after filtering", fp.get("after_total_reads",""))
        row_kv("Passed filter reads", fp.get("passed_filter_reads",""))
        row_kv("Low quality reads (removed)", fp.get("low_quality_reads",""))
        row_kv("Too short reads (removed)", fp.get("too_short_reads",""))
        row_kv("Adapter trimmed reads", fp.get("adapter_trimmed_reads",""))
        row_kv("Q20 rate (before)", f"{float(fp.get('before_q20_rate',0))*100:.2f}%")
        row_kv("Q30 rate (before)", f"{float(fp.get('before_q30_rate',0))*100:.2f}%")
        row_kv("Q20 rate (after)", f"{float(fp.get('after_q20_rate',0))*100:.2f}%")
        row_kv("Q30 rate (after)", f"{float(fp.get('after_q30_rate',0))*100:.2f}%")
        row_kv("GC content (after)", f"{float(fp.get('after_gc_content',0))*100:.2f}%")
        row_kv("Mean read length R1 (after)", fp.get("after_read1_mean_length",""))
        row_kv("Mean read length R2 (after)", fp.get("after_read2_mean_length",""))

    # Alignment
    for label, title in [("aligned", "Alignment Metrics — Aligned (pre-dedup)"),
                          ("umi_deduped", "Alignment Metrics — UMI Deduped")]:
        al = d.get(f"alignment_{label}")
        if al:
            h(title)
            row_kv("Total reads", al.get("total_reads",""))
            row_kv("PF reads aligned", al.get("pf_reads_aligned",""))
            total_n = float(al.get("total_reads") or 0)
            aligned_n = float(al.get("pf_reads_aligned") or 0)
            if label == "umi_deduped":
                unmapped_pct = (total_n - aligned_n) / total_n * 100 if total_n > 0 else None
                row_kv(
                    "Unmapped consensus rate",
                    f"{unmapped_pct:.4f}%" if unmapped_pct is not None else "",
                )
            else:
                mapped = (d.get("qc_summary") or {}).get("mapped_pct")
                if mapped is None:
                    before_n = float((d.get("fastp") or {}).get("before_total_reads") or 0)
                    if before_n > 0 and aligned_n > 0:
                        mapped = round(aligned_n / before_n * 100, 2)
                row_kv(
                    "Alignment rate (vs FASTQ)",
                    f"{float(mapped):.2f}%" if mapped is not None else "",
                )
            row_kv("Mismatch rate", al.get("pf_mismatch_rate",""))
            row_kv("% chimeras", al.get("pct_chimeras",""))
            row_kv("% adapter", al.get("pct_adapter",""))
            row_kv("Mean read length", al.get("mean_read_length",""))
            row_kv("% reads aligned in pairs", f"{float(al.get('pct_reads_aligned_in_pairs',0))*100:.2f}%")
            row_kv("Strand balance", al.get("strand_balance",""))

    # Insert size
    for label, title in [("aligned", "Insert Size — Aligned"),
                          ("umi_deduped", "Insert Size — UMI Deduped")]:
        ins = d.get(f"insert_size_{label}")
        if ins:
            h(title)
            row_kv("Median insert size", ins.get("median_insert_size",""))
            row_kv("Mean insert size", ins.get("mean_insert_size",""))
            row_kv("Std deviation", ins.get("standard_deviation",""))
            row_kv("Min / Max", f"{ins.get('min_insert_size','')} / {ins.get('max_insert_size','')}")
            row_kv("Read pairs", ins.get("read_pairs",""))

    # Duplicates
    dup = d.get("duplicates")
    if dup:
        h("Duplicate Metrics (MarkDuplicates)")
        row_kv("Read pairs examined", dup.get("read_pairs_examined",""))
        row_kv("Read pair duplicates", dup.get("read_pair_duplicates",""))
        row_kv("Optical duplicates", dup.get("read_pair_optical_duplicates",""))
        row_kv("% duplication", f"{float(dup.get('percent_duplication',0))*100:.4f}%")
        row_kv("Estimated library size", dup.get("estimated_library_size",""))

    # On-target
    ot_al = d.get("ontarget_aligned")
    ot_umi = d.get("ontarget_umi_deduped")
    if ot_al is not None or ot_umi is not None:
        h("On-target Reads")
        if ot_al is not None:  row_kv("On-target reads (aligned)", f"{ot_al:,}")
        if ot_umi is not None: row_kv("On-target reads (UMI deduped)", f"{ot_umi:,}")

    # HS metrics
    for label, title in [("aligned", "Hybridization Selection Metrics — Aligned"),
                          ("umi_deduped", "Hybridization Selection Metrics — UMI Deduped")]:
        hs = d.get(f"hs_metrics_{label}")
        if hs:
            h(title)
            row_kv("Mean target coverage", hs.get("mean_target_coverage",""))
            row_kv("Median target coverage", hs.get("median_target_coverage",""))
            row_kv("Max target coverage", hs.get("max_target_coverage",""))
            row_kv("% selected bases", f"{float(hs.get('pct_selected_bases',0))*100:.2f}%")
            row_kv("Fold enrichment", hs.get("fold_enrichment",""))
            row_kv("Fold 80 base penalty", hs.get("fold_80_base_penalty",""))
            row_kv("% zero coverage targets", f"{float(hs.get('zero_cvg_targets_pct',0))*100:.2f}%")
            row_kv("% bases >=1x", f"{float(hs.get('pct_target_bases_1x',0))*100:.2f}%")
            row_kv("% bases >=10x", f"{float(hs.get('pct_target_bases_10x',0))*100:.2f}%")
            row_kv("% bases >=20x", f"{float(hs.get('pct_target_bases_20x',0))*100:.2f}%")
            row_kv("% bases >=30x", f"{float(hs.get('pct_target_bases_30x',0))*100:.2f}%")
            row_kv("% bases >=50x", f"{float(hs.get('pct_target_bases_50x',0))*100:.2f}%")
            row_kv("% bases >=100x", f"{float(hs.get('pct_target_bases_100x',0))*100:.2f}%")
            row_kv("% bases >=250x", f"{float(hs.get('pct_target_bases_250x',0))*100:.2f}%")
            row_kv("% bases >=500x", f"{float(hs.get('pct_target_bases_500x',0))*100:.2f}%")
            row_kv("% bases >=1000x", f"{float(hs.get('pct_target_bases_1000x',0))*100:.2f}%")
            row_kv("On-target bases", hs.get("on_target_bases",""))
            row_kv("Total reads", hs.get("total_reads",""))
            row_kv("PF unique reads", hs.get("pf_unique_reads",""))

    # Mismatch rate
    mm = d.get("mismatch_rate")
    if mm:
        h("Mismatch Rate")
        for k, v in mm.items():
            row_kv(k, v)

    # UMI QC
    umi = d.get("umi_qc")
    if umi:
        fam = umi.get("umi_families") or {}
        clip = umi.get("clipov") or {}
        reads = umi.get("reads") or {}
        h("UMI QC")
        if fam.get("total_families") is not None:
            row_kv("Total UMI families", f"{int(fam['total_families']):,}")
        if fam.get("singleton_fraction") is not None:
            row_kv("Singleton families", f"{int(fam.get('singleton_families') or 0):,} ({100*float(fam['singleton_fraction']):.2f}%)")
        if fam.get("mean_family_size") is not None:
            row_kv("Mean family size", f"{float(fam['mean_family_size']):.3f}")
        if fam.get("median_family_size") is not None:
            row_kv("Median family size", fam.get("median_family_size"))
        if fam.get("pct_family_ge3") is not None:
            row_kv("% families size >= 3", f"{100*float(fam['pct_family_ge3']):.2f}%")
        if fam.get("pct_family_ge5") is not None:
            row_kv("% families size >= 5", f"{100*float(fam['pct_family_ge5']):.2f}%")
        if reads.get("umi_duplication_rate") is not None:
            row_kv("UMI duplication rate", f"{100*float(reads['umi_duplication_rate']):.2f}%")
        if reads.get("pf_reads_aligned") is not None:
            row_kv("PF reads (aligned)", reads.get("pf_reads_aligned"))
        if reads.get("pf_reads_umi_deduped") is not None:
            row_kv("PF reads (UMI deduped)", reads.get("pf_reads_umi_deduped"))
        if clip.get("pct_reads_clipped_overlapping") is not None:
            row_kv("% reads clipped overlapping", f"{100*float(clip['pct_reads_clipped_overlapping']):.2f}%")
        if clip.get("pct_bases_clipped_overlapping") is not None:
            row_kv("% bases clipped overlapping", f"{100*float(clip['pct_bases_clipped_overlapping']):.2f}%")

    lines.append("")
    lines.append("=" * 60)
    lines.append("  End of Report")
    lines.append("=" * 60)
    lines.append("")

    txt = "\n".join(lines)
    sample = order["sample_name"]
    filename = f"{sample}_QC_report.txt"
    from flask import Response
    return Response(
        txt,
        mimetype="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


@app.route("/api/orders/<order_id>/vcf_data")
def api_vcf_data(order_id):
    """Parse the VariantsToTable annotated txt and return JSON for the review table.

    For longitudinal (Followup) orders the response is built from
    *_selected_baseline_reporters.txt* so the review shows the 185 monitored
    reporters (Baseline AF / Germline AF / Followup AF) rather than the
    de-novo VarDict output.  Pass ?mode=vardict to force the VarDict view.
    """
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"error": "Order not found"}), 404
    order = dict_from_row(row)
    sample = order["sample_name"]

    # ── Longitudinal Followup: serve reporters.txt ──────────────────────────
    from flask import request as _req
    if order.get("order_type") == "longitudinal" and _req.args.get("mode") != "vardict":
        rep_cands = _glob_in_order_results(
            order, os.path.join("**", f"{sample}_selected_baseline_reporters.txt")
        )
        summ_cands = _glob_in_order_results(
            order, os.path.join("**", f"{sample}_longitudinal_analysis.csv")
        )
        if not rep_cands:
            # Fall through to VarDict view if reporters file doesn't exist yet
            pass
        else:
            # ── Build annotation lookup from Baseline VCF ──────────────────────
            ann_lookup = {}  # key="CHROM:POS:REF:ALT" → {GENE, TRANSCRIPT, EFFECT, IMPACT, HGVS_C, HGVS_P}
            baseline_id = order.get("baseline_order_id", "")
            if baseline_id:
                try:
                    b_row = db.execute("SELECT * FROM orders WHERE id=?", (baseline_id,)).fetchone()
                    if b_row:
                        b_order = dict_from_row(b_row)
                        b_sample = b_order["sample_name"]
                        b_vcf = _glob_in_order_results(
                            b_order, os.path.join("**", f"{b_sample}*annotated*vcf.txt")
                        )
                        if b_vcf:
                            def _parse_ann_simple(ann_str):
                                if not ann_str or ann_str in ("NA", "."):
                                    return "", "", "", "", "", ""
                                entries = ann_str.split(",")
                                chosen = entries[0]
                                for entry in entries:
                                    p = entry.split("|")
                                    tx = p[6] if len(p) > 6 else ""
                                    if tx.startswith("NM_"):
                                        chosen = entry
                                        break
                                parts = chosen.split("|")
                                effect     = parts[1]  if len(parts) > 1  else ""
                                impact     = parts[2]  if len(parts) > 2  else ""
                                gene       = parts[3]  if len(parts) > 3  else ""
                                transcript = parts[6]  if len(parts) > 6  else ""
                                hgvs_c     = parts[9]  if len(parts) > 9  else ""
                                hgvs_p     = parts[10] if len(parts) > 10 else ""
                                return gene, effect, impact, transcript, hgvs_c, hgvs_p

                            with open(b_vcf[0], "r", errors="replace") as _bf:
                                _bh = _bf.readline().rstrip("\n").split("\t")
                                _bidx = {c: i for i, c in enumerate(_bh)}
                                for _bl in _bf:
                                    _bv = _bl.rstrip("\n").split("\t")
                                    _bchrom = _bv[_bidx.get("CHROM", 0)]
                                    _bpos   = _bv[_bidx.get("POS",   1)]
                                    _bref   = _bv[_bidx.get("REF",   2)]
                                    _balt   = _bv[_bidx.get("ALT",   3)]
                                    _bann   = _bv[_bidx["ANN"]] if "ANN" in _bidx else ""
                                    _bkey   = f"{_bchrom}:{_bpos}:{_bref}:{_balt}"
                                    g, eff, imp, tx, hc, hp = _parse_ann_simple(_bann)
                                    ann_lookup[_bkey] = {
                                        "GENE": g, "TRANSCRIPT": tx,
                                        "EFFECT": eff, "IMPACT": imp,
                                        "HGVS_C": hc, "HGVS_P": hp,
                                    }
                except Exception:
                    pass  # annotation lookup is best-effort

            reporter_cols = [
                "CHROM", "POS", "REF", "ALT",
                "GENE", "TRANSCRIPT", "EFFECT", "HGVS_C", "HGVS_P",
                "BASELINE_AF", "BASELINE_ALT", "BASELINE_DP",
                "GERMLINE_AF", "GERMLINE_STATUS",
                "AF",           # = followup_af  (re-uses existing AF filter)
                "FOLLOWUP_ALT", "FOLLOWUP_DP",
                "BLOCKLIST_STATUS", "FILTER",
            ]
            # Load sample-level summary (pvalue / decision)
            longit_summary = {}
            if summ_cands:
                try:
                    with open(summ_cands[0]) as _sf:
                        _sr = list(csv.DictReader(_sf))
                        if _sr:
                            longit_summary = _sr[0]
                except Exception:
                    pass

            rows_out = []
            try:
                with open(rep_cands[0], "r", errors="replace") as fh:
                    reader = csv.DictReader(fh, delimiter="\t")
                    for r in reader:
                        ann_key = f"{r.get('CHROM','')}:{r.get('POS','')}:{r.get('REF','')}:{r.get('ALT','')}"
                        ann = ann_lookup.get(ann_key, {})
                        rec = {
                            "CHROM":            r.get("CHROM", ""),
                            "POS":              r.get("POS", ""),
                            "REF":              r.get("REF", ""),
                            "ALT":              r.get("ALT", ""),
                            "GENE":             ann.get("GENE", ""),
                            "TRANSCRIPT":       ann.get("TRANSCRIPT", ""),
                            "EFFECT":           ann.get("EFFECT", ""),
                            "HGVS_C":           ann.get("HGVS_C", ""),
                            "HGVS_P":           ann.get("HGVS_P", ""),
                            "BASELINE_AF":      r.get("baseline_af", ""),
                            "BASELINE_ALT":     r.get("baseline_alt", ""),
                            "BASELINE_DP":      str(int(float(r.get("baseline_ref","0") or 0)
                                                        + int(float(r.get("baseline_alt","0") or 0))),),
                            "GERMLINE_AF":      r.get("germline_af", ""),
                            "GERMLINE_STATUS":  r.get("germline_status", ""),
                            "AF":               r.get("followup_af", ""),   # used by AF filter
                            "FOLLOWUP_ALT":     r.get("followup_alt", ""),
                            "FOLLOWUP_DP":      r.get("followup_dp", ""),
                            "BLOCKLIST_STATUS": r.get("blocklist_status", ""),
                            "FILTER":           r.get("FILTER", ""),
                            "_list_tag":        "",
                        }
                        rows_out.append(rec)
            except Exception as e:
                return jsonify({"error": str(e)}), 500

            return jsonify({
                "success":          True,
                "columns":          reporter_cols,
                "data":             rows_out,
                "order_id":         order_id,
                "sample_name":      sample,
                "order_name":       order.get("order_name", ""),
                "reference":        order.get("reference") or "hg38",
                "total":            len(rows_out),
                "blacklisted_count": 0,
                "view_mode":        "reporters",
                "longit_summary":   longit_summary,
            })

    # ── Normal (or forced VarDict) view ─────────────────────────────────────
    candidates = _glob_in_order_results(order, os.path.join("**", f"{sample}*annotated*vcf.txt"))
    if not candidates:
        return jsonify({"error": "No annotated VCF table found"}), 404
    fp = candidates[0]

    display_cols = [
        "CHROM", "POS", "REF", "ALT", "GENE", "TRANSCRIPT", "EFFECT", "IMPACT",
        "HGVS_C", "HGVS_P", "HGVS_G", "AF", "DP", "VD", "HIAF", "MQ", "GT",
        "DUPRATE", "FILTER", "TYPE", "QUAL", "ID", "DBSNP_COMMON",
    ]

    def parse_ann(ann_str):
        """Extract gene, effect, impact, transcript, HGVS.c, HGVS.p from SnpEff ANN.

        Prefers the first entry whose transcript ID starts with 'NM_'.
        Falls back to the very first entry if no NM_ transcript is found.
        """
        if not ann_str or ann_str in ("NA", "."):
            return "", "", "", "", "", ""
        entries = ann_str.split(",")
        chosen = entries[0]
        for entry in entries:
            p = entry.split("|")
            tx = p[6] if len(p) > 6 else ""
            if tx.startswith("NM_"):
                chosen = entry
                break
        parts = chosen.split("|")
        effect     = parts[1]  if len(parts) > 1  else ""
        impact     = parts[2]  if len(parts) > 2  else ""
        gene       = parts[3]  if len(parts) > 3  else ""
        transcript = parts[6]  if len(parts) > 6  else ""
        hgvs_c     = parts[9]  if len(parts) > 9  else ""
        hgvs_p     = parts[10] if len(parts) > 10 else ""
        return gene, effect, impact, transcript, hgvs_c, hgvs_p

    try:
        order_ref = order.get("reference") or "hg38"
        by_position, by_cnumber, by_gene = _build_list_lookup(reference=order_ref)
        rows_out = []
        blacklisted = 0
        with open(fp, "r") as fh:
            header = fh.readline().rstrip("\n").split("\t")
            col_idx = {c: i for i, c in enumerate(header)}
            # Genotype fields are emitted as "<sample>.GT" etc — find them
            gt_col = next((c for c in col_idx if c.endswith(".GT")), None)
            for line in fh:
                vals = line.rstrip("\n").split("\t")
                gene, effect, impact, transcript, hgvs_c, hgvs_p = parse_ann(
                    vals[col_idx["ANN"]] if "ANN" in col_idx else ""
                )
                rec = {}
                for c in display_cols:
                    if c == "GENE":
                        rec[c] = gene
                    elif c == "TRANSCRIPT":
                        rec[c] = transcript
                    elif c == "EFFECT":
                        rec[c] = effect
                    elif c == "IMPACT":
                        rec[c] = impact
                    elif c == "HGVS_C":
                        rec[c] = hgvs_c
                    elif c == "HGVS_P":
                        rec[c] = hgvs_p
                    elif c == "HGVS_G":
                        chrom_val = vals[col_idx["CHROM"]] if "CHROM" in col_idx else ""
                        pos_val   = vals[col_idx["POS"]]   if "POS"   in col_idx else ""
                        ref_val   = vals[col_idx["REF"]]   if "REF"   in col_idx else ""
                        alt_val   = vals[col_idx["ALT"]]   if "ALT"   in col_idx else ""
                        nc_map = _NC_HG19 if order_ref == "hg19" else _NC_HG38
                        nc = nc_map.get(chrom_val, "")
                        rec[c] = f"{nc}:g.{pos_val}{ref_val}>{alt_val}" if nc and pos_val else ""
                    elif c == "GT":
                        rec[c] = vals[col_idx[gt_col]] if gt_col else ""
                    elif c in col_idx:
                        rec[c] = vals[col_idx[c]]
                    else:
                        rec[c] = ""
                # Annotate with variant-list membership
                tag = _get_list_tag(
                    rec.get("CHROM", ""),
                    rec.get("POS", ""),
                    rec.get("REF", ""),
                    rec.get("ALT", ""),
                    rec.get("ID", ""),
                    by_position, by_cnumber, by_gene,
                    gene=rec.get("GENE", ""),
                    hgvs_c=rec.get("HGVS.C", ""),
                )
                if tag == "blacklist":
                    blacklisted += 1
                rec["_list_tag"] = tag  # '' | 'whitelist' | 'onhold' | 'blacklist'
                rows_out.append(rec)
        return jsonify({
            "success": True,
            "columns": display_cols,
            "data": rows_out,
            "order_id": order_id,
            "sample_name": sample,
            "order_name": order.get("order_name", ""),
            "reference": order_ref,
            "total": len(rows_out),
            "blacklisted_count": blacklisted,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Routes — IGV (BAM viewer)
# ---------------------------------------------------------------------------
def _igv_disabled_response():
    return jsonify({"error": "IGV feature disabled"}), 404


def _safe_resolve_under(root_real, rel_path, allowed_real_roots=None):
    """Resolve a relative path and allow symlink targets only under approved roots."""
    if not root_real or not rel_path:
        return None
    if rel_path.startswith("/") or ".." in rel_path.replace("\\", "/").split("/"):
        return None
    candidate = os.path.abspath(os.path.join(root_real, rel_path))
    resolved = os.path.realpath(candidate)
    roots = [os.path.realpath(p) for p in (allowed_real_roots or [root_real]) if p]
    if not any(resolved == root or resolved.startswith(root + os.sep) for root in roots):
        return None
    return candidate


_ARCHIVE_URL_PREFIX = "__archive__/"


def _resolve_order_alignment_path(order, rel_path):
    """Resolve an IGV path from results or this order's archive, rejecting foreign symlinks."""
    archive_dir = _order_archive_dir(order)
    if rel_path.startswith(_ARCHIVE_URL_PREFIX):
        return _safe_resolve_under(
            archive_dir, rel_path[len(_ARCHIVE_URL_PREFIX):], [archive_dir]
        )
    root = _order_results_root(order)
    return _safe_resolve_under(root, rel_path, [root, archive_dir])


# Heuristic: tokens that mark a BAM as "ancillary" (paraphase, SMN etc.).
# Kept empty for Roche_nxt — every produced BAM is the main exome/panel track.
_ANCILLARY_TOKENS = ()


def _bam_label_sort_key(name):
    """Prefer output/bam final BAM > QC_report rmdups BAM > others; newest mtime first."""
    lower = name.lower()
    if "/output/bam/" in lower or lower.endswith("_sorted.bam"):
        rank = 0
    elif "_sorted_rmdups.bam" in lower:
        rank = 1
    else:
        rank = 2
    return rank


def _find_bai_for(bam_abs):
    """Return absolute path of the BAI file for bam_abs, or None."""
    for bai in (bam_abs + ".bai", bam_abs[:-4] + ".bai"):
        if os.path.isfile(bai):
            return bai
    return None


def _try_index_bam(bam_abs):
    """Best-effort: run `samtools index` inside the analysis image to produce a BAI."""
    try:
        host_root = HOST_DIR
        bam_abs = os.path.abspath(bam_abs)
        results_real = os.path.realpath(RESULTS_DIR)
        archive_real = os.path.realpath(BAM_ARCHIVE_DIR)
        args = ["docker", "run", "--rm"]
        if bam_abs.startswith(results_real + os.sep):
            rel_from_base = os.path.relpath(bam_abs, os.path.realpath(BASE_DIR))
            container_bam = f"/work_nxt/{rel_from_base}"
            args.extend(["-v", f"{host_root}:/work_nxt"])
        elif bam_abs.startswith(archive_real + os.sep) and BAM_BACKUP_HOST_DIR:
            archive_rel = os.path.relpath(bam_abs, archive_real)
            container_bam = f"/bam_archive/{archive_rel}"
        else:
            return None
        if BAM_BACKUP_HOST_DIR:
            args.extend(["-v", f"{BAM_BACKUP_HOST_DIR}:{BAM_ARCHIVE_DIR}"])
        uid = subprocess.run(["id", "-u"], capture_output=True, text=True).stdout.strip()
        gid = subprocess.run(["id", "-g"], capture_output=True, text=True).stdout.strip()
        args.extend([
            "--user", f"{uid}:{gid}",
            ANALYSIS_IMAGE,
            "samtools", "index", container_bam,
        ])
        subprocess.run(
            args,
            capture_output=True, text=True, timeout=180,
        )
    except Exception:
        return None
    return _find_bai_for(bam_abs)


def _list_bam_tracks(order, auto_index=True):
    """Return (tracks, results_root_real). tracks: list of dicts."""
    root_real = _order_results_root(order, allow_missing=True)
    archive_dir = _order_archive_dir(order)
    if not root_real and not archive_dir:
        return [], None
    bams = []
    if root_real:
        for bam_abs in glob.glob(os.path.join(root_real, "**", "*.bam"), recursive=True):
            rel = os.path.relpath(bam_abs, root_real).replace(os.sep, "/")
            if not _resolve_order_alignment_path(order, rel):
                continue
            bams.append((bam_abs, rel))
    if archive_dir:
        for bam_abs in glob.glob(os.path.join(archive_dir, "**", "*.bam"), recursive=True):
            archive_rel = os.path.relpath(bam_abs, archive_dir).replace(os.sep, "/")
            bams.append((bam_abs, _ARCHIVE_URL_PREFIX + archive_rel))
    unique = {}
    for bam_abs, rel in bams:
        unique.setdefault(os.path.realpath(bam_abs), (bam_abs, rel))
    bams = sorted(
        unique.values(), key=lambda item: (_bam_label_sort_key(item[0]), -os.path.getmtime(item[0]))
    )

    tracks = []
    for bam_abs, rel_bam in bams:
        bai_abs = _find_bai_for(bam_abs)
        if not bai_abs and auto_index:
            bai_abs = _try_index_bam(bam_abs)
        if bai_abs:
            if archive_dir and os.path.abspath(bai_abs).startswith(
                os.path.realpath(archive_dir) + os.sep
            ):
                rel_bai = _ARCHIVE_URL_PREFIX + os.path.relpath(
                    bai_abs, archive_dir
                ).replace(os.sep, "/")
            else:
                rel_bai = os.path.relpath(bai_abs, root_real).replace(os.sep, "/")
        else:
            rel_bai = None
        name = os.path.basename(bam_abs)
        ancillary = any(tok in name.lower() for tok in _ANCILLARY_TOKENS)
        tracks.append({
            "rel_path": rel_bam,
            "label": name,
            "has_index": bool(bai_abs),
            "index_rel_path": rel_bai,
            "size": os.path.getsize(bam_abs),
            "mtime": os.path.getmtime(bam_abs),
            "ancillary": ancillary,
        })
    return tracks, root_real


@app.route("/api/orders/<order_id>/coverage-context")
def api_coverage_context(order_id):
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"error": "Order not found"}), 404
    order = dict_from_row(row)
    tracks, root_real = _list_bam_tracks(order, auto_index=True)
    indexed = [t for t in tracks if t["has_index"] and not t["ancillary"]]
    primary = indexed[0] if indexed else None
    return jsonify({
        "success": True,
        "order_id": order_id,
        "sample_name": order.get("sample_name", ""),
        "order_name": order.get("order_name", ""),
        "genome_id": order.get("reference", "hg38") or "hg38",
        "bam_tracks": tracks,
        "primary_track": primary,
        "interpretation_genes": [],
        "results_root_exists": bool(root_real),
    })


@app.route("/api/orders/<order_id>/index_bam", methods=["POST"])
def api_index_bam(order_id):
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Order not found"}), 404
    order = dict_from_row(row)
    rel = (request.json or {}).get("rel_path", "") if request.is_json else request.form.get("rel_path", "")
    root_real = _order_results_root(order)
    abs_bam = _resolve_order_alignment_path(order, rel)
    if not abs_bam or not os.path.isfile(abs_bam) or not abs_bam.endswith(".bam"):
        return jsonify({"success": False, "error": "BAM not found"}), 404
    bai_abs = _try_index_bam(abs_bam)
    if not bai_abs:
        return jsonify({"success": False, "error": "samtools index failed"}), 500
    return jsonify({
        "success": True,
        "index_rel_path": (
            _ARCHIVE_URL_PREFIX + os.path.relpath(
                bai_abs, _order_archive_dir(order)
            ).replace(os.sep, "/")
            if _order_archive_dir(order)
            and os.path.abspath(bai_abs).startswith(_order_archive_dir(order) + os.sep)
            else os.path.relpath(bai_abs, root_real).replace(os.sep, "/")
        ),
    })


def _serve_range(abs_path, mimetype):
    """Serve abs_path with HTTP Range support (IGV.js requires this for BAM)."""
    try:
        total = os.path.getsize(abs_path)
    except OSError:
        abort(404)

    range_header = request.headers.get("Range", "").strip()
    if not range_header:
        resp = send_file(abs_path, mimetype=mimetype, conditional=True)
        resp.headers["Accept-Ranges"] = "bytes"
        resp.headers["Content-Length"] = str(total)
        return resp

    # "bytes=<start>-<end>"
    if not range_header.lower().startswith("bytes="):
        abort(416)
    try:
        spec = range_header.split("=", 1)[1].split(",", 1)[0].strip()
        start_str, end_str = spec.split("-", 1)
        start = int(start_str) if start_str else 0
        end = int(end_str) if end_str else total - 1
    except ValueError:
        abort(416)
    if start < 0 or end >= total or start > end:
        abort(416)

    length = end - start + 1
    chunk_size = 1024 * 1024

    def _gen():
        with open(abs_path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                data = f.read(min(chunk_size, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    resp = Response(_gen(), status=206, mimetype=mimetype, direct_passthrough=True)
    resp.headers["Content-Range"] = f"bytes {start}-{end}/{total}"
    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["Content-Length"] = str(length)
    return resp


def _guess_mimetype(path):
    lower = path.lower()
    if lower.endswith(".bam"):
        return "application/octet-stream"
    if lower.endswith(".bai") or lower.endswith(".bam.bai"):
        return "application/octet-stream"
    return "application/octet-stream"


# hg38 points at the primary-only build so IGV's contig list matches the BAM
# headers produced by genomes.hg38 in nextflow.config.
_GENOME_FASTA = {
    "hg38": os.path.join(DATA_DIR, "refs/hg38_primary/ucsc.hg38.primary.fasta"),
    "hg19": os.path.join(DATA_DIR, "refs/hg19/hg19.fa"),
}


@app.route("/api/genome/<ref>/fasta", methods=["GET", "HEAD"])
def api_genome_fasta(ref):
    """Serve local genome FASTA with Range support for IGV.js."""
    if ref not in _GENOME_FASTA:
        return jsonify({"error": "Unknown reference"}), 404
    abs_path = _GENOME_FASTA[ref]
    if not os.path.isfile(abs_path):
        return jsonify({"error": "Genome FASTA not found"}), 404
    if request.method == "HEAD":
        total = os.path.getsize(abs_path)
        resp = Response(status=200, mimetype="application/octet-stream")
        resp.headers["Content-Length"] = str(total)
        resp.headers["Accept-Ranges"] = "bytes"
        return resp
    return _serve_range(abs_path, "application/octet-stream")


@app.route("/api/genome/<ref>/fai", methods=["GET"])
def api_genome_fai(ref):
    """Serve genome FASTA index (.fai) for IGV.js."""
    if ref not in _GENOME_FASTA:
        return jsonify({"error": "Unknown reference"}), 404
    fai_path = _GENOME_FASTA[ref] + ".fai"
    if not os.path.isfile(fai_path):
        return jsonify({"error": "Genome FAI not found"}), 404
    return send_file(fai_path, mimetype="application/octet-stream")


@app.route("/api/orders/<order_id>/file/<path:filename>", methods=["GET", "HEAD"])
def api_order_file(order_id, filename):
    """Serve result files for IGV.js. Only BAM/BAI are allowed by default."""
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"error": "Order not found"}), 404
    order = dict_from_row(row)
    abs_path = _resolve_order_alignment_path(order, filename)
    if not abs_path or not os.path.isfile(abs_path):
        return jsonify({"error": "File not found"}), 404
    # Allowlist: only alignment tracks via this endpoint.
    lower = abs_path.lower()
    if not (lower.endswith(".bam") or lower.endswith(".bai") or lower.endswith(".bam.bai")):
        return jsonify({"error": "File type not allowed"}), 403

    mimetype = _guess_mimetype(abs_path)
    try:
        total = os.path.getsize(abs_path)
    except OSError:
        return jsonify({"error": "File not found"}), 404

    if request.method == "HEAD":
        resp = make_response("", 200)
        resp.headers["Content-Type"] = mimetype
        resp.headers["Content-Length"] = str(total)
        resp.headers["Accept-Ranges"] = "bytes"
        return resp

    return _serve_range(abs_path, mimetype)


# ---------------------------------------------------------------------------
# Routes — Liftover (hg38 -> hg19, display-only)
# ---------------------------------------------------------------------------
# Lazy-loaded pyliftover instance. The chain file is large-ish (~1MB gzipped)
# and parsing takes ~0.5s, so we cache the parsed LiftOver object.
_LIFTOVER_LOCK_KEY = "_liftover_hg38_to_hg19"


def _get_liftover_hg38_to_hg19():
    """Return a cached pyliftover.LiftOver instance, or None if unavailable."""
    cached = app.config.get(_LIFTOVER_LOCK_KEY)
    if cached is not None:
        # (loader_result, path_mtime) tuple — invalidate if file changed.
        lo, loaded_mtime = cached
        try:
            current_mtime = os.path.getmtime(LIFTOVER_CHAIN_HG38_TO_HG19)
        except OSError:
            current_mtime = None
        if current_mtime == loaded_mtime:
            return lo

    if not ENABLE_HG19_VIEW:
        return None
    if not os.path.isfile(LIFTOVER_CHAIN_HG38_TO_HG19):
        app.config[_LIFTOVER_LOCK_KEY] = (None, None)
        return None
    try:
        from pyliftover import LiftOver  # type: ignore
    except ImportError:
        app.logger.error("pyliftover not installed; hg19 view disabled.")
        app.config[_LIFTOVER_LOCK_KEY] = (None, None)
        return None
    try:
        lo = LiftOver(LIFTOVER_CHAIN_HG38_TO_HG19)
        app.config[_LIFTOVER_LOCK_KEY] = (lo, os.path.getmtime(LIFTOVER_CHAIN_HG38_TO_HG19))
        return lo
    except Exception as exc:
        app.logger.error("Failed to load liftover chain %s: %s", LIFTOVER_CHAIN_HG38_TO_HG19, exc)
        app.config[_LIFTOVER_LOCK_KEY] = (None, None)
        return None


def _lift_one_hg38_to_hg19(lo, chrom, pos_1based):
    """Lift a single 1-based hg38 coordinate to hg19. Returns (chrom19, pos19) or None."""
    if lo is None or not chrom:
        return None
    try:
        pos0 = int(pos_1based) - 1  # pyliftover is 0-based
    except (TypeError, ValueError):
        return None
    if pos0 < 0:
        return None
    try:
        hits = lo.convert_coordinate(chrom, pos0)
    except Exception:
        return None
    if not hits:
        return None
    # Prefer matches on the forward strand of the mapped chrom; otherwise first hit.
    forward = [h for h in hits if len(h) >= 3 and h[2] == "+"]
    h = (forward or hits)[0]
    chrom19, pos0_19 = h[0], h[1]
    return (chrom19, pos0_19 + 1)


@app.route("/api/liftover", methods=["POST"])
def api_liftover():
    """Batch lift hg38 coordinates to hg19 for display purposes.

    Request JSON:  { "positions": [{"chrom": "chr1", "pos": 12345}, ...] }
    Response JSON: {
        "success": true,
        "assembly_from": "hg38",
        "assembly_to": "hg19",
        "results": [
            {"chrom": "chr1", "pos": 12345, "chrom19": "chr1", "pos19": 12300, "ok": true},
            ...
        ]
    }
    Coordinates for which liftover fails are returned with ok=false.
    """
    if not ENABLE_HG19_VIEW:
        return jsonify({"error": "hg19 view disabled"}), 404

    lo = _get_liftover_hg38_to_hg19()
    if lo is None:
        return jsonify({
            "error": "Liftover chain not available. "
                     "Check ENABLE_HG19_VIEW and LIFTOVER_CHAIN_HG38_TO_HG19."
        }), 503

    payload = request.get_json(silent=True) or {}
    positions = payload.get("positions") or []
    if not isinstance(positions, list):
        return jsonify({"error": "'positions' must be a list"}), 400
    # Guardrail: avoid accidental huge requests (a typical exome review has <10k rows).
    if len(positions) > 200000:
        return jsonify({"error": "Too many positions (>200k)"}), 400

    out = []
    for entry in positions:
        if not isinstance(entry, dict):
            out.append({"ok": False})
            continue
        chrom = str(entry.get("chrom") or "").strip()
        pos_raw = entry.get("pos")
        try:
            pos = int(pos_raw)
        except (TypeError, ValueError):
            out.append({"chrom": chrom, "pos": pos_raw, "ok": False})
            continue
        mapped = _lift_one_hg38_to_hg19(lo, chrom, pos)
        if mapped is None:
            out.append({"chrom": chrom, "pos": pos, "ok": False})
        else:
            out.append({
                "chrom": chrom,
                "pos": pos,
                "chrom19": mapped[0],
                "pos19": mapped[1],
                "ok": True,
            })

    return jsonify({
        "success": True,
        "assembly_from": "hg38",
        "assembly_to": "hg19",
        "results": out,
    })


# ---------------------------------------------------------------------------
# Routes — Longitudinal VAF comparison
# ---------------------------------------------------------------------------
@app.route("/api/orders/<order_id>/longitudinal_data")
def api_longitudinal_data(order_id):
    """Build a VAF comparison table across the current followup + any prior followups."""
    db = get_db()
    row = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        return jsonify({"error": "Order not found"}), 404
    order = dict_from_row(row)
    if order.get("order_type") != "longitudinal":
        return jsonify({"error": "Not a longitudinal order"}), 400

    def _parse_reporters_txt(filepath):
        """Load _selected_baseline_reporters.txt (TSV) for per-variant VAF data."""
        if not os.path.isfile(filepath):
            return None
        rows = []
        with open(filepath, "r", errors="replace") as fh:
            reader = csv.DictReader(fh, delimiter="\t")
            for r in reader:
                rows.append(r)
        return rows or None

    def _parse_summary_csv(filepath):
        """Load _longitudinal_analysis.csv (sample-level summary: decision, pvalue, …)."""
        if not os.path.isfile(filepath):
            return None
        with open(filepath, "r", errors="replace") as fh:
            reader = csv.DictReader(fh)
            rows = list(reader)
        return rows[0] if rows else None

    sample = order["sample_name"]

    # Per-variant reporters data for current followup
    rep_candidates = _glob_in_order_results(
        order, os.path.join("**", f"{sample}_selected_baseline_reporters.txt")
    )
    current_data = _parse_reporters_txt(rep_candidates[0]) if rep_candidates else None

    # Sample-level summary (decision/pvalue) for current followup
    summ_candidates = _glob_in_order_results(
        order, os.path.join("**", f"{sample}_longitudinal_analysis.csv")
    )
    current_summary = _parse_summary_csv(summ_candidates[0]) if summ_candidates else None

    # Effective LA thresholds used for this analysis (from preset_snapshot + global settings)
    try:
        snap = json.loads(order.get("preset_snapshot") or "{}")
        if not isinstance(snap, dict):
            snap = {}
    except (TypeError, ValueError):
        snap = {}
    _la_params = {
        "la_pvalue_threshold": snap.get("la_pvalue_threshold", PRESET_DEFAULTS.get("la_pvalue_threshold", "0.001")),
        "la_reads_threshold":  snap.get("la_reads_threshold",  PRESET_DEFAULTS.get("la_reads_threshold",  "1000")),
        "la_vaf_threshold":    snap.get("la_vaf_threshold",    PRESET_DEFAULTS.get("la_vaf_threshold",    "0.1")),
        "la_n_sim":            snap.get("la_n_sim",            PRESET_DEFAULTS.get("la_n_sim",            "10000")),
        "la_blist_type":       snap.get("la_blist_type",       PRESET_DEFAULTS.get("la_blist_type",       "variant")),
    }
    if current_summary:
        current_summary["_la_pvalue_threshold"] = _la_params["la_pvalue_threshold"]
        current_summary["_la_reads_threshold"]  = _la_params["la_reads_threshold"]
        current_summary["_la_vaf_threshold"]    = _la_params["la_vaf_threshold"]
        current_summary["_la_n_sim"]            = _la_params["la_n_sim"]

    followup_ids = [fid.strip() for fid in (order.get("followup_order_ids") or "").split(",") if fid.strip()]
    prior_followups = []
    for fid in followup_ids:
        frow = db.execute("SELECT * FROM orders WHERE id=?", (fid,)).fetchone()
        if not frow:
            continue
        forder = dict_from_row(frow)
        fsample = forder["sample_name"]
        fc = _glob_in_order_results(
            forder, os.path.join("**", f"{fsample}_selected_baseline_reporters.txt")
        )
        fdata = _parse_reporters_txt(fc[0]) if fc else None
        fs = _glob_in_order_results(
            forder, os.path.join("**", f"{fsample}_longitudinal_analysis.csv")
        )
        fsummary = _parse_summary_csv(fs[0]) if fs else None
        if fdata:
            prior_followups.append({
                "order_id": fid,
                "order_name": forder["order_name"],
                "sample_name": fsample,
                "created_at": forder["created_at"],
                "data": fdata,
                "summary": fsummary,
            })

    baseline_id = order.get("baseline_order_id", "")
    baseline_info = None
    if baseline_id:
        brow = db.execute("SELECT order_name, sample_name FROM orders WHERE id=?", (baseline_id,)).fetchone()
        if brow:
            baseline_info = {"order_id": baseline_id, "order_name": brow["order_name"], "sample_name": brow["sample_name"]}

    return jsonify({
        "success": True,
        "order_id": order_id,
        "order_name": order.get("order_name", ""),
        "sample_name": sample,
        "baseline": baseline_info,
        "current_followup": {
            "order_id": order_id,
            "order_name": order.get("order_name", ""),
            "sample_name": sample,
            "created_at": order.get("created_at", ""),
            "data": current_data,
            "summary": current_summary,
        },
        "prior_followups": prior_followups,
    })


# ---------------------------------------------------------------------------
# .env file helpers
# ---------------------------------------------------------------------------
ENV_FILE = os.path.join(BASE_DIR, ".env")


def read_env_file():
    """Read .env file into a dict."""
    env = {}
    if os.path.isfile(ENV_FILE):
        with open(ENV_FILE, "r") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip()
    return env


def write_env_file(env):
    """Write dict back to .env file, preserving key order."""
    with open(ENV_FILE, "w") as f:
        for k, v in env.items():
            f.write(f"{k}={v}\n")


# ---------------------------------------------------------------------------
# Routes — Settings API
# ---------------------------------------------------------------------------
@app.route("/api/settings")
def api_get_settings():
    settings = get_all_settings()
    db = get_db()
    rna_service = db.execute(
        "SELECT is_active FROM services WHERE id='rna'"
    ).fetchone()
    settings["rna_panel_enabled"] = bool(rna_service and rna_service["is_active"])
    env = read_env_file()
    settings["fastq_host_dir"] = env.get("FASTQ_HOST_DIR", FASTQ_HOST_DIR)
    settings["bed_host_dir"] = env.get("BED_HOST_DIR", BED_HOST_DIR)
    settings["bam_backup_host_dir"] = env.get(
        "BAM_BACKUP_HOST_DIR", BAM_BACKUP_HOST_DIR
    )
    settings["max_cpus"] = env.get("MAX_CPUS", "0")
    settings["max_memory"] = env.get("MAX_MEMORY", "0")
    settings["max_concurrent_samples"] = env.get("MAX_CONCURRENT_SAMPLES", "0")
    _def_ref = settings.get("default_reference", "hg38")
    settings["default_reference"] = _def_ref if _def_ref in ("hg38", "hg19") else "hg38"

    # Longitudinal defaults (DB values take precedence)
    _sr_defaults = {
        "sr_germline_cutoff": "0.005",
        "sr_min_af":          "0.005",
        "sr_max_af":          "0.35",
        "sr_min_dp":          "1000",
        "sr_min_vd":          "15",
        "sr_min_mq":          "55",
        "sr_min_qual":        "45",
        "sr_min_sbf":         "1e-05",
        "sr_max_nm":          "4",
    }
    _la_defaults = {
        "la_reads_threshold":  "1000",
        "la_pvalue_threshold": "0.001",
        "la_vaf_threshold":    "0.1",
        "la_n_sim":            "10000",
        "la_blist_type":       "variant",
    }
    # Baseline defaults
    _bl_defaults = {
        "enable_umi":             "true",
        "umi_read_structure":     "3M3S+T 3M3S+T",
        "seqtk_sample_size":      "40000000",
        "seqtk_seed":             "12345",
        "enable_subsampling":     "false",
        "subsample_threshold_gb": "20",
        "fastp_options":          "-g -W 5 -q 20 -u 40 -x -3 -l 75 -c",
        "min_reads":              "1",
        "min_base_quality":       "20",
        "max_read_error_rate":    "0.025",
        "max_base_error_rate":    "0.1",
        "max_no_call_fraction":   "0.1",
    }
    for k, v in {**_sr_defaults, **_la_defaults, **_bl_defaults}.items():
        settings.setdefault(k, v)
    settings.pop("longitudinal_enabled", None)
    settings.pop("panels_enabled", None)
    # RNA pipeline reference paths (empty = auto-resolve from nextflow.config genomes block)
    settings.setdefault("rna_star_index", "")
    settings.setdefault("rna_gtf", "")
    settings.setdefault("rna_bed12", "")
    settings.setdefault("rna_fastp_options", "-g -W 5 -q 20 -u 40 -x -3 -l 50 -c")
    settings.setdefault("rna_ctat_lib", "")

    return jsonify(settings)


@app.route("/api/settings", methods=["POST"])
def api_save_settings():
    if not is_admin_user(session.get("user_id")):
        return jsonify({"success": False, "error": "관리자만 설정을 변경할 수 있습니다."}), 403
    data = request.json
    db = get_db()
    # Retired v1 global switches: service.panel_type and the Lymphoma workflow
    # now determine availability for every order.
    data.pop("longitudinal_enabled", None)
    data.pop("panels_enabled", None)
    if "rna_panel_enabled" in data:
        enabled = data.pop("rna_panel_enabled")
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() in ("true", "1", "yes", "on")
        db.execute(
            "UPDATE services SET is_active=?, updated_at=? WHERE id='rna'",
            (int(bool(enabled)), datetime.now().isoformat()),
        )

    restart_needed = False
    env = None

    if "fastq_host_dir" in data:
        new_dir = data.pop("fastq_host_dir").strip()
        if new_dir:
            env = env or read_env_file()
            env["FASTQ_HOST_DIR"] = new_dir
            # Update running process immediately so new analysis runs use the new path
            os.environ["FASTQ_HOST_DIR"] = new_dir
            global FASTQ_HOST_DIR
            FASTQ_HOST_DIR = new_dir
            restart_needed = True

    if "bed_host_dir" in data:
        new_dir = data.pop("bed_host_dir").strip()
        if new_dir:
            env = env or read_env_file()
            env["BED_HOST_DIR"] = new_dir
            os.environ["BED_HOST_DIR"] = new_dir
            global BED_HOST_DIR
            BED_HOST_DIR = new_dir
            restart_needed = True

    if "bam_backup_host_dir" in data:
        new_dir = str(data.pop("bam_backup_host_dir") or "").strip()
        if new_dir and (
            not os.path.isabs(new_dir) or os.path.normpath(new_dir) == os.path.sep
        ):
            return jsonify({
                "success": False,
                "error": "BAM 백업 디렉터리는 루트(/)가 아닌 절대경로여야 합니다.",
            }), 400
        env = env or read_env_file()
        env["BAM_BACKUP_HOST_DIR"] = new_dir
        os.environ["BAM_BACKUP_HOST_DIR"] = new_dir
        global BAM_BACKUP_HOST_DIR
        BAM_BACKUP_HOST_DIR = new_dir
        restart_needed = True

    for env_key in ["max_cpus", "max_memory", "max_concurrent_samples"]:
        if env_key in data:
            val = str(data.pop(env_key)).strip()
            env = env or read_env_file()
            env[env_key.upper()] = val
            os.environ[env_key.upper()] = val
            restart_needed = True

    if env is not None:
        write_env_file(env)

    if "default_reference" in data:
        data["default_reference"] = data["default_reference"] if data["default_reference"] in ("hg38", "hg19") else "hg38"
        default_reference = data["default_reference"]
        default_presets = db.execute(
            "SELECT id,name,service_id,config_json FROM service_presets WHERE is_default=1"
        ).fetchall()
        try:
            prepared = []
            for preset in default_presets:
                config = _normalize_preset_config(json.loads(preset["config_json"] or "{}"))
                _validate_reference_bed_compatibility(
                    default_reference,
                    (
                        ("Capture BED", config.get("bed_file")),
                        ("Primary BED", config.get("bed_primary_file")),
                        ("Bait Interval List", config.get("bed_bait_file")),
                    ),
                )
                config["reference"] = default_reference
                prepared.append((preset, config))
            now = datetime.now().isoformat()
            for preset, config in prepared:
                db.execute(
                    "UPDATE service_presets SET config_json=?,updated_at=? WHERE id=?",
                    (json.dumps(config, ensure_ascii=False, sort_keys=True), now, preset["id"]),
                )
                _propagate_preset_to_orders(db, preset["id"], preset["name"], config, now)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            db.rollback()
            return jsonify({
                "success": False,
                "error": f"기본 Preset Reference를 변경할 수 없습니다: {exc}",
            }), 400

    for k, v in data.items():
        db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (k, str(v)))
    db.commit()
    return jsonify({"success": True, "restart_needed": restart_needed})


@app.route("/api/restart", methods=["POST"])
def api_restart():
    """Recreate the web container via Docker socket (async — caller must poll /api/health).

    Uses 'docker compose up --force-recreate' so that volume mount changes
    (FASTQ_HOST_DIR, BED_HOST_DIR) take effect. Falls back to 'docker restart'
    if the compose file cannot be located.
    """
    import threading

    host_dir = os.environ.get("HOST_DIR", "")

    def _resolve_compose_file():
        """Return (host_path, compose_filename) or (None, None) if not found."""
        for fname in ("docker-compose.prod.yml", "docker-compose.yml"):
            # Check via the container-side mount (/roche_nxt = HOST_DIR on host)
            container_path = os.path.join(BASE_DIR, fname)
            if os.path.isfile(container_path) and host_dir:
                return host_dir, fname
        return None, None

    def _do_restart():
        import time
        time.sleep(0.5)  # Allow HTTP response to be sent first
        try:
            cwd, fname = _resolve_compose_file()
            if cwd and fname:
                subprocess.run(
                    ["docker", "compose", "-f", fname,
                     "up", "-d", "--force-recreate", "roche-nxt-web"],
                    cwd=cwd,
                    timeout=60,
                    capture_output=True,
                )
            else:
                # Fallback: simple restart (volume mounts won't change)
                subprocess.run(
                    ["docker", "restart", "roche_nxt_web"],
                    timeout=30,
                    capture_output=True,
                )
        except Exception:
            pass

    t = threading.Thread(target=_do_restart, daemon=True)
    t.start()
    return jsonify({"success": True, "message": "재시작 요청이 전송되었습니다."})


@app.route("/api/health", methods=["GET"])
def api_health():
    return jsonify({"status": "ok"})


# ---------------------------------------------------------------------------
# Variant Lists (Blacklist / Whitelist / On-hold)
# ---------------------------------------------------------------------------

_VL_PRIORITY = {"blacklist": 3, "whitelist": 2, "onhold": 1}

# Chromosome → RefSeq NC accession for HGVS.g construction
_NC_HG38 = {
    "chr1":"NC_000001.11","chr2":"NC_000002.12","chr3":"NC_000003.12",
    "chr4":"NC_000004.12","chr5":"NC_000005.10","chr6":"NC_000006.12",
    "chr7":"NC_000007.14","chr8":"NC_000008.11","chr9":"NC_000009.12",
    "chr10":"NC_000010.11","chr11":"NC_000011.10","chr12":"NC_000012.12",
    "chr13":"NC_000013.11","chr14":"NC_000014.9","chr15":"NC_000015.10",
    "chr16":"NC_000016.10","chr17":"NC_000017.11","chr18":"NC_000018.10",
    "chr19":"NC_000019.10","chr20":"NC_000020.11","chr21":"NC_000021.9",
    "chr22":"NC_000022.11","chrX":"NC_000023.11","chrY":"NC_000024.10",
    "chrM":"NC_012920.1",
}
_NC_HG19 = {
    "chr1":"NC_000001.10","chr2":"NC_000002.11","chr3":"NC_000003.11",
    "chr4":"NC_000004.11","chr5":"NC_000005.9","chr6":"NC_000006.11",
    "chr7":"NC_000007.13","chr8":"NC_000008.10","chr9":"NC_000009.11",
    "chr10":"NC_000010.10","chr11":"NC_000011.9","chr12":"NC_000012.11",
    "chr13":"NC_000013.10","chr14":"NC_000014.8","chr15":"NC_000015.9",
    "chr16":"NC_000016.9","chr17":"NC_000017.10","chr18":"NC_000018.9",
    "chr19":"NC_000019.9","chr20":"NC_000020.10","chr21":"NC_000021.8",
    "chr22":"NC_000022.10","chrX":"NC_000023.10","chrY":"NC_000024.9",
    "chrM":"NC_012920.1",
}


def _norm_chrom(c):
    """Normalize chromosome name for comparison (add 'chr' prefix if absent)."""
    c = (c or "").strip()
    if c and not c.lower().startswith("chr"):
        c = "chr" + c
    return c.lower()


def _build_list_lookup(reference="hg38"):
    """Return (by_position, by_cnumber, by_gene) lookup dicts for fast matching.

    Position entries are filtered to genome == reference OR genome == 'any'.
    cnumber/gene entries always match regardless of reference.
    """
    db = get_db()
    rows = db.execute(
        "SELECT list_type, entry_type, cnumber, chrom, pos, ref, alt, gene, genome FROM variant_lists"
    ).fetchall()

    by_position = {}  # (chrom_norm, pos, ref_u, alt_u) or (chrom_norm, pos, '', '') -> list_type
    by_cnumber  = {}  # cnumber_lower -> list_type
    by_gene     = {}  # GENE_UPPER -> list_type  (gene-level entries)

    for r in rows:
        r = dict_from_row(r)
        lt = r["list_type"]
        p  = _VL_PRIORITY.get(lt, 0)
        et = r.get("entry_type", "")
        genome = (r.get("genome") or "hg38").strip().lower()

        if et == "gene":
            gene_u = (r.get("gene") or "").strip().upper()
            if gene_u:
                if gene_u not in by_gene or p > _VL_PRIORITY.get(by_gene[gene_u], 0):
                    by_gene[gene_u] = lt
        elif et == "cnumber" and (r.get("cnumber") or "").strip():
            key = r["cnumber"].strip().lower()
            if key not in by_cnumber or p > _VL_PRIORITY.get(by_cnumber[key], 0):
                by_cnumber[key] = lt
        else:
            # Position entries: only match if genome matches or 'any'
            if genome not in (reference.lower(), "any"):
                continue
            chrom = _norm_chrom(r.get("chrom") or "")
            pos   = int(r.get("pos") or 0)
            if not chrom or not pos:
                continue
            ref_u = (r.get("ref") or "").strip().upper()
            alt_u = (r.get("alt") or "").strip().upper()
            for key in [(chrom, pos, ref_u, alt_u), (chrom, pos, "", "")]:
                if key not in by_position or p > _VL_PRIORITY.get(by_position[key], 0):
                    by_position[key] = lt

    return by_position, by_cnumber, by_gene


def _get_list_tag(chrom, pos_str, ref, alt, vcf_id, by_position, by_cnumber, by_gene=None, gene="", hgvs_c=""):
    """Return 'blacklist', 'whitelist', 'onhold', or '' for this variant.

    Matching (highest priority wins):
      1. Genomic position  (CHR + POS [+ REF + ALT])
      2. HGVS.c            (c.Number from annotation, or VCF ID)
      3. Gene-level        (all variants of a gene)
    """
    best = ""
    best_p = 0
    by_gene = by_gene or {}

    chrom_n = _norm_chrom(chrom)
    pos = int(pos_str or 0)
    ref_u = (ref or "").strip().upper()
    alt_u = (alt or "").strip().upper()

    # 1. Position match
    for key in [(chrom_n, pos, ref_u, alt_u), (chrom_n, pos, "", "")]:
        lt = by_position.get(key)
        if lt:
            p = _VL_PRIORITY.get(lt, 0)
            if p > best_p:
                best, best_p = lt, p

    # 2. HGVS.c / VCF-ID match
    for cand in [hgvs_c, vcf_id]:
        if not cand or cand in (".", ""):
            continue
        for tok in str(cand).split(";"):
            tok = tok.strip().lower()
            if tok and tok in by_cnumber:
                p = _VL_PRIORITY.get(by_cnumber[tok], 0)
                if p > best_p:
                    best, best_p = by_cnumber[tok], p

    # 3. Gene-level match
    if by_gene and gene:
        gene_u = gene.strip().upper()
        lt = by_gene.get(gene_u)
        if lt:
            p = _VL_PRIORITY.get(lt, 0)
            if p > best_p:
                best, best_p = lt, p

    return best


def _parse_variant_list_file(file_bytes, filename, list_type, skip_header=False):
    """Parse an uploaded xlsx / txt / bed file and return (entries, skipped_rows).

    skip_header: when True, forcibly treat the first row as a header row
                 (ignores auto-detection and always skips row 0).
    """
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "txt"
    now = datetime.now().isoformat()
    entries = []
    skipped_rows = []

    if ext in ("xlsx", "xls"):
        import io
        try:
            import openpyxl
        except ImportError:
            raise ValueError("openpyxl가 설치되어 있지 않습니다 (pip install openpyxl).")
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
        ws = wb.active
        raw_rows = [
            [str(cell or "").strip() for cell in row]
            for row in ws.iter_rows(values_only=True)
        ]
        wb.close()
    elif ext == "bed":
        lines = [
            l.rstrip() for l in file_bytes.decode("utf-8", errors="replace").splitlines()
            if l.strip() and not l.startswith("#")
            and not l.lower().startswith("track") and not l.lower().startswith("browser")
        ]
        for line in lines:
            cols = line.split("\t") if "\t" in line else line.split()
            if len(cols) < 2:
                continue
            chrom = cols[0].strip()
            try:
                pos = int(cols[1]) + 1  # BED 0-based start → 1-based
            except Exception:
                continue
            note = cols[3].strip() if len(cols) > 3 else ""
            entries.append({
                "id": str(uuid.uuid4()), "list_type": list_type,
                "entry_type": "position", "cnumber": "",
                "chrom": chrom, "pos": pos, "ref": "", "alt": "",
                "gene": "", "note": note, "created_at": now, "updated_at": now,
            })
        return entries, []
    else:
        content = file_bytes.decode("utf-8", errors="replace")
        lines = [l.rstrip() for l in content.splitlines() if l.strip() and not l.startswith("#")]
        if not lines:
            return [], []
        sep = "\t" if "\t" in lines[0] else ","
        raw_rows = [l.split(sep) for l in lines]

    if not raw_rows:
        return []

    # Detect or force header row
    HEADER_KEYWORDS = {
        "CNUMBER", "C_NUMBER", "C#", "CNUMBER.", "VARIANT_ID", "VARIANT-ID",
        "VARIANT", "CHROM", "CHR", "CHROMOSOME", "POS", "POSITION", "START",
        "REF", "ALT", "GENE", "GENE_NAME", "NOTE", "COMMENT", "ID",
        "분류", "CATEGORY", "비율", "RATIO", "빈도", "FREQUENCY",
    }

    # Regex to detect position-format variants: e.g. "11-69532129-G-T-snv"
    _POS_VARIANT_RE = re.compile(
        r'^([A-Za-z0-9]+)-(\d+)-([A-Za-z*]+)-([A-Za-z*]+)(?:-\w+)?$'
    )

    def _parse_variant_field(v):
        """Return (entry_type, chrom, pos_int, ref, alt, cnumber) from a Variant field."""
        v = (v or "").strip()
        if not v:
            return None
        m = _POS_VARIANT_RE.match(v)
        if m:
            chrom_raw, pos_str, ref, alt = m.group(1), m.group(2), m.group(3).upper(), m.group(4).upper()
            chrom = chrom_raw if chrom_raw.lower().startswith("chr") else f"chr{chrom_raw}"
            return ("position", chrom, int(pos_str), ref, alt, "")
        return ("cnumber", "", 0, "", "", v)
    first_upper = [c.strip().upper().replace(" ", "_") for c in raw_rows[0]]

    if skip_header:
        has_header = True
    else:
        has_header = any(c in HEADER_KEYWORDS for c in first_upper)

    if has_header:
        header = first_upper
        data_rows = raw_rows[1:]
    else:
        header = None
        data_rows = raw_rows

    def _gi(h, *names):
        for n in names:
            if n in h:
                return h.index(n)
        return -1

    def _gv(row, i):
        return row[i].strip() if i >= 0 and i < len(row) else ""

    if header is not None:
        cn_col  = _gi(header, "CNUMBER", "C_NUMBER", "C#", "CNUMBER.", "VARIANT_ID", "VARIANT-ID", "VARIANT", "ID")
        chr_col = _gi(header, "CHROM", "CHR", "CHROMOSOME")
        pos_col = _gi(header, "POS", "POSITION", "START")
        ref_col = _gi(header, "REF", "REFERENCE")
        alt_col = _gi(header, "ALT", "ALTERNATE")
        gn_col  = _gi(header, "GENE", "GENE_NAME")
        nt_col  = _gi(header, "NOTE", "COMMENT", "DESCRIPTION", "REMARK", "비고")
        cat_col = _gi(header, "분류", "CATEGORY", "CLASS", "TYPE")
        rat_col = _gi(header, "비율", "RATIO")
        freq_col = _gi(header, "빈도", "FREQUENCY", "FREQ")

        skipped_rows = []
        for row_idx, row in enumerate(data_rows, start=2):  # 2 = first data row (row 1 = header)
            if not any(v.strip() for v in row):
                continue  # truly empty row
            cn  = _gv(row, cn_col)
            chm = _gv(row, chr_col)
            ps  = _gv(row, pos_col)
            cat = _gv(row, cat_col)
            rat = _gv(row, rat_col)
            freq = _gv(row, freq_col)
            gene = _gv(row, gn_col)
            note = _gv(row, nt_col)

            # Try to parse Variant column as position format first
            parsed = _parse_variant_field(cn) if cn else None

            if parsed and parsed[0] == "position":
                _, chm, pos_int, ref, alt, _ = parsed
                entries.append({
                    "id": str(uuid.uuid4()), "list_type": list_type,
                    "entry_type": "position", "cnumber": "",
                    "chrom": chm, "pos": pos_int,
                    "ref": ref, "alt": alt,
                    "gene": gene, "note": note,
                    "category": cat, "ratio": rat or freq,
                    "created_at": now, "updated_at": now,
                })
            elif chm and ps:
                try:
                    pos_int = int(float(ps))
                except Exception:
                    pos_int = 0
                entries.append({
                    "id": str(uuid.uuid4()), "list_type": list_type,
                    "entry_type": "position", "cnumber": cn,
                    "chrom": chm, "pos": pos_int,
                    "ref": _gv(row, ref_col).upper(), "alt": _gv(row, alt_col).upper(),
                    "gene": gene, "note": note,
                    "category": cat, "ratio": rat or freq,
                    "created_at": now, "updated_at": now,
                })
            elif cn:
                entries.append({
                    "id": str(uuid.uuid4()), "list_type": list_type,
                    "entry_type": "cnumber", "cnumber": cn,
                    "chrom": chm, "pos": 0,
                    "ref": _gv(row, ref_col).upper(), "alt": _gv(row, alt_col).upper(),
                    "gene": gene, "note": note,
                    "category": cat, "ratio": rat or freq,
                    "created_at": now, "updated_at": now,
                })
            elif gene:
                # Gene-only row: match all variants from this gene
                entries.append({
                    "id": str(uuid.uuid4()), "list_type": list_type,
                    "entry_type": "gene", "cnumber": "",
                    "chrom": "", "pos": 0, "ref": "", "alt": "",
                    "gene": gene, "note": note,
                    "category": cat, "ratio": rat or freq,
                    "created_at": now, "updated_at": now,
                })
            else:
                skipped_rows.append({"row": row_idx, "values": [v for v in row[:6]]})
    else:
        # No header: treat each line as a bare cNumber
        for row in data_rows:
            cn = row[0].strip() if row else ""
            if not cn:
                continue
            entries.append({
                "id": str(uuid.uuid4()), "list_type": list_type,
                "entry_type": "cnumber", "cnumber": cn,
                "chrom": "", "pos": 0, "ref": "", "alt": "", "gene": "",
                "note": row[1].strip() if len(row) > 1 else "",
                "category": "", "ratio": "",
                "created_at": now, "updated_at": now,
            })

    return entries, skipped_rows


# ── API: Variant Lists CRUD ──────────────────────────────────────────────────

@app.route("/api/variant-lists/download/<list_type>")
def api_vl_download(list_type):
    """Download a variant list as xlsx in the standard upload format:
    Columns: Gene, Variant, 분류, 빈도, 비율
    """
    _require_auth()
    if list_type not in ("blacklist", "whitelist", "onhold"):
        return jsonify({"error": "invalid list_type"}), 400
    db = get_db()
    rows = db.execute(
        "SELECT entry_type, cnumber, chrom, pos, ref, alt, gene, category, ratio, note FROM variant_lists WHERE list_type=? ORDER BY created_at DESC",
        (list_type,)
    ).fetchall()

    try:
        import openpyxl
        from io import BytesIO
    except ImportError:
        return jsonify({"error": "openpyxl not installed"}), 500

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = list_type.capitalize()
    headers = ["Gene", "Variant", "분류", "빈도", "비율", "비고"]
    ws.append(headers)

    for r in rows:
        r = dict_from_row(r)
        et = r.get("entry_type", "")
        gene = r.get("gene", "") or ""
        cat  = r.get("category", "") or ""
        ratio = r.get("ratio", "") or ""
        note = r.get("note", "") or ""

        if et == "gene":
            variant = ""
        elif et == "position":
            chrom = (r.get("chrom") or "").replace("chr", "")
            pos   = r.get("pos") or ""
            ref   = r.get("ref") or ""
            alt   = r.get("alt") or ""
            if chrom and pos:
                variant = f"{chrom}-{pos}-{ref}-{alt}" if ref and alt else f"{chrom}-{pos}"
            else:
                variant = r.get("cnumber") or ""
        else:  # cnumber
            variant = r.get("cnumber") or ""

        ws.append([gene, variant, cat, ratio, "", note])

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"{list_type}.xlsx"
    return send_file(buf, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name=filename)


@app.route("/api/variant-lists")
def api_vl_list():
    """GET /api/variant-lists?type=blacklist|whitelist|onhold|longitudinal  (or all if omitted)."""
    list_type = request.args.get("type", "")
    db = get_db()
    if list_type in ("blacklist", "whitelist", "onhold"):
        rows = db.execute(
            "SELECT * FROM variant_lists WHERE list_type=? ORDER BY created_at DESC", (list_type,)
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT * FROM variant_lists ORDER BY list_type, created_at DESC"
        ).fetchall()
    return jsonify([dict_from_row(r) for r in rows])


@app.route("/api/variant-lists", methods=["POST"])
def api_vl_create():
    """Add a single variant-list entry."""
    uid = session.get("user_id")
    if not uid:
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    data = request.json or {}
    list_type = data.get("list_type", "")
    if list_type not in ("blacklist", "whitelist", "onhold"):
        return jsonify({"success": False, "error": "list_type must be blacklist/whitelist/onhold"}), 400
    entry_type = data.get("entry_type", "position")
    if entry_type not in ("cnumber", "position", "gene"):
        return jsonify({"success": False, "error": "entry_type must be cnumber/position/gene"}), 400

    # genome: 'any' for reference-independent types, else 'hg38'/'hg19'
    if entry_type in ("cnumber", "gene"):
        genome = "any"
    else:
        genome = data.get("genome", "hg38")
        if genome not in ("hg38", "hg19", "any"):
            genome = "hg38"

    now = datetime.now().isoformat()
    vid = str(uuid.uuid4())
    db = get_db()
    db.execute(
        """INSERT INTO variant_lists
           (id, list_type, entry_type, cnumber, chrom, pos, ref, alt, gene, note,
            category, ratio, genome, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            vid, list_type, entry_type,
            (data.get("cnumber") or "").strip(),
            (data.get("chrom") or "").strip(),
            int(data.get("pos") or 0),
            (data.get("ref") or "").strip().upper(),
            (data.get("alt") or "").strip().upper(),
            (data.get("gene") or "").strip(),
            (data.get("note") or "").strip(),
            (data.get("category") or "").strip(),
            (data.get("ratio") or "").strip(),
            genome,
            now, now,
        ),
    )
    db.commit()
    return jsonify({"success": True, "id": vid})


@app.route("/api/variant-lists/<entry_id>", methods=["PUT"])
def api_vl_update(entry_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    db = get_db()
    row = db.execute("SELECT id FROM variant_lists WHERE id=?", (entry_id,)).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Not found"}), 404
    data = request.json or {}
    now = datetime.now().isoformat()
    editable = ["list_type", "entry_type", "cnumber", "chrom", "pos", "ref", "alt", "gene", "note", "category", "ratio", "genome"]
    sets = ["updated_at=?"]
    params = [now]
    for col in editable:
        if col in data:
            val = data[col]
            if col in ("ref", "alt") and isinstance(val, str):
                val = val.upper()
            if col == "pos":
                val = int(val or 0)
            if col == "genome" and val not in ("hg38", "hg19", "any"):
                val = "hg38"
            sets.append(f"{col}=?")
            params.append(val)
    params.append(entry_id)
    db.execute(f"UPDATE variant_lists SET {', '.join(sets)} WHERE id=?", params)
    db.commit()
    return jsonify({"success": True})


@app.route("/api/variant-lists/<entry_id>", methods=["DELETE"])
def api_vl_delete(entry_id):
    uid = session.get("user_id")
    if not uid:
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    db = get_db()
    db.execute("DELETE FROM variant_lists WHERE id=?", (entry_id,))
    db.commit()
    return jsonify({"success": True})


@app.route("/api/variant-lists/upload", methods=["POST"])
def api_vl_upload():
    """Upload an xlsx / txt / bed file and bulk-insert entries."""
    uid = session.get("user_id")
    if not uid:
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    list_type = request.form.get("list_type", "")
    if list_type not in ("blacklist", "whitelist", "onhold"):
        return jsonify({"success": False, "error": "list_type must be blacklist/whitelist/onhold"}), 400
    skip_header = request.form.get("skip_header", "false").lower() in ("true", "1", "yes")
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"success": False, "error": "파일이 전달되지 않았습니다."}), 400
    file_bytes = f.read()
    try:
        entries, skipped = _parse_variant_list_file(file_bytes, f.filename, list_type, skip_header=skip_header)
    except Exception as e:
        return jsonify({"success": False, "error": f"파일 파싱 오류: {e}"}), 400
    if not entries:
        return jsonify({"success": False, "error": "파싱된 항목이 없습니다. 파일 형식을 확인해주세요."}), 400
    # Ensure category/ratio keys exist (older entries from bed/txt may lack them)
    for e in entries:
        e.setdefault("category", "")
        e.setdefault("ratio", "")
    db = get_db()
    db.executemany(
        """INSERT OR IGNORE INTO variant_lists
           (id, list_type, entry_type, cnumber, chrom, pos, ref, alt, gene, note,
            category, ratio, created_at, updated_at)
           VALUES (:id,:list_type,:entry_type,:cnumber,:chrom,:pos,:ref,:alt,:gene,:note,
                   :category,:ratio,:created_at,:updated_at)""",
        entries,
    )
    db.commit()
    return jsonify({"success": True, "inserted": len(entries), "skipped": skipped})


# ---------------------------------------------------------------------------
# RNA-seq Interactive Analysis API
# ---------------------------------------------------------------------------

@app.route("/api/rna/gene_search")
def api_rna_gene_search():
    """Search for a gene in the expression summary of a sample."""
    sample = request.args.get("sample", "").strip()
    query = request.args.get("q", "").strip().upper()
    if not sample or not query:
        return jsonify({"error": "sample and q parameters required"}), 400

    summary_path = ""
    for root in _find_sample_results_roots(sample):
        p = os.path.join(root, "expression_plots", f"{sample}_expression_summary.tsv")
        if os.path.isfile(p):
            summary_path = p
            break
    if not summary_path:
        return jsonify({"error": "Expression summary not found"}), 404

    try:
        import csv as _csv
        results = []
        with open(summary_path, "r") as fh:
            reader = _csv.DictReader(fh, delimiter="\t")
            for row in reader:
                gene_id = (row.get("gene_id") or "").upper()
                gene_sym = (row.get("gene_symbol") or "").upper()
                if query in gene_id or query in gene_sym:
                    results.append({
                        "gene_id": row.get("gene_id", ""),
                        "gene_symbol": row.get("gene_symbol", ""),
                        "count": float(row.get("count", 0)),
                        "CPM": float(row.get("CPM", 0)),
                        "TPM": float(row.get("TPM", 0)),
                        "log2CPM": float(row.get("log2CPM", 0)),
                    })
                    if len(results) >= 50:
                        break
        return jsonify({"results": results, "total": len(results)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/rna/expression_data")
def api_rna_expression_data():
    """Return expression data for a specific gene across all samples or for a single sample."""
    sample = request.args.get("sample", "").strip()
    gene_id = request.args.get("gene_id", "").strip()
    gene_symbol = request.args.get("gene_symbol", "").strip()
    if not sample:
        return jsonify({"error": "sample parameter required"}), 400
    if not gene_id and not gene_symbol:
        return jsonify({"error": "gene_id or gene_symbol parameter required"}), 400

    summary_path = ""
    for root in _find_sample_results_roots(sample):
        p = os.path.join(root, "expression_plots", f"{sample}_expression_summary.tsv")
        if os.path.isfile(p):
            summary_path = p
            break
    if not summary_path:
        return jsonify({"error": "Expression summary not found"}), 404

    try:
        import csv as _csv
        gene_data = None
        with open(summary_path, "r") as fh:
            reader = _csv.DictReader(fh, delimiter="\t")
            for row in reader:
                row_gene_id = (row.get("gene_id") or "").upper()
                row_gene_sym = (row.get("gene_symbol") or "").upper()
                if (gene_id and gene_id.upper() in row_gene_id) or \
                   (gene_symbol and gene_symbol.upper() == row_gene_sym):
                    gene_data = {
                        "gene_id": row.get("gene_id", ""),
                        "gene_symbol": row.get("gene_symbol", ""),
                        "count": float(row.get("count", 0)),
                        "CPM": float(row.get("CPM", 0)),
                        "TPM": float(row.get("TPM", 0)),
                        "log2CPM": float(row.get("log2CPM", 0)),
                        "length": int(row.get("length", 0)),
                    }
                    break
        if gene_data is None:
            return jsonify({"error": "Gene not found"}), 404
        return jsonify({"gene": gene_data, "sample": sample})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/rna/gene_expression_across_samples")
def api_rna_gene_expression_across_samples():
    """
    Return expression values (TPM, CPM, count) for a specific gene
    across ALL completed RNA samples, enabling cross-sample comparison.
    """
    gene_query = request.args.get("gene", "").strip().upper()
    metric = request.args.get("metric", "TPM")  # TPM | CPM | count | log2CPM
    if not gene_query:
        return jsonify({"error": "gene parameter required"}), 400
    if metric not in ("TPM", "CPM", "count", "log2CPM"):
        metric = "TPM"

    summary_files = _expression_summary_paths()

    results = []
    for fpath in summary_files:
        parts = fpath.replace("\\", "/").split("/")
        # path: ... / <sample> / expression_plots / <sample>_expression_summary.tsv
        sample_name = parts[-3]
        try:
            import csv as _csv
            with open(fpath, "r") as fh:
                reader = _csv.DictReader(fh, delimiter="\t")
                for row in reader:
                    gid = (row.get("gene_id") or "").upper()
                    gsym = (row.get("gene_symbol") or "").upper()
                    # Match by symbol (exact) or ID (contains)
                    if gene_query == gsym or gene_query in gid:
                        results.append({
                            "sample": sample_name,
                            "gene_id": row.get("gene_id", ""),
                            "gene_symbol": row.get("gene_symbol", ""),
                            "count": float(row.get("count", 0) or 0),
                            "CPM": float(row.get("CPM", 0) or 0),
                            "TPM": float(row.get("TPM", 0) or 0),
                            "log2CPM": float(row.get("log2CPM", 0) or 0),
                            "length": int(row.get("length", 0) or 0),
                        })
                        break  # one match per sample
        except Exception:
            continue

    if not results:
        return jsonify({"error": f"Gene '{gene_query}' not found in any sample", "samples": []}), 404

    # Sort by sample name
    results.sort(key=lambda x: x["sample"])
    return jsonify({
        "gene": results[0]["gene_symbol"] or results[0]["gene_id"],
        "gene_id": results[0]["gene_id"],
        "metric": metric,
        "samples": results,
        "total_samples": len(results),
    })


@app.route("/api/rna/multi_gene_expression")
def api_rna_multi_gene_expression():
    """
    Return expression values for multiple genes in a single sample.
    Used for gene group / pathway comparison.
    Query params:
      sample  : sample name
      genes   : comma-separated gene symbols or IDs
      metric  : TPM | CPM | count | log2CPM (default TPM)
    """
    sample = request.args.get("sample", "").strip()
    genes_raw = request.args.get("genes", "").strip()
    metric = request.args.get("metric", "TPM")
    if not sample or not genes_raw:
        return jsonify({"error": "sample and genes parameters required"}), 400
    if metric not in ("TPM", "CPM", "count", "log2CPM"):
        metric = "TPM"

    gene_list = [g.strip().upper() for g in genes_raw.split(",") if g.strip()]

    summary_path = ""
    for root in _find_sample_results_roots(sample):
        p = os.path.join(root, "expression_plots", f"{sample}_expression_summary.tsv")
        if os.path.isfile(p):
            summary_path = p
            break
    if not summary_path:
        return jsonify({"error": "Expression summary not found"}), 404

    try:
        import csv as _csv
        found = {}
        with open(summary_path, "r") as fh:
            reader = _csv.DictReader(fh, delimiter="\t")
            for row in reader:
                gid = (row.get("gene_id") or "").upper()
                gsym = (row.get("gene_symbol") or "").upper()
                for q in gene_list:
                    if q == gsym or q in gid:
                        found[q] = {
                            "query": q,
                            "gene_id": row.get("gene_id", ""),
                            "gene_symbol": row.get("gene_symbol", ""),
                            "count": float(row.get("count", 0) or 0),
                            "CPM": float(row.get("CPM", 0) or 0),
                            "TPM": float(row.get("TPM", 0) or 0),
                            "log2CPM": float(row.get("log2CPM", 0) or 0),
                        }
                        break

        # Fill missing genes with zeros
        results = []
        for q in gene_list:
            if q in found:
                results.append(found[q])
            else:
                results.append({"query": q, "gene_id": "", "gene_symbol": q,
                                 "count": 0, "CPM": 0, "TPM": 0, "log2CPM": 0})

        return jsonify({"sample": sample, "metric": metric, "genes": results})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/rna/all_samples")
def api_rna_all_samples():
    """Return list of all RNA samples that have expression summary files."""
    files = _expression_summary_paths()
    samples = []
    seen = set()
    for f in files:
        parts = f.replace("\\", "/").split("/")
        if len(parts) >= 3:
            sample_name = parts[-3]
            if sample_name not in seen:
                seen.add(sample_name)
                samples.append(sample_name)
    return jsonify({"samples": samples, "total": len(samples)})


@app.route("/api/rna/rseqc_data")
def api_rna_rseqc_data():
    """Return parsed RSeQC results for a sample."""
    sample = request.args.get("sample", "").strip()
    if not sample:
        return jsonify({"error": "sample parameter required"}), 400

    rseqc_dir = None
    for root in _find_sample_results_roots(sample):
        p = os.path.join(root, "QC_report", "rseqc")
        if os.path.isdir(p):
            rseqc_dir = p
            break
    result = {"sample": sample}
    if not rseqc_dir:
        return jsonify(result)

    # infer_experiment
    infer_path = os.path.join(rseqc_dir, f"{sample}_infer_experiment.txt")
    if os.path.isfile(infer_path):
        try:
            with open(infer_path, "r") as fh:
                result["infer_experiment"] = fh.read()
        except Exception:
            pass

    # read_distribution
    read_dist_path = os.path.join(rseqc_dir, f"{sample}_read_distribution.txt")
    if os.path.isfile(read_dist_path):
        try:
            with open(read_dist_path, "r") as fh:
                result["read_distribution"] = fh.read()
        except Exception:
            pass

    # TIN summary
    tin_candidates = glob.glob(os.path.join(rseqc_dir, "*.summary.txt"))
    if tin_candidates:
        try:
            with open(tin_candidates[0], "r") as fh:
                result["tin_summary"] = fh.read()
        except Exception:
            pass

    return jsonify(result)


# ---------------------------------------------------------------------------
# RNA-seq DESeq2 & Pathway Analysis API
# ---------------------------------------------------------------------------

DEG_DIR = os.path.join(RESULTS_DIR, "..", "Differential_Expression")  # relative to RESULTS_DIR
PATHWAY_DIR = os.path.join(RESULTS_DIR, "..", "Pathway_Analysis")


@app.route("/api/rna/deseq2_results")
def api_rna_deseq2_results():
    """Return DESeq2 differential expression results."""
    page = int(request.args.get("page", 1))
    per_page = int(request.args.get("per_page", 100))
    sig_only = request.args.get("sig_only", "false").lower() == "true"
    sort_by = request.args.get("sort_by", "padj")  # padj | log2FoldChange | baseMean

    # Search in RESULTS_DIR parent (pipeline outdir)
    outdir = RESULTS_DIR
    deg_candidates = [
        os.path.join(outdir, "Differential_Expression", "deseq2_results.tsv"),
        os.path.join(os.path.dirname(outdir), "Differential_Expression", "deseq2_results.tsv"),
    ]
    results_path = next((p for p in deg_candidates if os.path.isfile(p)), None)

    if not results_path:
        return jsonify({"error": "DESeq2 results not found. Run pipeline with >= 2 samples."}), 404

    try:
        import csv as _csv
        rows = []
        with open(results_path, "r") as fh:
            reader = _csv.DictReader(fh, delimiter="\t")
            for row in reader:
                try:
                    row["padj"] = float(row.get("padj") or "nan")
                    row["log2FoldChange"] = float(row.get("log2FoldChange") or "nan")
                    row["baseMean"] = float(row.get("baseMean") or "nan")
                    row["pvalue"] = float(row.get("pvalue") or "nan")
                except ValueError:
                    pass
                rows.append(row)

        if sig_only:
            rows = [r for r in rows if isinstance(r.get("padj"), float)
                    and r["padj"] < 0.05
                    and abs(r.get("log2FoldChange", 0)) > 1]

        # Sort
        import math
        rows.sort(key=lambda r: (math.isnan(r.get(sort_by, float("nan"))) if isinstance(r.get(sort_by), float) else True,
                                  r.get(sort_by, float("inf"))))

        total = len(rows)
        start = (page - 1) * per_page
        end = start + per_page
        page_rows = rows[start:end]

        return jsonify({
            "total": total,
            "page": page,
            "per_page": per_page,
            "results": page_rows,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/rna/deseq2_plots")
def api_rna_deseq2_plots():
    """Return available DESeq2 plot file paths."""
    outdir = RESULTS_DIR
    deg_dir_candidates = [
        os.path.join(outdir, "Differential_Expression"),
        os.path.join(os.path.dirname(outdir), "Differential_Expression"),
    ]
    deg_dir = next((d for d in deg_dir_candidates if os.path.isdir(d)), None)
    if not deg_dir:
        return jsonify({"plots": [], "has_interactive": False})

    png_files = glob.glob(os.path.join(deg_dir, "*.png"))
    html_files = glob.glob(os.path.join(deg_dir, "*.html"))

    plots = [os.path.relpath(p, RESULTS_DIR) for p in sorted(png_files)]
    interactive = [os.path.relpath(p, RESULTS_DIR) for p in sorted(html_files)]

    return jsonify({
        "plots": plots,
        "interactive": interactive,
        "has_interactive": len(interactive) > 0,
        "deg_dir": deg_dir,
    })


@app.route("/api/rna/pathway_results")
def api_rna_pathway_results():
    """Return GO/KEGG pathway enrichment results."""
    pathway_type = request.args.get("type", "go")  # go | kegg
    page = int(request.args.get("page", 1))
    per_page = int(request.args.get("per_page", 50))

    outdir = RESULTS_DIR
    pw_dir_candidates = [
        os.path.join(outdir, "Pathway_Analysis"),
        os.path.join(os.path.dirname(outdir), "Pathway_Analysis"),
    ]
    pw_dir = next((d for d in pw_dir_candidates if os.path.isdir(d)), None)

    if not pw_dir:
        return jsonify({"error": "Pathway analysis results not found."}), 404

    fname = "go_enrichment.tsv" if pathway_type == "go" else "kegg_enrichment.tsv"
    fpath = os.path.join(pw_dir, fname)

    if not os.path.isfile(fpath) or os.path.getsize(fpath) == 0:
        return jsonify({"results": [], "total": 0, "message": f"No {pathway_type.upper()} enrichment results."})

    try:
        import csv as _csv
        rows = []
        with open(fpath, "r") as fh:
            reader = _csv.DictReader(fh, delimiter="\t")
            for row in reader:
                try:
                    row["pvalue"] = float(row.get("pvalue") or "nan")
                    row["p.adjust"] = float(row.get("p.adjust") or "nan")
                    row["qvalue"] = float(row.get("qvalue") or "nan")
                except ValueError:
                    pass
                rows.append(row)

        total = len(rows)
        start = (page - 1) * per_page
        page_rows = rows[start:start + per_page]

        return jsonify({"total": total, "page": page, "per_page": per_page, "results": page_rows})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/rna/pathway_plots")
def api_rna_pathway_plots():
    """Return available pathway analysis plot file paths."""
    outdir = RESULTS_DIR
    pw_dir_candidates = [
        os.path.join(outdir, "Pathway_Analysis"),
        os.path.join(os.path.dirname(outdir), "Pathway_Analysis"),
    ]
    pw_dir = next((d for d in pw_dir_candidates if os.path.isdir(d)), None)
    if not pw_dir:
        return jsonify({"plots": []})

    png_files = glob.glob(os.path.join(pw_dir, "*.png"))
    plots = [os.path.relpath(p, RESULTS_DIR) for p in sorted(png_files)]
    return jsonify({"plots": plots})


@app.route("/api/rna/upload_design", methods=["POST"])
def api_rna_upload_design():
    """
    Upload a sample design CSV for DESeq2 group comparison.
    Format: sample,condition (header required)
    Saves to RESULTS_DIR/design.csv
    """
    if "file" not in request.files:
        return jsonify({"success": False, "error": "No file provided"}), 400
    f = request.files["file"]
    if not f.filename.endswith(".csv"):
        return jsonify({"success": False, "error": "Only CSV files accepted"}), 400
    try:
        content = f.read().decode("utf-8")
        lines = [l.strip() for l in content.splitlines() if l.strip()]
        if not lines or "sample" not in lines[0].lower():
            return jsonify({"success": False, "error": "CSV must have header: sample,condition"}), 400
        dest = os.path.join(RESULTS_DIR, "design.csv")
        with open(dest, "w") as fh:
            fh.write(content)
        return jsonify({"success": True, "message": f"Design saved to {dest}", "rows": len(lines) - 1})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
init_db()

if __name__ == "__main__":
    for d in [FASTQ_DIR, RESULTS_DIR, LOG_DIR]:
        os.makedirs(d, exist_ok=True)
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
