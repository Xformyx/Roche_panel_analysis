import os
import sqlite3
import sys
import tempfile
import unittest

_IMPORT_DB = tempfile.TemporaryDirectory(prefix="roche-nxt-access-import-")
os.environ["ROCHE_NXT_DIR"] = _IMPORT_DB.name
os.environ["ENABLE_DASH"] = "0"
sys.path.insert(0, os.path.dirname(__file__))
import app as target


class OrderAccessTest(unittest.TestCase):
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
            db.execute(
                """INSERT INTO users
                   (id, password_hash, role, name, must_change_password, created_at, created_by)
                   VALUES ('alice', 'x', 'user', 'Alice', 0, '2026-01-01T00:00:00', 'admin')"""
            )
            db.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('api_key', 'rnxt-test-key')"
            )
        target.app.config.update(TESTING=True, SECRET_KEY="test-secret")
        self.client = target.app.test_client()

    def tearDown(self):
        target.DB_FILE = self.original_db
        target.RESULTS_DIR = self.original_results_dir
        target.BAM_ARCHIVE_DIR = self.original_archive_dir
        target.BAM_BACKUP_HOST_DIR = self.original_archive_host_dir
        target.BED_SOURCE_DIR = self.original_bed_source_dir
        self.tmp.cleanup()

    def _login(self, user_id):
        with self.client.session_transaction() as session:
            session["user_id"] = user_id

    def _create_order(self, sample_name):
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
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()["order_id"]

    def _insert_owned_order(self, order_id, owner, case_id="", role="", status="registered"):
        with sqlite3.connect(target.DB_FILE) as db:
            db.execute(
                """INSERT INTO orders
                   (id, order_name, sample_name, r1_fastq, r2_fastq, case_id, specimen_role,
                    created_by_user_id, status, created_at, updated_at, service_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    order_id, order_id, order_id, order_id + "_R1.fastq.gz", order_id + "_R2.fastq.gz",
                    case_id, role, owner, status, "2026-01-01T00:00:00", "2026-01-01T00:00:00",
                    "lymphoma",
                ),
            )

    def test_regular_user_sees_only_orders_they_created(self):
        self._login("admin")
        admin_order = self._create_order("ADMIN-SAMPLE")
        self._insert_owned_order("legacy-empty", "")
        self._insert_owned_order("alice-order", "alice", status="completed")

        self._login("alice")
        listed = self.client.get("/api/orders").get_json()
        self.assertEqual([row["id"] for row in listed], ["alice-order"])

        completed = self.client.get("/api/orders/completed_list").get_json()
        self.assertEqual([row["id"] for row in completed], ["alice-order"])

        dashboard = self.client.get("/api/dashboard").get_json()
        self.assertEqual(dashboard["total"], 1)
        self.assertEqual(dashboard["completed"], 1)
        self.assertEqual([row["id"] for row in dashboard["recent"]], ["alice-order"])

        hidden = self.client.get("/api/orders/" + admin_order)
        self.assertEqual(hidden.status_code, 404)
        legacy = self.client.get("/api/orders/legacy-empty")
        self.assertEqual(legacy.status_code, 404)

        blocked = self.client.put("/api/orders/alice-order", json={
            "baseline_order_id": admin_order,
        })
        self.assertEqual(blocked.status_code, 400)
        self.assertIn("참조 오더", blocked.get_json()["error"])

    def test_admin_and_api_key_see_every_order(self):
        self._insert_owned_order("legacy-empty", "")
        self._insert_owned_order("alice-order", "alice")

        self._login("admin")
        admin_ids = {row["id"] for row in self.client.get("/api/orders").get_json()}
        self.assertIn("legacy-empty", admin_ids)
        self.assertIn("alice-order", admin_ids)

        self._login("alice")
        via_key = self.client.get(
            "/api/orders/legacy-empty", headers={"X-Api-Key": "rnxt-test-key"},
        )
        self.assertEqual(via_key.status_code, 200)
        listed = self.client.get(
            "/api/orders", headers={"X-Api-Key": "rnxt-test-key"},
        ).get_json()
        self.assertEqual(
            {row["id"] for row in listed}, {"legacy-empty", "alice-order"},
        )

    def test_api_key_management_is_admin_only(self):
        self._login("alice")
        denied = self.client.get("/api/auth/api_key")
        self.assertEqual(denied.status_code, 403)
        denied_rotate = self.client.post("/api/auth/api_key/regenerate")
        self.assertEqual(denied_rotate.status_code, 403)
        still_denied = self.client.get(
            "/api/auth/api_key", headers={"X-Api-Key": "rnxt-test-key"},
        )
        self.assertEqual(still_denied.status_code, 403)

        self._login("admin")
        allowed = self.client.get("/api/auth/api_key")
        self.assertEqual(allowed.status_code, 200)
        self.assertTrue(allowed.get_json()["api_key"])

    def test_admin_can_reassign_an_order_and_its_case(self):
        with sqlite3.connect(target.DB_FILE) as db:
            db.execute(
                """INSERT INTO analysis_cases
                   (id, service_id, analysis_mode, chart_number, patient_name,
                    status, created_at, updated_at, created_by)
                   VALUES ('case-1', 'lymphoma', 'longitudinal', 'C1', 'Pat',
                           'active', '2026-01-01T00:00:00', '2026-01-01T00:00:00', 'admin')"""
            )
        self._insert_owned_order("case-base", "admin", case_id="case-1", role="baseline")
        self._insert_owned_order("case-germ", "admin", case_id="case-1", role="germline")
        self._insert_owned_order("solo", "admin")

        self._login("alice")
        self.assertEqual(self.client.get("/api/cases?service_id=lymphoma").status_code, 200)
        self.assertEqual(self.client.get("/api/cases?service_id=lymphoma").get_json(), [])
        self.assertEqual(self.client.get("/api/cases/case-1").status_code, 404)
        own_attempt = self.client.post(
            "/api/orders/solo/owner", json={"user_id": "alice"},
        )
        self.assertEqual(own_attempt.status_code, 404)

        self._login("admin")
        moved_case = self.client.post(
            "/api/orders/case-base/owner", json={"user_id": "alice"},
        )
        self.assertEqual(moved_case.status_code, 200, moved_case.get_json())
        self.assertEqual(moved_case.get_json()["case_id"], "case-1")
        self.assertEqual(moved_case.get_json()["updated_orders"], 2)

        moved_solo = self.client.post(
            "/api/orders/solo/owner", json={"user_id": "alice"},
        )
        self.assertEqual(moved_solo.status_code, 200, moved_solo.get_json())
        self.assertEqual(moved_solo.get_json()["case_id"], "")

        missing_user = self.client.post(
            "/api/orders/solo/owner", json={"user_id": "nobody"},
        )
        self.assertEqual(missing_user.status_code, 400)

        self._login("alice")
        self.assertEqual(self.client.get("/api/orders/solo").status_code, 200)
        self.assertEqual(self.client.get("/api/cases/case-1").status_code, 200)
        case_ids = [row["id"] for row in self.client.get("/api/cases?service_id=lymphoma").get_json()]
        self.assertEqual(case_ids, ["case-1"])
        denied = self.client.post("/api/orders/solo/owner", json={"user_id": "admin"})
        self.assertEqual(denied.status_code, 403)

        with sqlite3.connect(target.DB_FILE) as db:
            owners = {
                row[0]: row[1]
                for row in db.execute(
                    "SELECT id, created_by_user_id FROM orders WHERE id IN ('case-base','case-germ','solo')"
                )
            }
            case_owner = db.execute(
                "SELECT created_by FROM analysis_cases WHERE id='case-1'"
            ).fetchone()[0]
        self.assertEqual(owners, {
            "case-base": "alice", "case-germ": "alice", "solo": "alice",
        })
        self.assertEqual(case_owner, "alice")

    def test_user_can_edit_own_profile_and_only_admin_can_change_role(self):
        self._login("alice")
        own = self.client.put("/api/users/alice", json={
            "name": "앨리스",
            "affiliation": "검사실",
            "phone": "010",
            "email": "alice@example.com",
        })
        self.assertEqual(own.status_code, 200, own.get_json())
        self.assertEqual(own.get_json()["user"]["name"], "앨리스")

        denied_role = self.client.put("/api/users/alice", json={
            "name": "앨리스", "role": "admin",
        })
        self.assertEqual(denied_role.status_code, 403)

        denied_other = self.client.put("/api/users/admin", json={
            "name": "바뀐관리자",
        })
        self.assertEqual(denied_other.status_code, 403)

        self._login("admin")
        last_admin = self.client.put("/api/users/admin", json={
            "name": "관리자", "role": "user",
        })
        self.assertEqual(last_admin.status_code, 400)

        promoted = self.client.put("/api/users/alice", json={
            "name": "앨리스",
            "affiliation": "검사실",
            "phone": "010",
            "email": "alice@example.com",
            "role": "admin",
        })
        self.assertEqual(promoted.status_code, 200, promoted.get_json())
        self.assertEqual(promoted.get_json()["user"]["role"], "admin")


if __name__ == "__main__":
    unittest.main()
