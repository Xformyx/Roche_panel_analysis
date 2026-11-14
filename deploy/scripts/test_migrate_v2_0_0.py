import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("migrate_v2_0_0.py")


class MigrationV200Test(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tempdir.name) / "orders_nxt.db"
        conn = sqlite3.connect(self.db_path)
        conn.executescript("""
            CREATE TABLE orders (
                id TEXT PRIMARY KEY,
                order_name TEXT NOT NULL,
                sample_name TEXT NOT NULL,
                r1_fastq TEXT NOT NULL,
                r2_fastq TEXT NOT NULL,
                service_id TEXT DEFAULT ''
            );
            CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE service_presets (
                id TEXT PRIMARY KEY,
                service_id TEXT NOT NULL,
                name TEXT NOT NULL,
                is_default INTEGER NOT NULL DEFAULT 0,
                config_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
        """)
        conn.executemany(
            "INSERT INTO orders VALUES (?,?,?,?,?,?)",
            [
                ("o1", "legacy-empty", "s1", "r1", "r2", ""),
                ("o2", "legacy-brca", "s2", "r1", "r2", "brca"),
                ("o3", "legacy-mrd", "s3", "r1", "r2", "lymphoma_mrd"),
                ("o4", "custom", "s4", "r1", "r2", "hospital-custom"),
            ],
        )
        now = "2026-01-01T00:00:00"
        conn.execute(
            "INSERT INTO service_presets VALUES (?,?,?,?,?,?,?)",
            ("old-mrd", "hematology", "Default", 1,
             json.dumps({"reference": "hg19", "af_threshold": 0.001}),
             now, now),
        )
        conn.commit()
        conn.close()

    def tearDown(self):
        self.tempdir.cleanup()

    def run_migration(self, backup=None):
        command = [sys.executable, str(SCRIPT), "--db", str(self.db_path)]
        if backup:
            command.extend(["--backup", str(backup)])
        subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
        )

    def test_migration_is_idempotent_and_preserves_orders(self):
        backup_path = Path(self.tempdir.name) / "pre_v2.db"
        self.run_migration(backup=backup_path)
        self.run_migration()

        backup_conn = sqlite3.connect(backup_path)
        self.assertEqual(
            backup_conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 4
        )
        self.assertNotIn(
            "case_id", {row[1] for row in backup_conn.execute("PRAGMA table_info(orders)")}
        )
        self.assertEqual(
            backup_conn.execute("PRAGMA integrity_check").fetchone()[0], "ok"
        )
        backup_conn.close()

        conn = sqlite3.connect(self.db_path)
        services = {
            row[0] for row in conn.execute(
                "SELECT id FROM services WHERE is_active=1"
            )
        }
        self.assertEqual(
            services, {"hematology", "lymphoma", "oncology", "hereditary"}
        )
        mapped = dict(conn.execute("SELECT id, service_id FROM orders"))
        self.assertEqual(mapped["o1"], "lymphoma")
        self.assertEqual(mapped["o2"], "oncology")
        self.assertEqual(mapped["o3"], "lymphoma")
        self.assertEqual(mapped["o4"], "hospital-custom")
        self.assertEqual(len(mapped), 4)

        order_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(orders)")
        }
        self.assertTrue({
            "preset_id", "preset_name", "preset_snapshot", "case_id",
            "specimen_role", "followup_sequence", "collected_at",
            "bam_archive_path", "bam_archive_status", "bam_archive_error",
        }.issubset(order_columns))

        defaults = dict(conn.execute(
            "SELECT service_id, COUNT(*) FROM service_presets "
            "WHERE is_default=1 GROUP BY service_id"
        ))
        self.assertEqual(defaults, {
            "hematology": 1, "lymphoma": 1, "oncology": 1, "hereditary": 1,
            "rna": 1,
        })
        mrd = conn.execute(
            "SELECT service_id, name, is_default FROM service_presets "
            "WHERE id='old-mrd'"
        ).fetchone()
        self.assertEqual(mrd, ("lymphoma", "MRD Default", 0))
        hematology_config = json.loads(conn.execute(
            "SELECT config_json FROM service_presets "
            "WHERE service_id='hematology' AND is_default=1"
        ).fetchone()[0])
        self.assertEqual(hematology_config["reference"], "hg38")

        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0], 1
        )
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        conn.close()

    def test_failure_rolls_back_entire_schema_change(self):
        conn = sqlite3.connect(self.db_path)
        now = "2026-01-01T00:00:00"
        for preset_id, name in (("dup-1", "First"), ("dup-2", "Second")):
            conn.execute(
                "INSERT INTO service_presets VALUES (?,?,?,?,?,?,?)",
                (preset_id, "lymphoma", name, 1, "{}", now, now),
            )
        conn.commit()
        conn.close()

        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--db", str(self.db_path)],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)

        conn = sqlite3.connect(self.db_path)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(orders)")}
        self.assertNotIn("case_id", columns)
        self.assertEqual(
            conn.execute("SELECT service_id FROM orders WHERE id='o2'").fetchone()[0],
            "brca",
        )
        self.assertIsNone(conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='services'"
        ).fetchone())
        conn.close()


if __name__ == "__main__":
    unittest.main()
