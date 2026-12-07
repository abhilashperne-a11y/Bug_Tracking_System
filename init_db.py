"""Initialize or migrate the MySQL database schema, seed demo data, and create admin users."""

import argparse
import getpass
import os
import uuid

from werkzeug.security import generate_password_hash
from database import BASE_DIR, get_db_connection, get_server_connection

DEMO_PASSWORD = "DemoPass123!"

DEMO_USERS = [
    ("Alex Rivera", "alex.dev@demo.com", "developer"),
    ("Priya Nair", "priya.dev@demo.com", "developer"),
    ("Sam Chen", "sam.dev@demo.com", "developer"),
    ("Maya Lin", "maya.reporter@demo.com", "user"),
    ("Jordan Blake", "admin@demo.com", "admin"),
]


def column_exists(cursor, db_name, table_name, column_name):
    cursor.execute(
        """
        SELECT COUNT(*)
        FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = %s
          AND TABLE_NAME = %s
          AND COLUMN_NAME = %s
        """,
        (db_name, table_name, column_name),
    )
    return cursor.fetchone()[0] > 0


def init_schema():
    db_name = os.getenv("DB_NAME", "bug_tracking")

    server_conn = get_server_connection()
    server_cur = server_conn.cursor()
    try:
        server_cur.execute(
            f"CREATE DATABASE IF NOT EXISTS `{db_name}` "
            "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
        )
        server_conn.commit()
    finally:
        server_cur.close()
        server_conn.close()

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INT NOT NULL AUTO_INCREMENT,
                username VARCHAR(100) NOT NULL,
                email VARCHAR(100) NOT NULL,
                password VARCHAR(255) NOT NULL,
                role VARCHAR(20) NOT NULL DEFAULT 'user',
                is_active TINYINT(1) NOT NULL DEFAULT 1,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (id),
                UNIQUE KEY email (email)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
            """
        )

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS bugs (
                id INT NOT NULL AUTO_INCREMENT,
                title VARCHAR(200) NOT NULL,
                description TEXT NOT NULL,
                category VARCHAR(50) NOT NULL DEFAULT 'General',
                priority VARCHAR(50) DEFAULT 'Medium',
                status VARCHAR(50) DEFAULT 'Open',
                reported_by INT DEFAULT NULL,
                assigned_to INT DEFAULT NULL,
                project_name VARCHAR(150) DEFAULT NULL,
                website_url VARCHAR(255) DEFAULT NULL,
                repository_url VARCHAR(500) DEFAULT NULL,
                attachment VARCHAR(255) DEFAULT NULL,
                resolution TEXT,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                PRIMARY KEY (id),
                KEY reported_by (reported_by),
                KEY assigned_to (assigned_to),
                CONSTRAINT bugs_ibfk_1 FOREIGN KEY (reported_by) REFERENCES users (id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
            """
        )

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS bug_comments (
                id INT NOT NULL AUTO_INCREMENT,
                bug_id INT NOT NULL,
                user_id INT NOT NULL,
                comment TEXT NOT NULL,
                created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (id),
                KEY bug_id (bug_id),
                KEY user_id (user_id),
                CONSTRAINT bug_comments_ibfk_1 FOREIGN KEY (bug_id) REFERENCES bugs (id) ON DELETE CASCADE,
                CONSTRAINT bug_comments_ibfk_2 FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
            """
        )

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS bug_status_history (
                id INT NOT NULL AUTO_INCREMENT,
                bug_id INT NOT NULL,
                changed_by INT NOT NULL,
                old_status VARCHAR(50) DEFAULT NULL,
                new_status VARCHAR(50) NOT NULL,
                changed_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (id),
                KEY bug_id (bug_id),
                KEY changed_by (changed_by),
                CONSTRAINT bug_status_history_ibfk_1 FOREIGN KEY (bug_id) REFERENCES bugs (id) ON DELETE CASCADE,
                CONSTRAINT bug_status_history_ibfk_2 FOREIGN KEY (changed_by) REFERENCES users (id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
            """
        )

        # Idempotent column migrations for existing databases
        if not column_exists(cur, db_name, "users", "is_active"):
            cur.execute(
                "ALTER TABLE users ADD COLUMN is_active TINYINT(1) NOT NULL DEFAULT 1 AFTER role"
            )

        if not column_exists(cur, db_name, "bugs", "category"):
            cur.execute(
                "ALTER TABLE bugs ADD COLUMN category VARCHAR(50) NOT NULL DEFAULT 'General' AFTER description"
            )

        if not column_exists(cur, db_name, "bugs", "updated_at"):
            cur.execute(
                "ALTER TABLE bugs ADD COLUMN updated_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP AFTER created_at"
            )

        conn.commit()
        print(f"Database '{db_name}' initialized and migrated successfully.")
    finally:
        cur.close()
        conn.close()


