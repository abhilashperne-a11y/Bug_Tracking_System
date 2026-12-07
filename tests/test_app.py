import io
import os
import re
import shutil
import tempfile
import unittest

# Configure isolated test database before importing app/database
os.environ["DB_NAME"] = os.environ.get("TEST_DB_NAME", "bug_tracking_test")
os.environ["SECRET_KEY"] = "test-secret-key-for-unit-tests"

from app import app, csv_safe_cell, is_valid_email, is_valid_website_url
from database import get_db_connection, get_server_connection
from init_db import DEMO_PASSWORD, create_admin, init_schema, seed_demo_data
from werkzeug.security import generate_password_hash


class BugTrackerTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_schema()
        cls.temp_uploads = tempfile.mkdtemp(prefix="bts_test_uploads_")
        app.config["UPLOAD_FOLDER"] = cls.temp_uploads
        app.config["TESTING"] = True

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.temp_uploads, ignore_errors=True)
        conn = get_server_connection()
        cur = conn.cursor()
        try:
            db_name = os.environ["DB_NAME"]
            cur.execute(f"DROP DATABASE IF EXISTS `{db_name}`")
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def setUp(self):
        self.client = app.test_client()
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            cur.execute("TRUNCATE TABLE bug_status_history")
            cur.execute("TRUNCATE TABLE bug_comments")
            cur.execute("TRUNCATE TABLE bugs")
            cur.execute("TRUNCATE TABLE users")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def _get_csrf(self, path):
        resp = self.client.get(path)
        html = resp.get_data(as_text=True)
        match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
        self.assertIsNotNone(match, f"CSRF token not found on {path}")
        return match.group(1)

    def _create_user(self, username, email, password, role="user", is_active=1):
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            cur.execute(
                """
                INSERT INTO users (username, email, password, role, is_active)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (username, email.lower(), generate_password_hash(password), role, is_active),
            )
            conn.commit()
            return cur.lastrowid
        finally:
            cur.close()
            conn.close()

    def _login(self, email, password):
        token = self._get_csrf("/login")
        return self.client.post(
            "/login",
            data={"csrf_token": token, "email": email, "password": password},
            follow_redirects=True,
        )

    def _logout(self):
        token = self._get_csrf("/dashboard")
        return self.client.post(
            "/logout",
            data={"csrf_token": token},
            follow_redirects=True,
        )

    def test_health_endpoint(self):
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json(), {"status": "ok"})

    def test_validation_helpers(self):
        self.assertTrue(is_valid_website_url("https://example.com"))
        self.assertTrue(is_valid_website_url("http://localhost:5000"))
        self.assertFalse(is_valid_website_url("javascript:alert(1)"))
        self.assertFalse(is_valid_website_url("not-a-url"))

        self.assertTrue(is_valid_email("alice@example.com"))
        self.assertFalse(is_valid_email("invalid-email"))

        self.assertEqual(csv_safe_cell("=SUM(A1:A2)"), "'=SUM(A1:A2)")
        self.assertEqual(csv_safe_cell("normal text"), "normal text")

    def test_register_login_and_flash_rendering(self):
        token = self._get_csrf("/register")
        bad_resp = self.client.post(
            "/register",
            data={
                "csrf_token": token,
                "username": "alice",
                "email": "alice@example.com",
                "password": "short",
            },
            follow_redirects=True,
        )
        self.assertIn("Password must be at least 8 characters!", bad_resp.get_data(as_text=True))

        good_resp = self.client.post(
            "/register",
            data={
                "csrf_token": token,
                "username": "alice",
                "email": "Alice@Example.com",
                "password": "Password123!",
            },
            follow_redirects=True,
        )
        self.assertEqual(good_resp.status_code, 200)
        self.assertIn("Registration successful!", good_resp.get_data(as_text=True))

        bad_login = self._login("alice@example.com", "wrongpass")
        self.assertIn("Invalid email or password!", bad_login.get_data(as_text=True))

        good_login = self._login("alice@example.com", "Password123!")
        self.assertIn("Login successful!", good_login.get_data(as_text=True))
        self.assertIn("Bug Dashboard", good_login.get_data(as_text=True))

    def test_full_bug_lifecycle_comments_exports_and_claim(self):
        reporter_id = self._create_user("reporter1", "rep@example.com", "Password123!", role="user")
        dev_id = self._create_user("dev1", "dev@example.com", "Password123!", role="developer")
        self.assertTrue(reporter_id and dev_id)

        self._login("rep@example.com", "Password123!")
        token = self._get_csrf("/report-bug")

        # Report bug with image attachment and localhost URL
        img_bytes = io.BytesIO(b"\x89PNG\r\n\x1a\nfake-png-content")
        report_resp = self.client.post(
            "/report-bug",
            data={
                "csrf_token": token,
                "project_name": "Portal App",
                "website_url": "http://localhost:3000/login",
                "repository_url": "https://github.com/org/portal",
                "title": "Login button unresponsive",
                "description": "Clicking login does nothing on Safari.",
                "category": "UI/UX",
                "priority": "Critical",
                "attachment": (img_bytes, "screenshot.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        html = report_resp.get_data(as_text=True)
        self.assertIn("Bug reported successfully!", html)
        self.assertIn("Login button unresponsive", html)
        self.assertIn("/preview-attachment/1", html)

        # Edit bug (including repository_url and category)
        edit_token = self._get_csrf("/edit-bug/1")
        edit_resp = self.client.post(
            "/edit-bug/1",
            data={
                "csrf_token": edit_token,
                "project_name": "Portal App",
                "website_url": "https://portal.example.com",
                "repository_url": "https://github.com/org/portal-v2",
                "title": "Login button unresponsive on Safari",
                "description": "Updated steps to reproduce.",
                "category": "Backend",
                "priority": "High",
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn("Bug updated successfully!", edit_resp.get_data(as_text=True))
        self.assertIn("https://github.com/org/portal-v2", edit_resp.get_data(as_text=True))

        # Test dashboard filters & CSV export
        dash = self.client.get("/dashboard?priority=High&category=Backend")
        self.assertIn("Login button unresponsive on Safari", dash.get_data(as_text=True))
        csv_resp = self.client.get("/export-bugs?priority=High")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("text/csv", csv_resp.content_type)
        self.assertIn("Login button unresponsive on Safari", csv_resp.get_data(as_text=True))

        # Test PDF export
        pdf_resp = self.client.get("/download-bug-pdf/1")
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp.mimetype, "application/pdf")

        self._logout()

        # Developer logs in, claims the unassigned bug, updates status, and comments
        self._login("dev@example.com", "Password123!")
        claim_token = self._get_csrf("/bug-details/1")
        claim_resp = self.client.post(
            "/claim-bug/1",
            data={"csrf_token": claim_token},
            follow_redirects=True,
        )
        self.assertIn("You have claimed this bug!", claim_resp.get_data(as_text=True))

        # Resolving without resolution notes should fail
        status_token = self._get_csrf("/bug-details/1")
        fail_resolve = self.client.post(
            "/update-status/1",
            data={"csrf_token": status_token, "status": "Resolved", "resolution": ""},
            follow_redirects=True,
        )
        self.assertIn("Please enter resolution notes", fail_resolve.get_data(as_text=True))

        # Resolving with notes succeeds
        ok_resolve = self.client.post(
            "/update-status/1",
            data={
                "csrf_token": status_token,
                "status": "Resolved",
                "resolution": "Fixed event listener binding.",
            },
            follow_redirects=True,
        )
        self.assertIn("Bug status updated successfully!", ok_resolve.get_data(as_text=True))
        self.assertIn("Fixed event listener binding.", ok_resolve.get_data(as_text=True))

        # Developer comments
        dev_comment = self.client.post(
            "/add-comment/1",
            data={"csrf_token": status_token, "comment": "Deployed fix to staging."},
            follow_redirects=True,
        )
        self.assertIn("Deployed fix to staging.", dev_comment.get_data(as_text=True))
        self._logout()

        # Reporter can also reply in comments!
        self._login("rep@example.com", "Password123!")
        rep_token = self._get_csrf("/bug-details/1")
        rep_comment = self.client.post(
            "/add-comment/1",
            data={"csrf_token": rep_token, "comment": "Verified working on Safari!"},
            follow_redirects=True,
        )
        self.assertIn("Verified working on Safari!", rep_comment.get_data(as_text=True))

    def test_admin_panel_role_and_deactivation(self):
        create_admin("superadmin", "admin@example.com", "AdminPass123!")
        uid = self._create_user("bob", "bob@example.com", "Password123!", role="user")

        # Non-admin blocked from /admin/users
        self._login("bob@example.com", "Password123!")
        blocked = self.client.get("/admin/users", follow_redirects=True)
        self.assertIn("Admin access required!", blocked.get_data(as_text=True))
        self._logout()

        # Admin views /admin/users, promotes Bob to developer, then deactivates Bob
        self._login("admin@example.com", "AdminPass123!")
        admin_page = self.client.get("/admin/users")
        self.assertEqual(admin_page.status_code, 200)
        self.assertIn("User Management", admin_page.get_data(as_text=True))
        self.assertIn("bob@example.com", admin_page.get_data(as_text=True))

        token = self._get_csrf("/admin/users")
        role_resp = self.client.post(
            "/admin/users",
            data={
                "csrf_token": token,
                "action": "change_role",
                "user_id": str(uid),
                "role": "developer",
            },
            follow_redirects=True,
        )
        self.assertIn("User role updated successfully.", role_resp.get_data(as_text=True))

        deact_resp = self.client.post(
            "/admin/users",
            data={
                "csrf_token": token,
                "action": "toggle_active",
                "user_id": str(uid),
            },
            follow_redirects=True,
        )
        self.assertIn("User account deactivated successfully.", deact_resp.get_data(as_text=True))
        self._logout()

        # Deactivated user cannot log in
        login_resp = self._login("bob@example.com", "Password123!")
        self.assertIn("Your account has been deactivated", login_resp.get_data(as_text=True))

    def test_developer_registration_and_demo_characters(self):
        # Tampering role=admin on public registration is rejected
        token = self._get_csrf("/register")
        bad_role = self.client.post(
            "/register",
            data={
                "csrf_token": token,
                "username": "sneaky",
                "email": "sneaky@example.com",
                "role": "admin",
                "password": "Password123!",
            },
            follow_redirects=True,
        )
        self.assertIn("Please select a valid account role!", bad_role.get_data(as_text=True))

        # Registering as developer works and grants /my-assigned-bugs access
        dev_reg = self.client.post(
            "/register",
            data={
                "csrf_token": token,
                "username": "newdev",
                "email": "newdev@example.com",
                "role": "developer",
                "password": "Password123!",
            },
            follow_redirects=True,
        )
        self.assertIn("Registration successful!", dev_reg.get_data(as_text=True))
        self._login("newdev@example.com", "Password123!")
        assigned_page = self.client.get("/my-assigned-bugs")
        self.assertEqual(assigned_page.status_code, 200)
        self.assertIn("My Assigned Bugs", assigned_page.get_data(as_text=True))
        self._logout()

        # Seed demo data and verify multiple developer character logins
        seed_demo_data(reset_bugs=True, upload_dir=self.temp_uploads)
        for dev_email in ("alex.dev@demo.com", "priya.dev@demo.com", "sam.dev@demo.com"):
            resp = self._login(dev_email, DEMO_PASSWORD)
            self.assertIn("Login successful!", resp.get_data(as_text=True))
            my_assigned = self.client.get("/my-assigned-bugs")
            self.assertEqual(my_assigned.status_code, 200)
            self._logout()

        # Login page renders the quick demo login cards
        login_page = self.client.get("/login").get_data(as_text=True)
        self.assertIn("Alex Rivera", login_page)
        self.assertIn("Priya Nair", login_page)
        self.assertIn("Sam Chen", login_page)

        # Reporter can choose a developer right on /report-bug and reassign from /dashboard
        self._login("maya.reporter@demo.com", DEMO_PASSWORD)
        report_page = self.client.get("/report-bug").get_data(as_text=True)
        self.assertIn("Alex Rivera", report_page)
        self.assertIn("Priya Nair", report_page)

        rep_token = self._get_csrf("/report-bug")
        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)
        try:
            cur.execute("SELECT id FROM users WHERE email = 'priya.dev@demo.com'")
            priya_id = cur.fetchone()["id"]
        finally:
            cur.close()
            conn.close()

        created = self.client.post(
            "/report-bug",
            data={
                "csrf_token": rep_token,
                "project_name": "Demo Site",
                "website_url": "https://demo.example.com",
                "title": "Pre-assigned bug",
                "description": "Assigned during report creation.",
                "category": "General",
                "priority": "Medium",
                "assigned_to": str(priya_id),
            },
            follow_redirects=True,
        )
        self.assertIn("Priya Nair", created.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
