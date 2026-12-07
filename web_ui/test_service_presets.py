import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

_IMPORT_DB = tempfile.TemporaryDirectory(prefix="roche-nxt-service-import-")
os.environ["ROCHE_NXT_DIR"] = _IMPORT_DB.name
os.environ["ENABLE_DASH"] = "0"
sys.path.insert(0, os.path.dirname(__file__))
import app as target


class ServicePresetApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_db = target.DB_FILE
        self.original_results_dir = target.RESULTS_DIR
        self.original_archive_dir = target.BAM_ARCHIVE_DIR
        self.original_archive_host_dir = target.BAM_BACKUP_HOST_DIR
        self.original_bed_source_dir = target.BED_SOURCE_DIR
        target.DB_FILE = os.path.join(self.tmp.name, "orders.db")
        target.RESULTS_DIR = os.path.join(self.tmp.name, "results")
        target.BAM_ARCHIVE_DIR = os.path.join(self.tmp.name, "archive")
        target.BAM_BACKUP_HOST_DIR = ""
        target.BED_SOURCE_DIR = os.path.join(self.tmp.name, "bed_source")
        os.makedirs(target.BED_SOURCE_DIR)
        target.init_db()
        with sqlite3.connect(target.DB_FILE) as db:
            db.execute("UPDATE users SET must_change_password=0 WHERE id='admin'")
        target.app.config.update(TESTING=True, SECRET_KEY="test-secret")
        self.client = target.app.test_client()
        with self.client.session_transaction() as session:
            session["user_id"] = "admin"

    def tearDown(self):
        target.DB_FILE = self.original_db
        target.RESULTS_DIR = self.original_results_dir
        target.BAM_ARCHIVE_DIR = self.original_archive_dir
        target.BAM_BACKUP_HOST_DIR = self.original_archive_host_dir
        target.BED_SOURCE_DIR = self.original_bed_source_dir
        self.tmp.cleanup()

    def _create_order(self, sample_name="ARCHIVE-1"):
        services = self.client.get("/api/services").get_json()["services"]
        service = next(item for item in services if item["id"] == "oncology")
        preset = next(item for item in service["presets"] if item["is_default"])
        response = self.client.post("/api/orders", json={
            "service_id": "oncology",
            "preset_id": preset["id"],
            "sample_name": sample_name,
            "r1_fastq": sample_name + "_R1.fastq.gz",
            "r2_fastq": sample_name + "_R2.fastq.gz",
        })
        self.assertEqual(response.status_code, 200)
        return response.get_json()["order_id"]

    def test_bam_archive_is_idempotent_and_igv_rejects_foreign_symlink(self):
        order_id = self._create_order()
        sample = "ARCHIVE-1"
        bam_dir = os.path.join(target.RESULTS_DIR, order_id, sample, "output", "bam")
        os.makedirs(bam_dir)
        bam = os.path.join(bam_dir, sample + "_clipped_sorted.bam")
        bai = bam + ".bai"
        with open(bam, "wb") as handle:
            handle.write(b"BAM-data")
        with open(bai, "wb") as handle:
            handle.write(b"BAI-data")

        target.BAM_BACKUP_HOST_DIR = target.BAM_ARCHIVE_DIR
        with target.app.app_context():
            db = target.get_db()
            target._archive_order_bams(db, order_id, sample)
            db.commit()
            order = target.dict_from_row(
                db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
            )
            target._archive_order_bams(db, order_id, sample)
            db.commit()

        archived_bam = os.path.join(
            target.BAM_ARCHIVE_DIR, order_id, sample,
            "output", "bam", os.path.basename(bam),
        )
        self.assertTrue(os.path.isfile(archived_bam))
        self.assertTrue(os.path.islink(bam))
        self.assertEqual(os.path.realpath(bam), archived_bam)
        self.assertEqual(order["bam_archive_status"], "archived")

        outside = os.path.join(self.tmp.name, "outside.bam")
        with open(outside, "wb") as handle:
            handle.write(b"not-allowed")
        os.symlink(outside, os.path.join(bam_dir, "foreign.bam"))
        tracks, _ = target._list_bam_tracks(order, auto_index=False)
        self.assertEqual([track["label"] for track in tracks], [os.path.basename(bam)])
        self.assertTrue(tracks[0]["has_index"])

        os.unlink(bam)
        os.unlink(bai)
        tracks, _ = target._list_bam_tracks(order, auto_index=False)
        self.assertEqual(tracks[0]["rel_path"], "__archive__/output/bam/" + os.path.basename(bam))

    def test_bam_archive_failure_preserves_source(self):
        order_id = self._create_order("ARCHIVE-FAIL")
        bam_dir = os.path.join(
            target.RESULTS_DIR, order_id, "ARCHIVE-FAIL", "output", "bam"
        )
        os.makedirs(bam_dir)
        bam = os.path.join(bam_dir, "ARCHIVE-FAIL_clipped_sorted.bam")
        with open(bam, "wb") as handle:
            handle.write(b"keep-me")
        archive_blocker = os.path.join(self.tmp.name, "archive-blocker")
        with open(archive_blocker, "w") as handle:
            handle.write("file")
        target.BAM_ARCHIVE_DIR = archive_blocker
        target.BAM_BACKUP_HOST_DIR = archive_blocker

        with target.app.app_context():
            db = target.get_db()
            target._archive_order_bams(db, order_id, "ARCHIVE-FAIL")
            db.commit()
            status = db.execute(
                "SELECT bam_archive_status FROM orders WHERE id=?", (order_id,)
            ).fetchone()[0]
        self.assertEqual(status, "error")
        self.assertTrue(os.path.isfile(bam))
        self.assertFalse(os.path.islink(bam))

    def test_host_directory_browser_is_root_scoped(self):
        root = os.path.join(self.tmp.name, "mounted")
        child = os.path.join(root, "child")
        outside = os.path.join(self.tmp.name, "outside")
        os.makedirs(child)
        os.makedirs(outside)
        os.symlink(outside, os.path.join(root, "escape"))

        listing = target.browse_host_directory(root, "/host/data")
        self.assertEqual(listing["current_host_path"], "/host/data")
        self.assertEqual(listing["directories"], [{
            "name": "child", "path": "child",
        }])
        child_listing = target.browse_host_directory(
            root, "/host/data", "child",
        )
        self.assertEqual(
            child_listing["current_host_path"], "/host/data/child",
        )
        with self.assertRaises(ValueError):
            target.browse_host_directory(root, "/host/data", "../outside")

    def test_subsample_info_includes_original_fastq_sizes(self):
        fastq_dir = os.path.join(self.tmp.name, "fastq")
        os.makedirs(fastq_dir)
        with open(os.path.join(fastq_dir, "sample_R1.fastq.gz"), "wb") as handle:
            handle.write(b"A" * 100)
        with open(os.path.join(fastq_dir, "sample_R2.fastq.gz"), "wb") as handle:
            handle.write(b"B" * 200)
        order = {
            "r1_fastq": "sample_R1.fastq.gz",
            "r2_fastq": "sample_R2.fastq.gz",
            "subsample_info": "",
        }
        with mock.patch.object(target, "FASTQ_SOURCE_DIR", fastq_dir):
            info = target._order_subsample_info(order)
        self.assertIsNone(info["enabled"])
        self.assertEqual(info["r1_bytes"], 100)
        self.assertEqual(info["r2_bytes"], 200)
        self.assertEqual(info["total_bytes"], 300)

    def test_bam_backup_setting_validation_and_retired_switches(self):
        self.assertEqual(
            self.client.post(
                "/api/settings", json={"bam_backup_host_dir": "relative/path"}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/settings", json={"bam_backup_host_dir": "/"}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/settings", json={"bam_backup_host_dir": "/tmp/.."}
            ).status_code,
            400,
        )
        response = self.client.post("/api/settings", json={
            "bam_backup_host_dir": "",
            "longitudinal_enabled": "false",
            "panels_enabled": "rna",
        })
        self.assertEqual(response.status_code, 200)
        settings = self.client.get("/api/settings").get_json()
        self.assertEqual(settings["bam_backup_host_dir"], "")
        self.assertNotIn("longitudinal_enabled", settings)
        self.assertNotIn("panels_enabled", settings)
        self.assertTrue(target.longitudinal_feature_enabled())
        enabled = self.client.post(
            "/api/settings", json={"rna_panel_enabled": True}
        )
        self.assertEqual(enabled.status_code, 200)
        active_services = self.client.get("/api/services").get_json()["services"]
        self.assertIn("rna", {service["id"] for service in active_services})
        self.assertTrue(self.client.get("/api/settings").get_json()["rna_panel_enabled"])
        self.client.post("/api/settings", json={"rna_panel_enabled": False})
        active_services = self.client.get("/api/services").get_json()["services"]
        self.assertNotIn("rna", {service["id"] for service in active_services})

    def test_dashboard_resources_always_include_bam_disk(self):
        response = self.client.get("/api/resources")
        self.assertEqual(response.status_code, 200)
        resources = response.get_json()
        self.assertIn("disk_bam_total_gb", resources)
        self.assertIn("disk_bam_used_gb", resources)
        self.assertIn("disk_bam_percent", resources)
        self.assertGreater(resources["disk_bam_total_gb"], 0)

    def test_bed_browser_uses_configured_source_directory(self):
        panel_dir = os.path.join(target.BED_SOURCE_DIR, "lymphoma")
        os.makedirs(panel_dir)
        for name in ("capture.bed", "bait.interval_list"):
            with open(os.path.join(panel_dir, name), "w") as handle:
                handle.write("chr1\t1\t10\n")
        root = self.client.get("/api/bed_files").get_json()
        self.assertEqual(root["directories"][0]["path"], "lymphoma")
        beds = self.client.get("/api/bed_files?path=lymphoma").get_json()
        self.assertEqual([item["name"] for item in beds["files"]], ["capture.bed"])
        all_files = self.client.get(
            "/api/bed_files?path=lymphoma&all=true"
        ).get_json()
        self.assertEqual(
            [item["name"] for item in all_files["files"]],
            ["bait.interval_list", "capture.bed"],
        )

    def test_hg38_nhl_bait_uses_primary_reference_compatible_copy(self):
        filename = "KAPA_HyperCap_DS_NHL_Panel_capture_targets_bait.interval_list"
        compatible_dir = os.path.join(self.tmp.name, "data", "refs", "hg38_primary")
        os.makedirs(compatible_dir)
        with open(os.path.join(compatible_dir, filename), "w") as handle:
            handle.write("@HD\\tVN:1.6\\n")
        resolved = target._bait_interval_container_path({
            "reference": "hg38",
            "bed_bait_file": "hg38/NHL_bed/" + filename,
        }, os.path.join(self.tmp.name, "data"))
        self.assertEqual(
            resolved, "/work_nxt_data/refs/hg38_primary/" + filename
        )
        canonical = "hg38/NHL_bed/hg38_primary/" + filename
        self.assertEqual(
            target._bait_interval_container_path({
                "reference": "hg38",
                "bed_bait_file": canonical,
            }, os.path.join(self.tmp.name, "data")),
            "/work_nxt_bed/" + canonical,
        )

    def test_seeded_catalog_and_preset_crud(self):
        response = self.client.get("/api/services")
        self.assertEqual(response.status_code, 200)
        services = response.get_json()["services"]
        self.assertEqual(
            {service["id"] for service in services},
            {"hematology", "lymphoma", "oncology", "hereditary"},
        )
        self.assertTrue(all(service["presets"] for service in services))
        self.assertTrue(all(sum(bool(p["is_default"]) for p in service["presets"]) == 1 for service in services))
        all_services = self.client.get(
            "/api/services?include_inactive=true"
        ).get_json()["services"]
        rna = next(service for service in all_services if service["id"] == "rna")
        self.assertFalse(rna["is_active"])
        self.assertEqual(rna["panel_type"], "rna")
        self.assertTrue(rna["presets"])
        hematology = next(service for service in services if service["id"] == "hematology")
        hematology_default = next(p for p in hematology["presets"] if p["is_default"])
        self.assertEqual(hematology_default["reference"], "hg38")
        self.assertEqual(hematology_default["af_threshold"], 0.005)

        created = self.client.post(
            "/api/service-presets",
            json={
                "service_id": "oncology",
                "name": "Oncology hg19",
                "is_default": False,
                "config": {"reference": "hg19", "af_threshold": 0.15, "use_umi": False},
            },
        )
        self.assertEqual(created.status_code, 201)
        preset = created.get_json()["preset"]
        self.assertEqual(preset["reference"], "hg19")
        self.assertEqual(preset["af_threshold"], 0.15)

        deleted = self.client.delete("/api/service-presets/" + preset["id"])
        self.assertEqual(deleted.status_code, 200)

    def test_preset_rejects_reference_bed_build_mismatch(self):
        response = self.client.post(
            "/api/service-presets",
            json={
                "service_id": "oncology",
                "name": "Invalid mixed build",
                "is_default": False,
                "config": {
                    "reference": "hg19",
                    "bed_file": "hg38/panel/capture.bed",
                },
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("일치하지 않습니다", response.get_json()["error"])

    def test_completed_order_can_update_beds_but_running_order_cannot(self):
        order_id = self._create_order("EDIT-COMPLETED")
        with sqlite3.connect(target.DB_FILE) as db:
            db.execute(
                "UPDATE orders SET status='completed' WHERE id=?", (order_id,)
            )

        updated = self.client.put("/api/orders/" + order_id, json={
            "bed_primary_file": "hg38/NHL_bed/primary.bed",
            "bed_bait_file": "hg38/NHL_bed/bait.interval_list",
        })
        self.assertEqual(updated.status_code, 200)
        order = self.client.get("/api/orders/" + order_id).get_json()
        self.assertEqual(
            order["bed_primary_file"], "hg38/NHL_bed/primary.bed"
        )
        self.assertEqual(
            order["bed_bait_file"], "hg38/NHL_bed/bait.interval_list"
        )

        with sqlite3.connect(target.DB_FILE) as db:
            db.execute("UPDATE orders SET status='running' WHERE id=?", (order_id,))
        blocked = self.client.put("/api/orders/" + order_id, json={
            "bed_primary_file": "hg38/NHL_bed/other.bed",
        })
        self.assertEqual(blocked.status_code, 400)
        self.assertIn("실행 중", blocked.get_json()["error"])

    def test_legacy_mrd_preset_migrates_to_lymphoma_not_hematology(self):
        with sqlite3.connect(target.DB_FILE) as db:
            source = db.execute(
                "SELECT config_json FROM service_presets "
                "WHERE service_id='lymphoma' AND is_default=1"
            ).fetchone()[0]
            config = json.loads(source)
            config.update({"reference": "hg19", "af_threshold": 0.001})
            db.execute(
                """INSERT INTO service_presets
                   (id, service_id, name, is_default, config_json, created_at, updated_at)
                   VALUES ('legacy-mrd','lymphoma_mrd','Default',1,?,'now','now')""",
                (json.dumps(config),),
            )
        target.init_db()
        with sqlite3.connect(target.DB_FILE) as db:
            migrated = db.execute(
                "SELECT service_id, name, is_default FROM service_presets WHERE id='legacy-mrd'"
            ).fetchone()
            self.assertEqual(migrated, ("lymphoma", "MRD Default", 0))
            hematology = db.execute(
                "SELECT config_json FROM service_presets "
                "WHERE service_id='hematology' AND is_default=1"
            ).fetchone()
            self.assertIsNotNone(hematology)
            self.assertEqual(json.loads(hematology[0])["reference"], "hg38")

    def test_service_crud_is_database_driven_and_preserves_inactive_data(self):
        created = self.client.post(
            "/api/services",
            json={
                "id": "rna_custom",
                "name_en": "RNA Custom",
                "name_ko": "RNA 커스텀",
                "subtitle_ko": "RNA 패널",
                "description_ko": "사용자 정의 RNA 패널",
                "color": "#336699",
                "icon": "network",
                "panel_type": "rna",
                "workflow_type": "rna",
                "display_order": 5,
            },
        )
        self.assertEqual(created.status_code, 201)
        services = self.client.get("/api/services").get_json()["services"]
        custom = next(service for service in services if service["id"] == "rna_custom")
        self.assertEqual(custom["panel_type"], "rna")
        self.assertEqual(len(custom["presets"]), 1)
        self.assertTrue(custom["presets"][0]["is_default"])

        order = self.client.post(
            "/api/orders",
            json={
                "service_id": "rna_custom",
                "preset_id": custom["presets"][0]["id"],
                "sample_name": "RNA-1",
                "r1_fastq": "RNA-1_R1.fastq.gz",
                "r2_fastq": "RNA-1_R2.fastq.gz",
            },
        )
        self.assertEqual(order.status_code, 200)
        order_data = self.client.get(
            "/api/orders/" + order.get_json()["order_id"]
        ).get_json()
        self.assertEqual(order_data["panel_type"], "rna")

        updated = self.client.put(
            "/api/services/rna_custom",
            json={"name_en": "RNA Custom Updated", "display_order": 2},
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.get_json()["service"]["name_en"], "RNA Custom Updated")

        disabled = self.client.delete("/api/services/rna_custom")
        self.assertEqual(disabled.status_code, 200)
        active_ids = {
            service["id"] for service in self.client.get("/api/services").get_json()["services"]
        }
        self.assertNotIn("rna_custom", active_ids)
        all_services = self.client.get(
            "/api/services?include_inactive=true"
        ).get_json()["services"]
        inactive = next(service for service in all_services if service["id"] == "rna_custom")
        self.assertFalse(inactive["is_active"])
        self.assertEqual(len(inactive["presets"]), 1)

    def test_order_keeps_preset_snapshot_and_service_filter(self):
        services = self.client.get("/api/services").get_json()["services"]
        oncology = next(service for service in services if service["id"] == "oncology")
        preset = next(p for p in oncology["presets"] if p["is_default"])
        response = self.client.post(
            "/api/orders",
            json={
                "service_id": "oncology",
                "preset_id": preset["id"],
                "order_name": "BRCA-TEST",
                "sample_name": "BRCA-S1",
                "r1_fastq": "BRCA-S1_R1.fastq.gz",
                "r2_fastq": "BRCA-S1_R2.fastq.gz",
                "af_threshold": 0.12,
            },
        )
        self.assertEqual(response.status_code, 200)
        order_id = response.get_json()["order_id"]
        order = self.client.get("/api/orders/" + order_id).get_json()
        snapshot = json.loads(order["preset_snapshot"])
        self.assertEqual(order["service_id"], "oncology")
        self.assertEqual(order["preset_id"], preset["id"])
        self.assertEqual(snapshot["af_threshold"], 0.12)
        self.assertEqual(order["af_threshold"], 0.12)

        self.assertEqual(len(self.client.get("/api/orders?service_id=oncology").get_json()), 1)
        self.assertEqual(len(self.client.get("/api/orders?service_id=lymphoma").get_json()), 0)
        recent = self.client.get("/api/dashboard").get_json()["recent"]
        self.assertEqual(recent[0]["service_id"], "oncology")
        self.assertEqual(recent[0]["service_name"], "Oncology")
        self.assertEqual(recent[0]["service_color"], "#7C3AED")

    def test_preset_update_refreshes_orders_using_it(self):
        services = self.client.get("/api/services").get_json()["services"]
        oncology = next(service for service in services if service["id"] == "oncology")
        preset = next(item for item in oncology["presets"] if item["is_default"])
        order_id = self.client.post("/api/orders", json={
            "service_id": "oncology",
            "preset_id": preset["id"],
            "sample_name": "SYNC-1",
            "r1_fastq": "SYNC-1_R1.fastq.gz",
            "r2_fastq": "SYNC-1_R2.fastq.gz",
            "af_threshold": 0.2,
            "bed_file": "hg38/custom.bed",
        }).get_json()["order_id"]
        other = self.client.post("/api/service-presets", json={
            "service_id": "oncology",
            "name": "Oncology other",
            "is_default": False,
            "config": {"reference": "hg38", "af_threshold": 0.01},
        }).get_json()["preset"]
        other_order_id = self.client.post("/api/orders", json={
            "service_id": "oncology",
            "preset_id": other["id"],
            "sample_name": "SYNC-2",
            "r1_fastq": "SYNC-2_R1.fastq.gz",
            "r2_fastq": "SYNC-2_R2.fastq.gz",
        }).get_json()["order_id"]

        updated = self.client.put("/api/service-presets/" + preset["id"], json={
            "service_id": "oncology",
            "name": preset["name"],
            "is_default": True,
            "config": {
                "subsample_threshold_gb": "20",
                "bed_file": "hg38/NHL_bed/updated.bed",
                "af_threshold": 0.03,
            },
        })
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.get_json()["updated_orders"], 1)
        order = self.client.get("/api/orders/" + order_id).get_json()
        snapshot = json.loads(order["preset_snapshot"])
        self.assertEqual(snapshot["subsample_threshold_gb"], "20")
        self.assertEqual(snapshot["af_threshold"], 0.03)
        self.assertEqual(order["af_threshold"], 0.03)
        self.assertEqual(order["bed_file"], "hg38/NHL_bed/updated.bed")
        untouched = self.client.get("/api/orders/" + other_order_id).get_json()
        self.assertEqual(json.loads(untouched["preset_snapshot"])["af_threshold"], 0.01)

        created = self.client.post("/api/cases", json=self._longitudinal_case_payload()).get_json()
        germline_id = created["order_ids"]["germline"]
        with sqlite3.connect(target.DB_FILE) as db:
            db.execute(
                "UPDATE orders SET preset_id=? WHERE id=?",
                (other["id"], germline_id),
            )
        conflict = self.client.put("/api/service-presets/" + other["id"], json={
            "service_id": "oncology",
            "name": other["name"],
            "is_default": False,
            "config": {"reference": "hg38"},
        })
        self.assertEqual(conflict.status_code, 400)
        self.assertIn("Reference", conflict.get_json()["error"])
        germline = self.client.get("/api/orders/" + germline_id).get_json()
        self.assertEqual(germline["reference"], "hg19")

    def _longitudinal_case_payload(self):
        return {
            "service_id": "lymphoma",
            "analysis_mode": "longitudinal",
            "chart_number": "C-100",
            "patient_name": "Patient One",
            "patient_dob": "1980-01-02",
            "diagnosis": "DLBCL",
            "department": "Hematology",
            "doctor_name": "Dr. Kim",
            "doctor_comment": "Clinical note",
            "baseline": {
                "order_name": "Baseline",
                "sample_name": "BL-1",
                "r1_fastq": "BL-1_R1.fastq.gz",
                "r2_fastq": "BL-1_R2.fastq.gz",
                "collected_at": "2026-01-10",
                "reference": "hg19",
                "af_threshold": 0.002,
                "use_umi": "Y",
                "bed_file": "baseline.bed",
                "delete_intermediate": "N",
            },
            "germline": {
                "order_name": "Germline",
                "sample_name": "GM-1",
                "r1_fastq": "GM-1_R1.fastq.gz",
                "r2_fastq": "GM-1_R2.fastq.gz",
                "collected_at": "2026-01-10",
                "reference": "hg19",
                "af_threshold": 0.01,
                "use_umi": "N",
                "bed_file": "germline.bed",
            },
        }

    def test_case_initial_orders_are_atomic_and_roles_are_unique(self):
        missing_patient = self._longitudinal_case_payload()
        missing_patient["patient_name"] = ""
        response = self.client.post("/api/cases", json=missing_patient)
        self.assertEqual(response.status_code, 400)
        self.assertIn("patient_name", response.get_json()["error"])

        invalid = self._longitudinal_case_payload()
        invalid["germline"].pop("r2_fastq")
        response = self.client.post("/api/cases", json=invalid)
        self.assertEqual(response.status_code, 400)
        with sqlite3.connect(target.DB_FILE) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM analysis_cases").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 0)

        response = self.client.post("/api/cases", json=self._longitudinal_case_payload())
        self.assertEqual(response.status_code, 201)
        created = response.get_json()
        case_id = created["case_id"]
        detail = self.client.get("/api/cases/" + case_id).get_json()
        self.assertEqual(detail["baseline"]["order_type"], "baseline")
        self.assertEqual(detail["germline"]["order_type"], "baseline")
        self.assertEqual(detail["baseline"]["chart_number"], "C-100")
        self.assertEqual(detail["baseline"]["department"], "Hematology")
        self.assertEqual(detail["baseline"]["doctor_name"], "Dr. Kim")
        self.assertEqual(detail["baseline"]["doctor_comment"], "Clinical note")
        self.assertEqual(detail["baseline"]["bed_file"], "baseline.bed")
        self.assertEqual(detail["baseline"]["delete_intermediate"], "N")
        self.assertEqual(detail["germline"]["bed_file"], "germline.bed")
        self.assertFalse(detail["readiness"]["can_run"])

        duplicate = self.client.post(
            "/api/orders",
            json={
                "service_id": "lymphoma",
                "case_id": case_id,
                "specimen_role": "baseline",
                "order_type": "baseline",
                "sample_name": "BL-2",
                "r1_fastq": "BL-2_R1.fastq.gz",
                "r2_fastq": "BL-2_R2.fastq.gz",
            },
        )
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn("already has", duplicate.get_json()["error"])

        listed = self.client.get(
            "/api/cases?service_id=lymphoma&analysis_mode=longitudinal"
        ).get_json()
        self.assertEqual(len(listed), 1)

    def test_longitudinal_cases_follow_service_capability(self):
        payload = self._longitudinal_case_payload()
        payload["service_id"] = "hematology"
        payload["baseline"]["service_id"] = "hematology"
        payload["germline"]["service_id"] = "hematology"
        rejected = self.client.post("/api/cases", json=payload)
        self.assertEqual(rejected.status_code, 400)

        enabled = self.client.put(
            "/api/services/hematology", json={"supports_longitudinal": True}
        )
        self.assertEqual(enabled.status_code, 200)
        self.assertTrue(enabled.get_json()["service"]["supports_longitudinal"])
        created = self.client.post("/api/cases", json=payload)
        self.assertEqual(created.status_code, 201)
        listed = self.client.get(
            "/api/cases?service_id=hematology&analysis_mode=longitudinal"
        )
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.get_json()), 1)

        self.client.put(
            "/api/services/hematology", json={"supports_longitudinal": False}
        )
        blocked = self.client.get(
            "/api/cases?service_id=hematology&analysis_mode=longitudinal"
        )
        self.assertEqual(blocked.status_code, 400)
        direct = self.client.post("/api/orders", json={
            "service_id": "hematology",
            "order_type": "longitudinal",
            "sample_name": "FU-BLOCKED",
            "r1_fastq": "FU-BLOCKED_R1.fastq.gz",
            "r2_fastq": "FU-BLOCKED_R2.fastq.gz",
            "baseline_order_id": created.get_json()["order_ids"]["baseline"],
            "germline_order_id": created.get_json()["order_ids"]["germline"],
        })
        self.assertEqual(direct.status_code, 400)
        self.assertIn("does not support", direct.get_json()["error"])

    def test_standalone_somatic_is_optional_patient_order_and_filtered_view(self):
        created = self.client.post(
            "/api/orders",
            json={
                "service_id": "lymphoma",
                "specimen_role": "somatic",
                "order_name": "SOMATIC-1",
                "sample_name": "SOM-1",
                "r1_fastq": "SOM-1_R1.fastq.gz",
                "r2_fastq": "SOM-1_R2.fastq.gz",
            },
        )
        self.assertEqual(created.status_code, 200)
        order = self.client.get(
            "/api/orders/" + created.get_json()["order_id"]
        ).get_json()
        self.assertEqual(order["specimen_role"], "somatic")
        self.assertEqual(order["patient_name"], "")
        listed = self.client.get(
            "/api/orders?service_id=lymphoma&view=somatic"
        ).get_json()
        self.assertEqual([item["id"] for item in listed], [order["id"]])

    def test_order_rejects_reference_and_bed_build_mismatch(self):
        response = self.client.post("/api/orders", json={
            "service_id": "lymphoma",
            "sample_name": "BUILD-MISMATCH",
            "r1_fastq": "BUILD-MISMATCH_R1.fastq.gz",
            "r2_fastq": "BUILD-MISMATCH_R2.fastq.gz",
            "reference": "hg19",
            "bed_file": "hg38/SNUH_bed/coords.cons.bed",
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("일치하지 않습니다", response.get_json()["error"])

    def test_default_reference_syncs_default_service_presets(self):
        response = self.client.post(
            "/api/settings", json={"default_reference": "hg19"}
        )
        self.assertEqual(response.status_code, 200)
        services = self.client.get("/api/services").get_json()["services"]
        for service in services:
            default = next(
                preset for preset in service["presets"] if preset["is_default"]
            )
            self.assertEqual(default["reference"], "hg19")

    def test_followup_requires_completed_initial_analysis_and_tracks_sequence(self):
        created = self.client.post(
            "/api/cases", json=self._longitudinal_case_payload()
        ).get_json()
        case_id = created["case_id"]
        baseline_id = created["order_ids"]["baseline"]
        germline_id = created["order_ids"]["germline"]

        followup_payload = {
            "sample_name": "FU-1",
            "r1_fastq": "FU-1_R1.fastq.gz",
            "r2_fastq": "FU-1_R2.fastq.gz",
            "collected_at": "2026-03-01",
        }
        blocked = self.client.post(
            f"/api/cases/{case_id}/followups",
            json=followup_payload,
        )
        self.assertEqual(blocked.status_code, 400)
        self.assertIn("모두 완료", blocked.get_json()["error"])

        with sqlite3.connect(target.DB_FILE) as db:
            db.execute(
                "UPDATE orders SET status='completed' WHERE id IN (?, ?)",
                (baseline_id, germline_id),
            )

        first = self.client.post(
            f"/api/cases/{case_id}/followups", json=followup_payload,
        )
        self.assertEqual(first.status_code, 201)
        first_data = first.get_json()
        self.assertEqual(first_data["followup_sequence"], 1)
        self.assertTrue(first_data["can_run"])
        self.assertEqual(first_data["readiness"]["missing"], [])
        self.assertEqual(first_data["order"]["baseline_order_id"], baseline_id)
        self.assertEqual(first_data["order"]["germline_order_id"], germline_id)
        self.assertEqual(first_data["order"]["followup_order_ids"], "")
        self.assertEqual(first_data["order"]["patient_name"], "Patient One")
        self.assertEqual(first_data["order"]["department"], "Hematology")
        self.assertEqual(first_data["order"]["doctor_name"], "Dr. Kim")
        self.assertEqual(first_data["order"]["doctor_comment"], "Clinical note")

        second = self.client.post(
            f"/api/cases/{case_id}/followups",
            json={
                "followup": {
                    "sample_name": "FU-2",
                    "r1_fastq": "FU-2_R1.fastq.gz",
                    "r2_fastq": "FU-2_R2.fastq.gz",
                    "collected_at": "2026-05-01",
                },
            },
        )
        self.assertEqual(second.status_code, 201)
        second_data = second.get_json()
        self.assertEqual(second_data["followup_sequence"], 2)
        self.assertEqual(
            second_data["order"]["followup_order_ids"], first_data["order_id"]
        )

        third = self.client.post(
            f"/api/cases/{case_id}/followups",
            json={
                "sample_name": "FU-3",
                "r1_fastq": "FU-3_R1.fastq.gz",
                "r2_fastq": "FU-3_R2.fastq.gz",
                "collected_at": "2026-07-01",
            },
        )
        self.assertEqual(third.status_code, 201)
        self.assertEqual(third.get_json()["followup_sequence"], 3)

        fourth = self.client.post(
            f"/api/cases/{case_id}/followups",
            json={
                "sample_name": "FU-4",
                "r1_fastq": "FU-4_R1.fastq.gz",
                "r2_fastq": "FU-4_R2.fastq.gz",
            },
        )
        self.assertEqual(fourth.status_code, 400)
        self.assertIn("up to 3", fourth.get_json()["error"])

        listed = self.client.get("/api/cases?service_id=lymphoma").get_json()[0]
        self.assertEqual(listed["followup_count"], 3)
        self.assertEqual(listed["latest_followup"]["sequence"], 3)
        self.assertEqual(
            [slot["sequence"] for slot in listed["followup_slots"]], [1, 2, 3]
        )
        timeline = self.client.get(
            f"/api/cases/{case_id}/longitudinal_data"
        ).get_json()
        self.assertEqual(
            [item["followup_sequence"] for item in timeline["followups"]], [1, 2, 3]
        )

    def test_longitudinal_case_delete_removes_samples_and_results(self):
        created = self.client.post(
            "/api/cases", json=self._longitudinal_case_payload()
        ).get_json()
        case_id = created["case_id"]
        baseline_id = created["order_ids"]["baseline"]
        germline_id = created["order_ids"]["germline"]
        result_dir = os.path.join(target.RESULTS_DIR, baseline_id, "BL-1")
        os.makedirs(result_dir)
        with open(os.path.join(result_dir, "result.txt"), "w", encoding="utf-8") as handle:
            handle.write("variant")
        unrelated = self._create_order("KEEP-ME")

        deleted = self.client.delete("/api/cases/" + case_id)
        self.assertEqual(deleted.status_code, 200)
        removed = deleted.get_json()["deleted_orders"]
        self.assertEqual(
            sorted(item["specimen_role"] for item in removed),
            ["baseline", "germline"],
        )
        self.assertEqual(self.client.get("/api/cases/" + case_id).status_code, 404)
        self.assertFalse(os.path.isdir(os.path.join(target.RESULTS_DIR, baseline_id)))
        self.assertEqual(self.client.get("/api/orders/" + unrelated).status_code, 200)
        with sqlite3.connect(target.DB_FILE) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM analysis_cases").fetchone()[0], 0
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM orders WHERE id IN (?, ?)",
                    (baseline_id, germline_id),
                ).fetchone()[0],
                0,
            )

    def test_deleted_case_slots_can_be_registered_again(self):
        created = self.client.post(
            "/api/cases", json=self._longitudinal_case_payload()
        ).get_json()
        case_id = created["case_id"]
        baseline_id = created["order_ids"]["baseline"]
        germline_id = created["order_ids"]["germline"]
        with sqlite3.connect(target.DB_FILE) as db:
            db.execute(
                "UPDATE orders SET status='completed' WHERE id IN (?, ?)",
                (baseline_id, germline_id),
            )
        followup = self.client.post(
            f"/api/cases/{case_id}/followups",
            json={
                "sample_name": "FU-1",
                "r1_fastq": "FU-1_R1.fastq.gz",
                "r2_fastq": "FU-1_R2.fastq.gz",
                "collected_at": "2026-03-01",
            },
        )
        self.assertEqual(followup.status_code, 201)
        followup_id = followup.get_json()["order_id"]

        removed = self.client.delete(f"/api/orders/{baseline_id}/delete")
        self.assertEqual(removed.status_code, 200)
        detail = self.client.get("/api/cases/" + case_id).get_json()
        self.assertIsNone(detail["baseline"])
        self.assertEqual(detail["germline"]["id"], germline_id)
        linked = self.client.get("/api/orders/" + followup_id).get_json()
        self.assertEqual(linked["baseline_order_id"], "")
        self.assertEqual(linked["germline_order_id"], germline_id)

        mismatch = self.client.post(
            f"/api/cases/{case_id}/specimens",
            json={
                "role": "baseline",
                "order": {
                    "order_name": "Baseline 2",
                    "sample_name": "BL-2",
                    "r1_fastq": "BL-2_R1.fastq.gz",
                    "r2_fastq": "BL-2_R2.fastq.gz",
                    "reference": "hg38",
                },
            },
        )
        self.assertEqual(mismatch.status_code, 400)
        self.assertIn("Reference", mismatch.get_json()["error"])

        replaced = self.client.post(
            f"/api/cases/{case_id}/specimens",
            json={
                "role": "baseline",
                "order": {
                    "order_name": "Baseline 2",
                    "sample_name": "BL-2",
                    "r1_fastq": "BL-2_R1.fastq.gz",
                    "r2_fastq": "BL-2_R2.fastq.gz",
                    "reference": "hg19",
                },
            },
        )
        self.assertEqual(replaced.status_code, 201)
        new_baseline_id = replaced.get_json()["order_id"]
        self.assertNotEqual(new_baseline_id, baseline_id)
        detail = self.client.get("/api/cases/" + case_id).get_json()
        self.assertEqual(detail["baseline"]["sample_name"], "BL-2")
        self.assertEqual(detail["baseline"]["chart_number"], "C-100")
        self.assertEqual(detail["baseline"]["department"], "Hematology")
        self.assertEqual(detail["baseline"]["doctor_name"], "Dr. Kim")
        linked = self.client.get("/api/orders/" + followup_id).get_json()
        self.assertEqual(linked["baseline_order_id"], new_baseline_id)

        duplicate = self.client.post(
            f"/api/cases/{case_id}/specimens",
            json={
                "role": "baseline",
                "order": {
                    "sample_name": "BL-3",
                    "r1_fastq": "BL-3_R1.fastq.gz",
                    "r2_fastq": "BL-3_R2.fastq.gz",
                },
            },
        )
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn("already has", duplicate.get_json()["error"])

        self.assertEqual(
            self.client.delete(f"/api/orders/{germline_id}/delete").status_code, 200
        )
        self.assertEqual(
            self.client.delete(f"/api/orders/{new_baseline_id}/delete").status_code, 200
        )
        empty = self.client.get("/api/cases/" + case_id).get_json()
        self.assertIsNone(empty["baseline"])
        self.assertIsNone(empty["germline"])
        self.assertEqual(len(empty["followups"]), 1)

        blocked_build = self.client.post(
            f"/api/cases/{case_id}/specimens",
            json={
                "role": "baseline",
                "order": {
                    "order_name": "BL-WRONG",
                    "sample_name": "BL-WRONG",
                    "r1_fastq": "BL-WRONG_R1.fastq.gz",
                    "r2_fastq": "BL-WRONG_R2.fastq.gz",
                    "reference": "hg38",
                },
            },
        )
        self.assertEqual(blocked_build.status_code, 400)
        for role, sample in (("baseline", "BL-NEW"), ("germline", "GM-NEW")):
            created_slot = self.client.post(
                f"/api/cases/{case_id}/specimens",
                json={
                    "role": role,
                    "order": {
                        "order_name": sample,
                        "sample_name": sample,
                        "r1_fastq": sample + "_R1.fastq.gz",
                        "r2_fastq": sample + "_R2.fastq.gz",
                        "reference": "hg19",
                    },
                },
            )
            self.assertEqual(created_slot.status_code, 201, created_slot.get_json())
        restored = self.client.get("/api/cases/" + case_id).get_json()
        self.assertEqual(restored["baseline"]["sample_name"], "BL-NEW")
        self.assertEqual(restored["germline"]["sample_name"], "GM-NEW")
        self.assertEqual(restored["germline"]["reference"], "hg19")
        linked = self.client.get("/api/orders/" + followup_id).get_json()
        self.assertEqual(linked["baseline_order_id"], restored["baseline"]["id"])
        self.assertEqual(linked["germline_order_id"], restored["germline"]["id"])

    def test_start_request_is_queued_when_all_analysis_slots_are_busy(self):
        first_id = self._create_order("QUEUE-RUN-1")
        second_id = self._create_order("QUEUE-RUN-2")
        queued_id = self._create_order("QUEUE-WAIT-3")
        with sqlite3.connect(target.DB_FILE) as db:
            db.execute(
                "UPDATE orders SET status='running' WHERE id IN (?, ?)",
                (first_id, second_id),
            )

        with mock.patch.object(target, "get_resource_limits", return_value=(32, 96, 2)):
            response = self.client.post(f"/api/orders/{queued_id}/start")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["success"])
        self.assertTrue(response.get_json()["queued"])
        with sqlite3.connect(target.DB_FILE) as db:
            status = db.execute(
                "SELECT status FROM orders WHERE id=?", (queued_id,)
            ).fetchone()[0]
        self.assertEqual(status, "queued")

        with sqlite3.connect(target.DB_FILE) as db:
            db.execute("UPDATE orders SET status='completed' WHERE id=?", (first_id,))

        def fake_start(order, **kwargs):
            db = target.get_db()
            db.execute(
                "UPDATE orders SET status='running' WHERE id=?", (order["id"],)
            )
            db.commit()
            return "queued-container"

        with target.app.app_context(), \
                mock.patch.object(target, "get_resource_limits", return_value=(32, 96, 2)), \
                mock.patch.object(target, "start_analysis", side_effect=fake_start):
            started = target.dispatch_queued_analyses()

        self.assertEqual(started, [queued_id])
        with sqlite3.connect(target.DB_FILE) as db:
            status = db.execute(
                "SELECT status FROM orders WHERE id=?", (queued_id,)
            ).fetchone()[0]
        self.assertEqual(status, "running")


if __name__ == "__main__":
    unittest.main()
