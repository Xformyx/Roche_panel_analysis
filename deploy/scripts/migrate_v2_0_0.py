#!/usr/bin/env python3
"""Idempotent Roche_nxt database migration for version 2.0.0."""

import argparse
import json
import os
import sqlite3
import sys
import uuid
from datetime import datetime


MIGRATION_ID = "2.0.0_services_cases"

SERVICES = (
    ("hematology", "Hematology", "혈액암", "혈액암 패널",
     "Blood cancer panel for AML, MDS, MPN, ALL and MM",
     "AML, MDS, MPN, ALL, MM 등 혈액 질환의 변이를 분석합니다.",
     "#EF4444", "droplet", "exome", "exome", 0, 1, 1),
    ("lymphoma", "Lymphoma", "림프종", "림프종 패널",
     "Somatic, germline and longitudinal cfDNA follow-up analysis",
     "Somatic, Germline과 cfDNA Longitudinal follow-up 분석을 지원합니다.",
     "#0F9F8F", "network", "exome", "lymphoma", 1, 1, 2),
    ("oncology", "Oncology", "종양", "종양 패널",
     "BRCA genetic testing and other cancer panel analyses",
     "BRCA 유전자 검사를 통해 변이 여부를 확인합니다.",
     "#7C3AED", "target", "exome", "exome", 0, 1, 3),
    ("hereditary", "Hereditary", "유전질환", "유전성 질환 패널",
     "Germline variant analysis for hereditary diseases",
     "Germline 변이를 분석하여 유전성 질환을 확인합니다.",
     "#D89B24", "dna", "exome", "exome", 0, 1, 4),
    ("rna", "RNA 분석", "RNA 분석", "RNAseq 패널",
     "RNA expression and fusion analysis using the RNAseq pipeline",
     "RNA 발현과 Fusion을 RNAseq 파이프라인으로 분석합니다.",
     "#0891B2", "network", "rna", "rna", 0, 0, 5),
)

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
    "la_vaf_threshold": "0.1", "la_n_sim": "10000",
    "la_blist_type": "variant", "rna_star_index": "", "rna_gtf": "",
    "rna_bed12": "",
    "rna_fastp_options": "-g -W 5 -q 20 -u 40 -x -3 -l 50 -c",
    "rna_ctat_lib": "",
}

SERVICE_PRESET_OVERRIDES = {
    "hematology": {"reference": "hg38", "af_threshold": 0.005, "use_umi": True},
    "lymphoma": {"reference": "hg19", "af_threshold": 0.005, "use_umi": True},
    "oncology": {"reference": "hg38", "af_threshold": 0.2, "use_umi": False},
    "hereditary": {"reference": "hg38", "af_threshold": 0.2, "use_umi": False},
    "rna": {"reference": "hg38", "af_threshold": 0.005, "use_umi": False},
}

ORDER_COLUMNS = (
    ("service_id", "TEXT DEFAULT 'lymphoma'"),
    ("preset_id", "TEXT DEFAULT ''"),
    ("preset_name", "TEXT DEFAULT ''"),
    ("preset_snapshot", "TEXT DEFAULT ''"),
    ("case_id", "TEXT DEFAULT ''"),
    ("specimen_role", "TEXT DEFAULT ''"),
    ("followup_sequence", "INTEGER"),
    ("collected_at", "TEXT DEFAULT ''"),
    ("bam_archive_path", "TEXT DEFAULT ''"),
    ("bam_archive_status", "TEXT DEFAULT ''"),
    ("bam_archive_error", "TEXT DEFAULT ''"),
)