def create_admin(username, email, password):
    email = email.strip().lower()
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")

    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT id FROM users WHERE email = %s", (email,))
        existing = cur.fetchone()
        hashed = generate_password_hash(password)
        if existing:
            cur.execute(
                "UPDATE users SET username = %s, password = %s, role = 'admin', is_active = 1 WHERE id = %s",
                (username.strip(), hashed, existing["id"]),
            )
            print(f"Existing user '{email}' promoted to admin.")
        else:
            cur.execute(
                "INSERT INTO users (username, email, password, role, is_active) VALUES (%s, %s, %s, 'admin', 1)",
                (username.strip(), email, hashed),
            )
            print(f"Admin user '{email}' created.")
        conn.commit()
    finally:
        cur.close()
        conn.close()


def _create_sample_screenshot(upload_dir=None):
    """Generate a clean sample PNG attachment for the demo bug."""
    upload_dir = upload_dir or os.path.join(BASE_DIR, "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    filename = f"demo_{uuid.uuid4().hex[:12]}.png"
    filepath = os.path.join(upload_dir, filename)
    try:
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (640, 260), color=(248, 250, 252))
        draw = ImageDraw.Draw(img)
        draw.rectangle([(0, 0), (639, 52)], fill=(30, 58, 138))
        draw.text((20, 18), "ShopEase Web - Safari Checkout Error", fill=(255, 255, 255))
        draw.rectangle([(24, 76), (616, 224)], outline=(220, 38, 38), width=2)
        draw.text((42, 98), "Console Error: TypeError: null is not an object", fill=(153, 27, 27))
        draw.text((42, 132), "Button #checkout-submit disabled after address autofill.", fill=(51, 65, 85))
        draw.text((42, 172), "Reproduced on iOS Safari 18.2 / Viewport 390x844", fill=(100, 116, 139))
        img.save(filepath, format="PNG")
        return filename
    except Exception:
        return None


