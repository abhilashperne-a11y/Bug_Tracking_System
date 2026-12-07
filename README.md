# Bug Tracking & Reporting System

A full-stack web application built with **Flask** and **MySQL** for reporting, triaging, assigning, tracking, and resolving software bugs across teams.

## Key Features

- **Role-Based Access Control (`user`, `developer`, `admin`)**
  - **Reporters (`user`)**: Report bugs with project links, repository URLs, categories, priorities, and file attachments; edit/delete their own bugs; assign bugs to active developers; collaborate in comments.
  - **Developers (`developer`)**: View assigned bugs (`/my-assigned-bugs`), claim unassigned bugs, transition status (`Open` → `In Progress` → `Resolved`) with required resolution notes, and comment on issues.
  - **Admins (`admin`)**: Manage team roles (`user` ↔ `developer`), activate/deactivate user accounts (`/admin/users`), triage/assign bugs, and moderate comments.
- **Dashboard & Analytics**:
  - Clickable summary cards for status (`Open`, `In Progress`, `Resolved`) and priority (`Critical`, `High`, `Medium`, `Low`).
  - Resolution progress bar.
  - Server-side search across bug ID, title, description, project, category, status, reporter, and assignee, combined with priority/status/category filters, sorting, and pagination.
- **Exports & Printing**:
  - Export filtered bug lists as **CSV** (`/export-bugs`).
  - Export individual bug reports (with comments and status history) as **PDF** (`/download-bug-pdf/<id>`) using ReportLab, plus print-friendly CSS.
- **Attachments & Previews**:
  - Secure upload validation (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.pdf`, `.txt`, `.zip`, max 5 MB) with randomized filenames, inline image previews, and replacement/removal on edit.
- **Audit Trail**:
  - Automatic `bug_status_history` logging displayed as both a visual Activity Timeline and Status History table.
- **Security**:
  - CSRF protection via Flask-WTF, Werkzeug password hashing, HTTPOnly/SameSite session cookies, SQL parameterization, safe redirect validation, and CSV formula-injection neutralization.

## Tech Stack

- **Backend**: Python 3, Flask, Flask-WTF, Werkzeug, ReportLab, Gunicorn
- **Database**: MySQL (`mysql-connector-python`)
- **Frontend**: Jinja2 templates, HTML5, CSS3, vanilla JavaScript

## Project Structure

```text
Bug_Tracking_System/
├── app.py                  # Flask routes, auth/role guards, exports, validation
├── database.py             # MySQL connection helpers
├── init_db.py              # Schema creation, idempotent migrations, admin CLI setup
├── schema.sql              # Reference MySQL DDL
├── requirements.txt        # Python dependencies
├── .env.example            # Sample environment configuration
├── static/
│   └── style.css           # Unified application & print stylesheet
├── templates/              # Jinja2 templates extending base.html
└── tests/
    └── test_app.py         # End-to-end integration & unit tests
```

## Local Setup

1. **Clone the repository**
   ```bash
   git clone <your-repo-url>
   cd Bug_Tracking_System
   ```

2. **Create and activate a virtual environment**
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   # macOS/Linux:
   source .venv/bin/activate
   ```

3. **Install dependencies**
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure environment variables**
   ```bash
   cp .env.example .env
   ```
   Edit `.env` with your MySQL credentials and a strong `SECRET_KEY`.

5. **Initialize the MySQL database & seed working demo data**
   ```bash
   python init_db.py --seed-demo
   ```
   Or create a custom admin account:
   ```bash
   python init_db.py --create-admin
   ```
   To clear all bugs and reseed fresh demo bugs + demo accounts (`alex.dev@demo.com`, `priya.dev@demo.com`, `sam.dev@demo.com`, `maya.reporter@demo.com`, `admin@demo.com` — password `DemoPass123!`):
   ```bash
   python init_db.py --reset-demo
   ```

6. **Run the application**
   ```bash
   python app.py
   ```
   Open `http://127.0.0.1:5000` in your browser.

   For production (Linux/macOS):
   ```bash
   gunicorn -w 4 -b 0.0.0.0:5000 app:app
   ```

## Running Tests

Tests run against an isolated MySQL database (`bug_tracking_test` by default, controlled via `TEST_DB_NAME`):

```bash
python -m unittest discover -s tests -v
```

GitHub Actions CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) automatically runs this test suite against MySQL 8.0 on every push and pull request to `main`.

## Cloud Deployment (Connected to GitHub)

GitHub Pages only serves static sites and cannot run Flask or MySQL. To host the live app directly from this repository, deployment configs are included for Python PaaS & Docker platforms:

- **Render (`render.yaml`)**: Connect this GitHub repo in Render as a Blueprint/Web Service, set `DB_HOST`, `DB_USER`, `DB_PASSWORD`, and `DB_NAME` to your managed MySQL instance, and initialize tables with `python init_db.py --create-admin`.
- **Railway / Heroku (`Procfile`)**: Uses `gunicorn --bind 0.0.0.0:$PORT --workers 2 app:app`.
- **Docker (`Dockerfile`)**:
  ```bash
  docker build -t bug-tracking-system .
  docker run -p 5000:5000 --env-file .env bug-tracking-system
  ```
- **Health Check**: `GET /health` returns HTTP `200` (`{"status": "ok"}`).

