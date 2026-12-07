"""Initialize or migrate the MySQL database schema and optionally seed an admin user."""

import argparse
import getpass
import os

from werkzeug.security import generate_password_hash
from database import get_db_connection, get_server_connection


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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Initialize Bug Tracking System database.")
    parser.add_argument("--create-admin", action="store_true", help="Create or promote an admin account")
    parser.add_argument("--username", help="Admin username")
    parser.add_argument("--email", help="Admin email")
    parser.add_argument("--password", help="Admin password (prompted if omitted)")
    args = parser.parse_args()

    init_schema()

    if args.create_admin:
        uname = args.username or input("Admin username: ").strip()
        uemail = args.email or input("Admin email: ").strip()
        upass = args.password or getpass.getpass("Admin password (min 8 chars): ")
        create_admin(uname, uemail, upass)