def seed_demo_data(reset_bugs=False, upload_dir=None):
    """Ensure demo characters exist and optionally replace all bugs with working demo data."""
    target_upload_dir = upload_dir or os.path.join(BASE_DIR, "uploads")
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)

    try:
        hashed_pw = generate_password_hash(DEMO_PASSWORD)
        user_ids = {}

        for username, email, role in DEMO_USERS:
            cur.execute("SELECT id FROM users WHERE email = %s", (email,))
            existing = cur.fetchone()
            if existing:
                cur.execute(
                    """
                    UPDATE users
                    SET username = %s, password = %s, role = %s, is_active = 1
                    WHERE id = %s
                    """,
                    (username, hashed_pw, role, existing["id"]),
                )
                user_ids[email] = existing["id"]
            else:
                cur.execute(
                    """
                    INSERT INTO users (username, email, password, role, is_active)
                    VALUES (%s, %s, %s, %s, 1)
                    """,
                    (username, email, hashed_pw, role),
                )
                user_ids[email] = cur.lastrowid

        if reset_bugs:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            cur.execute("TRUNCATE TABLE bug_status_history")
            cur.execute("TRUNCATE TABLE bug_comments")
            cur.execute("TRUNCATE TABLE bugs")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")

            if os.path.isdir(target_upload_dir):
                for entry in os.listdir(target_upload_dir):
                    if entry != ".gitkeep":
                        try:
                            os.remove(os.path.join(target_upload_dir, entry))
                        except OSError:
                            pass

        cur.execute("SELECT COUNT(*) AS cnt FROM bugs")
        existing_bug_count = cur.fetchone()["cnt"]

        if existing_bug_count == 0:
            alex_id = user_ids["alex.dev@demo.com"]
            priya_id = user_ids["priya.dev@demo.com"]
            sam_id = user_ids["sam.dev@demo.com"]
            maya_id = user_ids["maya.reporter@demo.com"]

            screenshot_file = _create_sample_screenshot(target_upload_dir)

            demo_bugs = [
                {
                    "project_name": "ShopEase Web",
                    "website_url": "https://shopease-demo.example.com/checkout",
                    "repository_url": "https://github.com/abhilashperne-a11y/Bug_Tracking_System",
                    "title": "Checkout button unresponsive on mobile Safari",
                    "description": (
                        "1. Open the cart page on iOS Safari (390px viewport).\n"
                        "2. Autofill the shipping address.\n"
                        "3. Tap 'Proceed to Payment'.\n"
                        "Expected: Navigates to payment step.\n"
                        "Actual: Button stays disabled and throws TypeError in console."
                    ),
                    "category": "UI/UX",
                    "priority": "Critical",
                    "status": "In Progress",
                    "reported_by": maya_id,
                    "assigned_to": alex_id,
                    "attachment": screenshot_file,
                    "resolution": None,
                    "history": [("Open", "In Progress", alex_id)],
                    "comments": [
                        (alex_id, "Reproduced on Safari 18.2. Autofill skips the 'input' event; switching listener to 'change' + 'input'."),
                        (maya_id, "Thanks Alex! Attaching the console error screenshot for reference."),
                    ],
                },
                {
                    "project_name": "CloudPulse API",
                    "website_url": "https://api.cloudpulse.example.com/v1/events",
                    "repository_url": "https://github.com/abhilashperne-a11y/Bug_Tracking_System",
                    "title": "Rate limiter returns HTTP 500 instead of 429 on burst traffic",
                    "description": (
                        "Sending more than 100 requests/second from one API key causes Redis key TTL "
                        "to return None and triggers an unhandled TypeError instead of HTTP 429."
                    ),
                    "category": "Backend",
                    "priority": "Critical",
                    "status": "Open",
                    "reported_by": maya_id,
                    "assigned_to": priya_id,
                    "attachment": None,
                    "resolution": None,
                    "history": [],
                    "comments": [
                        (priya_id, "Investigating the sliding-window Lua script in the rate limiter middleware."),
                    ],
                },
                {
                    "project_name": "FinTrack Portal",
                    "website_url": "https://fintrack.example.com/reports",
                    "repository_url": "https://github.com/abhilashperne-a11y/Bug_Tracking_System",
                    "title": "CSV export leaves spreadsheet formula prefixes unescaped",
                    "description": (
                        "Bug titles starting with '=' or '+' are written verbatim into CSV downloads, "
                        "which can execute formulas when opened in Excel."
                    ),
                    "category": "Security",
                    "priority": "High",
                    "status": "Resolved",
                    "reported_by": maya_id,
                    "assigned_to": sam_id,
                    "attachment": None,
                    "resolution": "Added csv_safe_cell() sanitization prefixing leading =, +, -, @, tab, and CR characters with an apostrophe.",
                    "history": [
                        ("Open", "In Progress", sam_id),
                        ("In Progress", "Resolved", sam_id),
                    ],
                    "comments": [
                        (sam_id, "Patched CSV exporter and added unit tests covering formula prefixes."),
                        (maya_id, "Verified exported CSV opens safely without formula evaluation."),
                    ],
                },
                {
                    "project_name": "EduStream LMS",
                    "website_url": "https://edustream.example.com/dashboard",
                    "repository_url": "https://github.com/abhilashperne-a11y/Bug_Tracking_System",
                    "title": "Dashboard pagination resets selected status filter",
                    "description": (
                        "Clicking Page 2 while filtering by 'In Progress' drops the status filter "
                        "and loads unfiltered records."
                    ),
                    "category": "UI/UX",
                    "priority": "Medium",
                    "status": "Resolved",
                    "reported_by": alex_id,
                    "assigned_to": priya_id,
                    "attachment": None,
                    "resolution": "Moved priority, status, category, and sort parameters server-side and preserved query args in pagination links.",
                    "history": [
                        ("Open", "In Progress", priya_id),
                        ("In Progress", "Resolved", priya_id),
                    ],
                    "comments": [
                        (priya_id, "Fixed pagination URL builder to retain q, priority, status, category, and sort."),
                    ],
                },
                {
                    "project_name": "DevDocs Hub",
                    "website_url": "https://devdocs.example.com/search",
                    "repository_url": "https://github.com/abhilashperne-a11y/Bug_Tracking_System",
                    "title": "Search query slows down when filtering across 50k+ archived records",
                    "description": (
                        "Full-text search with leading wildcards takes >3.5s on large projects. "
                        "Unassigned—ready for a developer to claim and optimize."
                    ),
                    "category": "Performance",
                    "priority": "High",
                    "status": "Open",
                    "reported_by": maya_id,
                    "assigned_to": None,
                    "attachment": None,
                    "resolution": None,
                    "history": [],
                    "comments": [],
                },
                {
                    "project_name": "FinTrack Portal",
                    "website_url": "https://fintrack.example.com/exports/pdf",
                    "repository_url": "https://github.com/abhilashperne-a11y/Bug_Tracking_System",
                    "title": "MySQL connections not closed when PDF generation raises early",
                    "description": (
                        "If ReportLab raises an exception while rendering malformed HTML entities, "
                        "the database cursor stays open under load."
                    ),
                    "category": "Database",
                    "priority": "High",
                    "status": "In Progress",
                    "reported_by": alex_id,
                    "assigned_to": sam_id,
                    "attachment": None,
                    "resolution": None,
                    "history": [("Open", "In Progress", sam_id)],
                    "comments": [
                        (sam_id, "Wrapped DB queries in try/finally blocks and verified connection cleanup."),
                    ],
                },
                {
                    "project_name": "ShopEase Web",
                    "website_url": "https://shopease-demo.example.com/theme",
                    "repository_url": None,
                    "title": "Priority badge text contrast below WCAG AA on mobile view",
                    "description": (
                        "Medium priority yellow badge contrast ratio is 3.4:1 on small screens. "
                        "Unassigned—available for UI developer pickup."
                    ),
                    "category": "UI/UX",
                    "priority": "Low",
                    "status": "Open",
                    "reported_by": maya_id,
                    "assigned_to": None,
                    "attachment": None,
                    "resolution": None,
                    "history": [],
                    "comments": [],
                },
                {
                    "project_name": "CloudPulse API",
                    "website_url": "https://api.cloudpulse.example.com/webhooks",
                    "repository_url": "https://github.com/abhilashperne-a11y/Bug_Tracking_System",
                    "title": "Webhook retry schedule ignores exponential backoff cap",
                    "description": (
                        "Failed webhook deliveries wait linearly instead of capping at 15 minutes "
                        "after the fourth retry attempt."
                    ),
                    "category": "General",
                    "priority": "Medium",
                    "status": "Open",
                    "reported_by": maya_id,
                    "assigned_to": priya_id,
                    "attachment": None,
                    "resolution": None,
                    "history": [],
                    "comments": [],
                },
            ]

            for item in demo_bugs:
                cur.execute(
                    """
                    INSERT INTO bugs (
                        project_name, website_url, repository_url,
                        title, description, category, priority, status,
                        reported_by, assigned_to, attachment, resolution
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        item["project_name"],
                        item["website_url"],
                        item["repository_url"],
                        item["title"],
                        item["description"],
                        item["category"],
                        item["priority"],
                        item["status"],
                        item["reported_by"],
                        item["assigned_to"],
                        item["attachment"],
                        item["resolution"],
                    ),
                )
                bug_id = cur.lastrowid

                for old_s, new_s, changed_by in item["history"]:
                    cur.execute(
                        """
                        INSERT INTO bug_status_history (bug_id, changed_by, old_status, new_status)
                        VALUES (%s, %s, %s, %s)
                        """,
                        (bug_id, changed_by, old_s, new_s),
                    )

                for commenter_id, text in item["comments"]:
                    cur.execute(
                        """
                        INSERT INTO bug_comments (bug_id, user_id, comment)
                        VALUES (%s, %s, %s)
                        """,
                        (bug_id, commenter_id, text),
                    )

            print(f"Seeded {len(demo_bugs)} demo bugs and {len(DEMO_USERS)} demo characters.")
        else:
            print(f"Demo users ensured; kept {existing_bug_count} existing bugs (use --reset-demo to replace).")

        conn.commit()
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Initialize Bug Tracking System database.")
    parser.add_argument("--create-admin", action="store_true", help="Create or promote an admin account")
    parser.add_argument("--seed-demo", action="store_true", help="Seed demo users and demo bugs (if empty)")
    parser.add_argument("--reset-demo", action="store_true", help="Delete all current bugs and seed fresh demo data")
    parser.add_argument("--username", help="Admin username")
    parser.add_argument("--email", help="Admin email")
    parser.add_argument("--password", help="Admin password (prompted if omitted)")
    args = parser.parse_args()

    init_schema()

    if args.reset_demo:
        seed_demo_data(reset_bugs=True)
    elif args.seed_demo:
        seed_demo_data(reset_bugs=False)

    if args.create_admin:
        uname = args.username or input("Admin username: ").strip()
        uemail = args.email or input("Admin email: ").strip()
        upass = args.password or getpass.getpass("Admin password (min 8 chars): ")
        create_admin(uname, uemail, upass)