def table_exists(conn, table):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def column_names(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def setting_values(conn):
    if not table_exists(conn, "settings"):
        return {}
    return dict(conn.execute("SELECT key, value FROM settings"))


def default_preset_config(conn, service_id):
    config = dict(PRESET_DEFAULTS)
    settings = setting_values(conn)
    for key in config:
        if key in settings:
            config[key] = settings[key]
    config["reference"] = settings.get("default_reference", config["reference"])
    try:
        config["af_threshold"] = float(
            settings.get("default_af_threshold", config["af_threshold"])
        )
    except (TypeError, ValueError):
        config["af_threshold"] = PRESET_DEFAULTS["af_threshold"]
    config["use_umi"] = str(
        settings.get("enable_umi", config["use_umi"])
    ).lower() in ("true", "1", "yes", "on", "y")
    config.update(SERVICE_PRESET_OVERRIDES[service_id])
    return config


def migrate(conn):
    if not table_exists(conn, "orders"):
        raise RuntimeError("orders table not found; this is not a Roche_nxt installation DB")

    now = datetime.now().isoformat()
    schema_statements = (
        """CREATE TABLE IF NOT EXISTS schema_migrations (
            id TEXT PRIMARY KEY, applied_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS services (
            id TEXT PRIMARY KEY, name_en TEXT NOT NULL, name_ko TEXT DEFAULT '',
            subtitle_ko TEXT DEFAULT '', description_en TEXT DEFAULT '',
            description_ko TEXT DEFAULT '', color TEXT DEFAULT '#2563EB',
            icon TEXT DEFAULT 'target', panel_type TEXT NOT NULL DEFAULT 'exome',
            workflow_type TEXT NOT NULL DEFAULT 'exome',
            supports_longitudinal INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            display_order INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS service_presets (
            id TEXT PRIMARY KEY, service_id TEXT NOT NULL, name TEXT NOT NULL,
            is_default INTEGER NOT NULL DEFAULT 0, config_json TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS analysis_cases (
            id TEXT PRIMARY KEY, service_id TEXT NOT NULL,
            analysis_mode TEXT NOT NULL, chart_number TEXT NOT NULL,
            patient_name TEXT DEFAULT '', patient_dob TEXT DEFAULT '',
            diagnosis TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            created_by TEXT DEFAULT ''
        )""",
    )
    for statement in schema_statements:
        conn.execute(statement)

    existing_columns = column_names(conn, "orders")
    for name, definition in ORDER_COLUMNS:
        if name not in existing_columns:
            conn.execute(f"ALTER TABLE orders ADD COLUMN {name} {definition}")

    conn.execute(
        "UPDATE orders SET service_id='lymphoma' "
        "WHERE service_id IS NULL OR TRIM(service_id)=''"
    )
    conn.execute("UPDATE orders SET service_id='oncology' WHERE service_id='brca'")
    conn.execute(
        "UPDATE orders SET service_id='lymphoma' WHERE service_id='lymphoma_mrd'"
    )

    # BRCA was renamed to Oncology. Do not overwrite an existing Oncology preset.
    if not conn.execute(
        "SELECT 1 FROM service_presets WHERE service_id='oncology' LIMIT 1"
    ).fetchone():
        conn.execute(
            "UPDATE service_presets SET service_id='oncology' WHERE service_id='brca'"
        )
    else:
        conn.execute("DELETE FROM service_presets WHERE service_id='brca'")

    # Repair the early preview migration that classified Lymphoma MRD as Hematology.
    legacy_mrd = conn.execute(
        "SELECT id, service_id, name, config_json FROM service_presets "
        "WHERE service_id IN ('lymphoma_mrd','hematology')"
    ).fetchall()
    for preset_id, old_service, old_name, raw_config in legacy_mrd:
        try:
            config = json.loads(raw_config or "{}")
            is_mrd = old_service == "lymphoma_mrd" or (
                old_service == "hematology"
                and old_name == "Default"
                and config.get("reference") == "hg19"
                and float(config.get("af_threshold", -1)) == 0.001
            )
        except (TypeError, ValueError, json.JSONDecodeError):
            is_mrd = old_service == "lymphoma_mrd"
        if not is_mrd:
            continue
        duplicate = conn.execute(
            "SELECT id FROM service_presets "
            "WHERE service_id='lymphoma' AND name='MRD Default' AND id<>?",
            (preset_id,),
        ).fetchone()
        if duplicate:
            conn.execute("DELETE FROM service_presets WHERE id=?", (preset_id,))
        else:
            conn.execute(
                "UPDATE service_presets SET service_id='lymphoma', "
                "name='MRD Default', is_default=0, updated_at=? WHERE id=?",
                (now, preset_id),
            )

    for service in SERVICES:
        conn.execute(
            """INSERT OR IGNORE INTO services
               (id, name_en, name_ko, subtitle_ko, description_en, description_ko,
                color, icon, panel_type, workflow_type, supports_longitudinal,
                is_active, display_order, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (*service[:11], service[11], service[12], now, now),
        )

    # Every built-in service must have one default preset. MRD is an additional
    # non-default Lymphoma preset, not Hematology's default.
    for service_id, *_ in SERVICES:
        default_row = conn.execute(
            "SELECT id FROM service_presets "
            "WHERE service_id=? AND is_default=1 LIMIT 1", (service_id,)
        ).fetchone()
        if default_row:
            continue
        config = default_preset_config(conn, service_id)
        existing = conn.execute(
            "SELECT id FROM service_presets WHERE service_id=? AND name='Default'",
            (service_id,),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE service_presets SET is_default=1, updated_at=? WHERE id=?",
                (now, existing[0]),
            )
        else:
            conn.execute(
                """INSERT INTO service_presets
                   (id, service_id, name, is_default, config_json, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?)""",
                ("preset-" + uuid.uuid4().hex, service_id, "Default", 1,
                 json.dumps(config, ensure_ascii=False, sort_keys=True), now, now),
            )

    index_statements = (
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_service_presets_name "
        "ON service_presets(service_id, name)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_service_presets_default "
        "ON service_presets(service_id) WHERE is_default=1",
        "CREATE INDEX IF NOT EXISTS idx_analysis_cases_service "
        "ON analysis_cases(service_id, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_analysis_cases_chart "
        "ON analysis_cases(chart_number)",
        "CREATE INDEX IF NOT EXISTS idx_orders_case_role "
        "ON orders(case_id, specimen_role, followup_sequence)",
    )
    for statement in index_statements:
        conn.execute(statement)
    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (id, applied_at) VALUES (?, ?)",
        (MIGRATION_ID, now),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="Path to orders_nxt.db")
    parser.add_argument(
        "--backup", help="Optional pre-migration SQLite backup path (must not exist)"
    )
    args = parser.parse_args()
    db_path = os.path.abspath(args.db)
    if not os.path.isfile(db_path):
        parser.error(f"database does not exist: {db_path}")

    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        if args.backup:
            backup_path = os.path.abspath(args.backup)
            if os.path.exists(backup_path):
                raise RuntimeError(f"backup already exists: {backup_path}")
            os.makedirs(os.path.dirname(backup_path), exist_ok=True)
            backup_conn = sqlite3.connect(backup_path)
            try:
                conn.backup(backup_conn)
                if backup_conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise RuntimeError("backup integrity_check failed")
            finally:
                backup_conn.close()
            print(f"Backup created: {backup_path}")
        conn.execute("BEGIN IMMEDIATE")
        migrate(conn)
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"integrity_check failed: {integrity}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    print(f"Migration {MIGRATION_ID} complete: {db_path}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Migration failed: {exc}", file=sys.stderr)
        sys.exit(1)
