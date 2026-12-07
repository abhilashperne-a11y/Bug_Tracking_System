import csv
import os
import re
import uuid
from functools import wraps
from io import BytesIO, StringIO
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from flask import (
    Flask,
    Response,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from flask_wtf.csrf import CSRFProtect
from mysql.connector.errors import IntegrityError
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from database import get_db_connection


# ==============================
# FLASK CONFIGURATION
# ==============================

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

app.secret_key = os.environ.get(
    "SECRET_KEY",
    "bug_tracker_dev_secret_2026",
)

app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (
    os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true"
)

UPLOAD_FOLDER = os.path.join(app.root_path, "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024

ALLOWED_EXTENSIONS = {
    "png",
    "jpg",
    "jpeg",
    "gif",
    "webp",
    "pdf",
    "txt",
    "zip",
}
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}

csrf = CSRFProtect(app)

ALLOWED_PRIORITIES = ["Low", "Medium", "High", "Critical"]
ALLOWED_STATUSES = ["Open", "In Progress", "Resolved"]
ALLOWED_CATEGORIES = [
    "General",
    "UI/UX",
    "Backend",
    "Performance",
    "Security",
    "Database",
    "Other",
]
ALLOWED_SORTS = {
    "newest": "bugs.created_at DESC, bugs.id DESC",
    "oldest": "bugs.created_at ASC, bugs.id ASC",
    "priority_desc": (
        "FIELD(bugs.priority, 'Critical', 'High', 'Medium', 'Low'), "
        "bugs.created_at DESC"
    ),
    "priority_asc": (
        "FIELD(bugs.priority, 'Low', 'Medium', 'High', 'Critical'), "
        "bugs.created_at DESC"
    ),
}

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ==============================
# ATTACHMENT & VALIDATION HELPERS
# ==============================

def allowed_file(filename):
    return (
        "." in filename
        and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS
    )


def is_image_attachment(filename):
    if not filename or "." not in filename:
        return False
    return filename.rsplit(".", 1)[1].lower() in IMAGE_EXTENSIONS


def prepare_attachment_save(attachment):
    """Validate an uploaded FileStorage object and return (saved_filename, full_path) or (None, None)."""
    if not attachment or not attachment.filename:
        return None, None

    original_filename = secure_filename(attachment.filename)
    if not original_filename or not allowed_file(original_filename):
        raise ValueError(
            "Invalid attachment type. Allowed: PNG, JPG, JPEG, GIF, WEBP, PDF, TXT, ZIP."
        )

    extension = original_filename.rsplit(".", 1)[1].lower()
    saved_filename = f"{uuid.uuid4().hex}.{extension}"
    attachment_path = os.path.join(app.config["UPLOAD_FOLDER"], saved_filename)
    return saved_filename, attachment_path


def remove_attachment(filename):
    """Safely remove an attachment from the private upload folder."""
    if not filename:
        return

    safe_filename = os.path.basename(filename)
    file_path = os.path.join(app.config["UPLOAD_FOLDER"], safe_filename)

    try:
        if os.path.isfile(file_path):
            os.remove(file_path)
    except OSError:
        app.logger.exception("Could not remove attachment: %s", safe_filename)


def is_valid_website_url(value):
    try:
        parsed = urlparse(value)
        hostname = parsed.hostname or ""
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return False
        return hostname == "localhost" or "." in hostname
    except Exception:
        return False


def is_valid_email(value):
    return bool(value and len(value) <= 100 and EMAIL_REGEX.match(value))


def is_safe_redirect(target):
    if not target:
        return False
    parsed = urlparse(target)
    return (
        not parsed.scheme
        and not parsed.netloc
        and target.startswith("/")
        and not target.startswith("//")
    )


def csv_safe_cell(value):
    """Neutralize spreadsheet formula injection in exported CSV cells."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def get_bug_by_id(cursor, bug_id):
    cursor.execute("SELECT * FROM bugs WHERE id = %s", (bug_id,))
    return cursor.fetchone()


def get_active_developers(cursor, exclude_user_id=None):
    if exclude_user_id is not None:
        cursor.execute(
            """
            SELECT id, username
            FROM users
            WHERE role = 'developer'
              AND is_active = 1
              AND id != %s
            ORDER BY username
            """,
            (exclude_user_id,),
        )
    else:
        cursor.execute(
            """
            SELECT id, username
            FROM users
            WHERE role = 'developer'
              AND is_active = 1
            ORDER BY username
            """
        )
    return cursor.fetchall()


# ==============================
# ERROR HANDLERS
# ==============================

@app.errorhandler(403)
def forbidden_error(error):
    return (
        render_template(
            "error.html",
            code=403,
            title="Access Denied",
            message="You do not have permission to perform this action.",
        ),
        403,
    )


@app.errorhandler(404)
def not_found_error(error):
    return (
        render_template(
            "error.html",
            code=404,
            title="Page Not Found",
            message="The requested bug or page could not be found.",
        ),
        404,
    )


@app.errorhandler(413)
def request_entity_too_large(error):
    return (
        render_template(
            "error.html",
            code=413,
            title="Attachment Too Large",
            message="Attachment is too large. Maximum upload size is 5 MB.",
        ),
        413,
    )


@app.errorhandler(500)
def internal_server_error(error):
    return (
        render_template(
            "error.html",
            code=500,
            title="Internal Server Error",
            message="Something went wrong on our end. Please try again later.",
        ),
        500,
    )


# ==============================
# LOGIN / ROLE HELPERS
# ==============================

@app.before_request
def sync_session_user():
    """Keep session username and role synchronized with the database and enforce active status."""
    if request.endpoint == "static" or "user_id" not in session:
        return None

    connection = None
    cursor = None
    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            "SELECT username, role, is_active FROM users WHERE id = %s",
            (session["user_id"],),
        )
        user = cursor.fetchone()
    except Exception:
        app.logger.exception("Session sync failed")
        return None
    finally:
        if cursor is not None:
            cursor.close()
        if connection is not None:
            connection.close()

    if user is None or not user.get("is_active", 1):
        session.clear()
        flash("Your account session is no longer active.", "error")
        return redirect(url_for("login"))

    session["username"] = user["username"]
    session["role"] = user["role"]
    return None


def login_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if "user_id" not in session:
            flash("Please login first!", "error")
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped_view


def developer_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if "user_id" not in session:
            flash("Please login first!", "error")
            return redirect(url_for("login"))
        if session.get("role") != "developer":
            flash("Developer access required!", "error")
            return redirect(url_for("dashboard"))
        return view(*args, **kwargs)

    return wrapped_view


def admin_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if "user_id" not in session:
            flash("Please login first!", "error")
            return redirect(url_for("login"))
        if session.get("role") != "admin":
            flash("Admin access required!", "error")
            return redirect(url_for("dashboard"))
        return view(*args, **kwargs)

    return wrapped_view


def can_view_bug(bug):
    return "user_id" in session


def assigned_developer_required(bug):
    return (
        session.get("role") == "developer"
        and bug["assigned_to"] == session.get("user_id")
    )


def can_manage_bug(bug):
    return (
        bug["reported_by"] == session.get("user_id")
        or session.get("role") == "admin"
    )


def can_update_bug_status(bug):
    return assigned_developer_required(bug) or session.get("role") == "admin"


def can_comment_on_bug(bug):
    return (
        assigned_developer_required(bug)
        or bug["reported_by"] == session.get("user_id")
        or session.get("role") == "admin"
    )


# ==============================
# DASHBOARD QUERY BUILDER
# ==============================

def build_bug_filters(search_query, priority_filter, status_filter, category_filter):
    """Build SQL WHERE clauses and parameter lists for search and attribute filters."""
    search_clauses = []
    search_params = []

    if search_query:
        pattern = f"%{search_query}%"
        search_clauses.append(
            "("
            "CAST(bugs.id AS CHAR) = %s "
            "OR bugs.title LIKE %s "
            "OR bugs.description LIKE %s "
            "OR bugs.project_name LIKE %s "
            "OR bugs.status LIKE %s "
            "OR bugs.category LIKE %s "
            "OR reporter.username LIKE %s "
            "OR COALESCE(assigned_user.username, '') LIKE %s"
            ")"
        )
        search_params.extend([search_query] + [pattern] * 7)

    filter_clauses = list(search_clauses)
    filter_params = list(search_params)

    if priority_filter in ALLOWED_PRIORITIES:
        filter_clauses.append("bugs.priority = %s")
        filter_params.append(priority_filter)

    if status_filter in ALLOWED_STATUSES:
        filter_clauses.append("bugs.status = %s")
        filter_params.append(status_filter)

    if category_filter in ALLOWED_CATEGORIES:
        filter_clauses.append("bugs.category = %s")
        filter_params.append(category_filter)

    search_where = f"WHERE {' AND '.join(search_clauses)}" if search_clauses else ""
    filter_where = f"WHERE {' AND '.join(filter_clauses)}" if filter_clauses else ""
    return search_where, search_params, filter_where, filter_params


# ==============================
# HOME
# ==============================

@app.route("/")
def home():
    return render_template("index.html")


# ==============================
# LOGIN
# ==============================

@app.route("/login", methods=["GET", "POST"])
def login():
    if "user_id" in session:
        return redirect(url_for("dashboard"))

    demo_enabled = os.getenv("ENABLE_DEMO_LOGIN", "true").lower() == "true"

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        try:
            cursor.execute(
                "SELECT * FROM users WHERE email = %s",
                (email,),
            )
            user = cursor.fetchone()
        finally:
            cursor.close()
            connection.close()

        if user and check_password_hash(user["password"], password):
            if not user.get("is_active", 1):
                flash(
                    "Your account has been deactivated. Contact an administrator.",
                    "error",
                )
                return render_template(
                    "login.html",
                    email=email,
                    demo_enabled=demo_enabled,
                )

            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["role"] = user["role"]

            flash("Login successful!", "success")
            return redirect(url_for("dashboard"))

        flash("Invalid email or password!", "error")
        return render_template(
            "login.html",
            email=email,
            demo_enabled=demo_enabled,
        )

    return render_template("login.html", email="", demo_enabled=demo_enabled)


# ==============================
# REGISTER
# Public registration supports Reporter (user) or Developer (developer)
# ==============================

@app.route("/register", methods=["GET", "POST"])
def register():
    if "user_id" in session:
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        role = request.form.get("role", "user").strip().lower() or "user"

        form_data = {"username": username, "email": email, "role": role}

        if not username or not email or not password:
            flash("Please fill in all fields!", "error")
            return render_template("register.html", form_data=form_data)

        if role not in ("user", "developer"):
            flash("Please select a valid account role!", "error")
            return render_template("register.html", form_data=form_data)

        if len(username) > 100:
            flash("Username cannot exceed 100 characters!", "error")
            return render_template("register.html", form_data=form_data)

        if not is_valid_email(email):
            flash("Please enter a valid email address!", "error")
            return render_template("register.html", form_data=form_data)

        if len(password) < 8:
            flash("Password must be at least 8 characters!", "error")
            return render_template("register.html", form_data=form_data)

        hashed_password = generate_password_hash(password)

        connection = get_db_connection()
        cursor = connection.cursor()

        try:
            cursor.execute(
                """
                INSERT INTO users (username, email, password, role, is_active)
                VALUES (%s, %s, %s, %s, 1)
                """,
                (username, email, hashed_password, role),
            )
            connection.commit()

            flash("Registration successful! Please log in.", "success")
            return redirect(url_for("login"))

        except IntegrityError:
            connection.rollback()
            flash("That email address is already registered!", "error")
            return render_template("register.html", form_data=form_data)

        finally:
            cursor.close()
            connection.close()

    return render_template("register.html", form_data={})


# ==============================
# REPORT BUG
# ==============================

@app.route("/report-bug", methods=["GET", "POST"])
@login_required
def report_bug():
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)
    try:
        developers = get_active_developers(cursor, exclude_user_id=session["user_id"])
    finally:
        cursor.close()
        connection.close()

    if request.method == "POST":
        project_name = request.form.get("project_name", "").strip()
        website_url = request.form.get("website_url", "").strip()
        repository_url = request.form.get("repository_url", "").strip()
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        category = request.form.get("category", "General").strip() or "General"
        priority = request.form.get("priority", "").strip()
        raw_assigned_to = request.form.get("assigned_to", "").strip()
        attachment = request.files.get("attachment")

        form_data = {
            "project_name": project_name,
            "website_url": website_url,
            "repository_url": repository_url,
            "title": title,
            "description": description,
            "category": category,
            "priority": priority,
            "assigned_to": raw_assigned_to,
        }

        def render_report_form():
            return render_template(
                "report_bug.html",
                form_data=form_data,
                categories=ALLOWED_CATEGORIES,
                developers=developers,
            )

        if (
            not project_name
            or not website_url
            or not title
            or not description
            or not priority
        ):
            flash("Please fill in all required fields!", "error")
            return render_report_form()

        if len(project_name) > 150:
            flash("Project name cannot exceed 150 characters!", "error")
            return render_report_form()

        if len(title) > 200:
            flash("Bug title cannot exceed 200 characters!", "error")
            return render_report_form()

        if not is_valid_website_url(website_url) or len(website_url) > 255:
            flash(
                "Enter a valid website URL starting with http:// or https:// (max 255 characters).",
                "error",
            )
            return render_report_form()

        if repository_url and (
            not is_valid_website_url(repository_url) or len(repository_url) > 500
        ):
            flash(
                "Enter a valid repository URL starting with http:// or https:// (max 500 characters).",
                "error",
            )
            return render_report_form()

        if category not in ALLOWED_CATEGORIES:
            flash("Please select a valid category!", "error")
            return render_report_form()

        if priority not in ALLOWED_PRIORITIES:
            flash("Please select a valid priority!", "error")
            return render_report_form()

        assigned_to_id = None
        if raw_assigned_to:
            try:
                candidate_id = int(raw_assigned_to)
            except (ValueError, TypeError):
                flash("Invalid developer selected!", "error")
                return render_report_form()

            if candidate_id not in {dev["id"] for dev in developers}:
                flash("Selected account is not an available developer!", "error")
                return render_report_form()
            assigned_to_id = candidate_id

        try:
            saved_filename, attachment_path = prepare_attachment_save(attachment)
        except ValueError as exc:
            flash(str(exc), "error")
            return render_report_form()

        connection = get_db_connection()
        cursor = connection.cursor()

        try:
            cursor.execute(
                """
                INSERT INTO bugs (
                    project_name,
                    website_url,
                    repository_url,
                    title,
                    description,
                    category,
                    priority,
                    reported_by,
                    assigned_to
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    project_name,
                    website_url,
                    repository_url or None,
                    title,
                    description,
                    category,
                    priority,
                    session["user_id"],
                    assigned_to_id,
                ),
            )
            bug_id = cursor.lastrowid

            if saved_filename:
                attachment.save(attachment_path)
                cursor.execute(
                    "UPDATE bugs SET attachment = %s WHERE id = %s",
                    (saved_filename, bug_id),
                )

            connection.commit()

        except Exception:
            connection.rollback()
            if saved_filename:
                remove_attachment(saved_filename)
            app.logger.exception("Report Bug Error")
            flash("Unable to report bug. Please try again!", "error")
            return render_report_form()

        finally:
            cursor.close()
            connection.close()

        flash("Bug reported successfully!", "success")
        return redirect(url_for("bug_details", bug_id=bug_id))

    return render_template(
        "report_bug.html",
        form_data={},
        categories=ALLOWED_CATEGORIES,
        developers=developers,
    )


# ==============================
# ATTACHMENT DOWNLOAD & PREVIEW
# ==============================

def fetch_bug_attachment(bug_id):
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute("SELECT attachment FROM bugs WHERE id = %s", (bug_id,))
        bug = cursor.fetchone()
    finally:
        cursor.close()
        connection.close()
    return bug


@app.route("/download-attachment/<int:bug_id>")
@login_required
def download_attachment(bug_id):
    bug = fetch_bug_attachment(bug_id)
    if bug is None:
        return render_template(
            "error.html",
            code=404,
            title="Bug Not Found",
            message="Bug not found!",
        ), 404

    filename = bug.get("attachment")
    if not filename:
        return render_template(
            "error.html",
            code=404,
            title="No Attachment",
            message="No attachment available for this bug!",
        ), 404

    safe_name = os.path.basename(filename)
    file_path = os.path.join(app.config["UPLOAD_FOLDER"], safe_name)
    if not os.path.isfile(file_path):
        return render_template(
            "error.html",
            code=404,
            title="File Missing",
            message="Attachment file not found!",
        ), 404

    return send_from_directory(
        app.config["UPLOAD_FOLDER"],
        safe_name,
        as_attachment=True,
    )


@app.route("/preview-attachment/<int:bug_id>")
@login_required
def preview_attachment(bug_id):
    bug = fetch_bug_attachment(bug_id)
    if bug is None:
        return ("Bug not found!", 404)

    filename = bug.get("attachment")
    if not filename or not is_image_attachment(filename):
        return ("Image preview not available!", 404)

    safe_name = os.path.basename(filename)
    file_path = os.path.join(app.config["UPLOAD_FOLDER"], safe_name)
    if not os.path.isfile(file_path):
        return ("Attachment file not found!", 404)

    response = send_from_directory(
        app.config["UPLOAD_FOLDER"],
        safe_name,
        as_attachment=False,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


# ==============================
# DASHBOARD & CSV EXPORT
# ==============================

@app.route("/dashboard")
@login_required
def dashboard():
    search_query = request.args.get("q", "").strip()
    priority_filter = request.args.get("priority", "All").strip()
    status_filter = request.args.get("status", "All").strip()
    category_filter = request.args.get("category", "All").strip()
    sort_by = request.args.get("sort", "newest").strip()
    if sort_by not in ALLOWED_SORTS:
        sort_by = "newest"

    page = request.args.get("page", 1, type=int)
    if page is None or page < 1:
        page = 1

    per_page = 10

    search_where, search_params, filter_where, filter_params = build_bug_filters(
        search_query,
        priority_filter,
        status_filter,
        category_filter,
    )

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        # Summary card stats respect search query (so clicking status/priority cards keeps all card counts visible)
        cursor.execute(
            f"""
            SELECT
                COUNT(*) AS total_bugs,
                COUNT(CASE WHEN bugs.status = 'Open' THEN 1 END) AS open_bugs,
                COUNT(CASE WHEN bugs.status = 'In Progress' THEN 1 END) AS in_progress_bugs,
                COUNT(CASE WHEN bugs.status = 'Resolved' THEN 1 END) AS resolved_bugs,
                COUNT(CASE WHEN bugs.priority = 'Critical' THEN 1 END) AS critical_bugs,
                COUNT(CASE WHEN bugs.priority = 'High' THEN 1 END) AS high_bugs,
                COUNT(CASE WHEN bugs.priority = 'Medium' THEN 1 END) AS medium_bugs,
                COUNT(CASE WHEN bugs.priority = 'Low' THEN 1 END) AS low_bugs
            FROM bugs
            JOIN users AS reporter ON bugs.reported_by = reporter.id
            LEFT JOIN users AS assigned_user ON bugs.assigned_to = assigned_user.id
            {search_where}
            """,
            tuple(search_params),
        )
        stats = cursor.fetchone()

        # Filtered count for pagination
        cursor.execute(
            f"""
            SELECT COUNT(*) AS filtered_total
            FROM bugs
            JOIN users AS reporter ON bugs.reported_by = reporter.id
            LEFT JOIN users AS assigned_user ON bugs.assigned_to = assigned_user.id
            {filter_where}
            """,
            tuple(filter_params),
        )
        filtered_total = cursor.fetchone()["filtered_total"]

        total_pages = max(1, (filtered_total + per_page - 1) // per_page)
        if page > total_pages:
            page = total_pages
        offset = (page - 1) * per_page

        order_sql = ALLOWED_SORTS[sort_by]
        cursor.execute(
            f"""
            SELECT
                bugs.*,
                reporter.username AS reporter_username,
                reporter.username AS username,
                assigned_user.username AS assigned_username
            FROM bugs
            JOIN users AS reporter ON bugs.reported_by = reporter.id
            LEFT JOIN users AS assigned_user ON bugs.assigned_to = assigned_user.id
            {filter_where}
            ORDER BY {order_sql}
            LIMIT %s OFFSET %s
            """,
            tuple(filter_params + [per_page, offset]),
        )
        bugs = cursor.fetchall()
        developers = get_active_developers(cursor)

    finally:
        cursor.close()
        connection.close()

    total_bugs = stats["total_bugs"]
    resolved_bugs = stats["resolved_bugs"]
    resolution_rate = round((resolved_bugs / total_bugs) * 100) if total_bugs else 0

    return render_template(
        "dashboard.html",
        bugs=bugs,
        developers=developers,
        role=session.get("role"),
        search_query=search_query,
        priority_filter=priority_filter,
        status_filter=status_filter,
        category_filter=category_filter,
        sort_by=sort_by,
        categories=ALLOWED_CATEGORIES,
        page=page,
        total_pages=total_pages,
        filtered_total=filtered_total,
        total_bugs=total_bugs,
        open_bugs=stats["open_bugs"],
        in_progress_bugs=stats["in_progress_bugs"],
        resolved_bugs=resolved_bugs,
        critical_bugs=stats["critical_bugs"],
        high_bugs=stats["high_bugs"],
        medium_bugs=stats["medium_bugs"],
        low_bugs=stats["low_bugs"],
        resolution_rate=resolution_rate,
    )


@app.route("/export-bugs")
@login_required
def export_bugs():
    search_query = request.args.get("q", "").strip()
    priority_filter = request.args.get("priority", "All").strip()
    status_filter = request.args.get("status", "All").strip()
    category_filter = request.args.get("category", "All").strip()
    sort_by = request.args.get("sort", "newest").strip()
    if sort_by not in ALLOWED_SORTS:
        sort_by = "newest"

    _, _, filter_where, filter_params = build_bug_filters(
        search_query,
        priority_filter,
        status_filter,
        category_filter,
    )

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)
    try:
        order_sql = ALLOWED_SORTS[sort_by]
        cursor.execute(
            f"""
            SELECT
                bugs.id,
                bugs.project_name,
                bugs.category,
                bugs.title,
                bugs.description,
                bugs.priority,
                bugs.status,
                reporter.username AS reporter_username,
                assigned_user.username AS assigned_username,
                bugs.website_url,
                bugs.repository_url,
                bugs.resolution,
                bugs.created_at
            FROM bugs
            JOIN users AS reporter ON bugs.reported_by = reporter.id
            LEFT JOIN users AS assigned_user ON bugs.assigned_to = assigned_user.id
            {filter_where}
            ORDER BY {order_sql}
            """,
            tuple(filter_params),
        )
        bugs = cursor.fetchall()
    finally:
        cursor.close()
        connection.close()

    output = StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "ID",
        "Project",
        "Category",
        "Title",
        "Description",
        "Priority",
        "Status",
        "Reporter",
        "Assigned Developer",
        "Website URL",
        "Repository URL",
        "Resolution",
        "Created At",
    ])
    for bug in bugs:
        writer.writerow([
            bug["id"],
            csv_safe_cell(bug.get("project_name")),
            csv_safe_cell(bug.get("category")),
            csv_safe_cell(bug.get("title")),
            csv_safe_cell(bug.get("description")),
            csv_safe_cell(bug.get("priority")),
            csv_safe_cell(bug.get("status")),
            csv_safe_cell(bug.get("reporter_username")),
            csv_safe_cell(bug.get("assigned_username") or "Unassigned"),
            csv_safe_cell(bug.get("website_url")),
            csv_safe_cell(bug.get("repository_url")),
            csv_safe_cell(bug.get("resolution")),
            csv_safe_cell(bug.get("created_at")),
        ])

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=bugs_export.csv"},
    )


# ==============================
# MY BUGS
# ==============================

@app.route("/my-bugs")
@login_required
def my_bugs():
    status_filter = request.args.get("status", "All").strip()

    clauses = ["bugs.reported_by = %s"]
    params = [session["user_id"]]
    if status_filter in ALLOWED_STATUSES:
        clauses.append("bugs.status = %s")
        params.append(status_filter)

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            f"""
            SELECT
                bugs.*,
                assigned_user.username AS assigned_username
            FROM bugs
            LEFT JOIN users AS assigned_user ON bugs.assigned_to = assigned_user.id
            WHERE {' AND '.join(clauses)}
            ORDER BY bugs.created_at DESC, bugs.id DESC
            """,
            tuple(params),
        )
        bugs = cursor.fetchall()
    finally:
        cursor.close()
        connection.close()

    return render_template(
        "my_bugs.html",
        bugs=bugs,
        status_filter=status_filter,
    )


# ==============================
# MY ASSIGNED BUGS
# ==============================

@app.route("/my-assigned-bugs")
@developer_required
def my_assigned_bugs():
    status_filter = request.args.get("status", "All").strip()

    clauses = ["bugs.assigned_to = %s"]
    params = [session["user_id"]]
    if status_filter in ALLOWED_STATUSES:
        clauses.append("bugs.status = %s")
        params.append(status_filter)

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            f"""
            SELECT
                bugs.*,
                reporter.username AS reporter,
                reporter.username AS reporter_username
            FROM bugs
            JOIN users AS reporter ON bugs.reported_by = reporter.id
            WHERE {' AND '.join(clauses)}
            ORDER BY FIELD(bugs.priority, 'Critical', 'High', 'Medium', 'Low'),
                     bugs.created_at DESC
            """,
            tuple(params),
        )
        bugs = cursor.fetchall()
    finally:
        cursor.close()
        connection.close()

    return render_template(
        "my_assigned_bugs.html",
        bugs=bugs,
        status_filter=status_filter,
    )


# ==============================
# BUG DETAILS
# ==============================

@app.route("/bug-details/<int:bug_id>")
@login_required
def bug_details(bug_id):
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT
                bugs.*,
                reporter.username AS username,
                reporter.username AS reporter_username,
                assigned_user.username AS assigned_username
            FROM bugs
            JOIN users AS reporter ON bugs.reported_by = reporter.id
            LEFT JOIN users AS assigned_user ON bugs.assigned_to = assigned_user.id
            WHERE bugs.id = %s
            """,
            (bug_id,),
        )
        bug = cursor.fetchone()

        if bug is None:
            return render_template(
                "error.html",
                code=404,
                title="Bug Not Found",
                message="The requested bug does not exist.",
            ), 404

        if not can_view_bug(bug):
            flash("You are not allowed to view this bug!", "error")
            return redirect(url_for("dashboard"))

        cursor.execute(
            """
            SELECT bug_comments.*, users.username, users.role
            FROM bug_comments
            JOIN users ON bug_comments.user_id = users.id
            WHERE bug_comments.bug_id = %s
            ORDER BY bug_comments.created_at DESC, bug_comments.id DESC
            """,
            (bug_id,),
        )
        comments = cursor.fetchall()

        cursor.execute(
            """
            SELECT bug_status_history.*, users.username
            FROM bug_status_history
            JOIN users ON bug_status_history.changed_by = users.id
            WHERE bug_status_history.bug_id = %s
            ORDER BY bug_status_history.changed_at DESC, bug_status_history.id DESC
            """,
            (bug_id,),
        )
        history = cursor.fetchall()

        cursor.execute(
            """
            SELECT id, username
            FROM users
            WHERE role = 'developer'
              AND is_active = 1
              AND id != %s
            ORDER BY username
            """,
            (bug["reported_by"],),
        )
        users = cursor.fetchall()

    finally:
        cursor.close()
        connection.close()

    can_claim = (
        session.get("role") == "developer"
        and not bug.get("assigned_to")
        and bug["reported_by"] != session.get("user_id")
    )

    return render_template(
        "bug_details.html",
        bug=bug,
        comments=comments,
        history=history,
        users=users,
        role=session.get("role"),
        is_assigned_developer=assigned_developer_required(bug),
        can_manage=can_manage_bug(bug),
        can_update_status=can_update_bug_status(bug),
        can_comment=can_comment_on_bug(bug),
        can_claim=can_claim,
        is_image=is_image_attachment(bug.get("attachment")),
    )


# ==============================
# DOWNLOAD BUG REPORT AS PDF
# ==============================

@app.route("/download-bug-pdf/<int:bug_id>")
@login_required
def download_bug_pdf(bug_id):
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT
                bugs.*,
                reporter.username AS reporter_username,
                assigned_user.username AS assigned_username
            FROM bugs
            JOIN users AS reporter ON bugs.reported_by = reporter.id
            LEFT JOIN users AS assigned_user ON bugs.assigned_to = assigned_user.id
            WHERE bugs.id = %s
            """,
            (bug_id,),
        )
        bug = cursor.fetchone()

        if bug is None:
            return render_template(
                "error.html",
                code=404,
                title="Bug Not Found",
                message="Bug not found!",
            ), 404

        cursor.execute(
            """
            SELECT bug_comments.*, users.username
            FROM bug_comments
            JOIN users ON bug_comments.user_id = users.id
            WHERE bug_comments.bug_id = %s
            ORDER BY bug_comments.created_at ASC
            """,
            (bug_id,),
        )
        comments = cursor.fetchall()

        cursor.execute(
            """
            SELECT bug_status_history.*, users.username
            FROM bug_status_history
            JOIN users ON bug_status_history.changed_by = users.id
            WHERE bug_status_history.bug_id = %s
            ORDER BY bug_status_history.changed_at ASC
            """,
            (bug_id,),
        )
        history = cursor.fetchall()

    finally:
        cursor.close()
        connection.close()

    pdf_buffer = BytesIO()
    document = SimpleDocTemplate(
        pdf_buffer,
        pagesize=A4,
        rightMargin=40,
        leftMargin=40,
        topMargin=40,
        bottomMargin=40,
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "BugPDFTitle",
        parent=styles["Title"],
        alignment=TA_CENTER,
        fontSize=18,
        spaceAfter=15,
    )
    section_style = ParagraphStyle(
        "BugPDFSection",
        parent=styles["Heading2"],
        fontSize=13,
        spaceBefore=12,
        spaceAfter=8,
    )
    normal_style = styles["BodyText"]

    story = []

    def safe_text(value):
        if value is None or value == "":
            return "Not provided"
        return escape(str(value)).replace("\n", "<br/>")

    def add_field(label, value):
        story.append(
            Paragraph(
                f"<b>{escape(label)}:</b> {safe_text(value)}",
                normal_style,
            )
        )
        story.append(Spacer(1, 6))

    story.append(Paragraph("Bug Tracking and Reporting System", title_style))
    story.append(Paragraph(f"Bug Report - ID {bug['id']}", section_style))

    add_field("Project", bug.get("project_name"))
    add_field("Category", bug.get("category"))
    add_field("Bug Title", bug.get("title"))
    add_field("Description", bug.get("description"))
    add_field("Website URL", bug.get("website_url"))
    add_field("Repository URL", bug.get("repository_url"))
    add_field("Priority", bug.get("priority"))
    add_field("Status", bug.get("status"))
    add_field("Reported By", bug.get("reporter_username"))
    add_field("Assigned Developer", bug.get("assigned_username"))
    add_field("Resolution Notes", bug.get("resolution"))
    add_field("Created At", bug.get("created_at"))

    story.append(Paragraph("Comments", section_style))
    if comments:
        for comment in comments:
            story.append(
                Paragraph(
                    f"<b>{safe_text(comment.get('username'))}</b> "
                    f"({safe_text(comment.get('created_at'))})",
                    normal_style,
                )
            )
            story.append(Paragraph(safe_text(comment.get("comment")), normal_style))
            story.append(Spacer(1, 8))
    else:
        story.append(Paragraph("No comments available.", normal_style))

    story.append(Paragraph("Status History", section_style))
    if history:
        history_data = [
            [
                Paragraph("<b>Old Status</b>", normal_style),
                Paragraph("<b>New Status</b>", normal_style),
                Paragraph("<b>Changed By</b>", normal_style),
                Paragraph("<b>Date</b>", normal_style),
            ]
        ]
        for item in history:
            history_data.append([
                Paragraph(safe_text(item.get("old_status")), normal_style),
                Paragraph(safe_text(item.get("new_status")), normal_style),
                Paragraph(safe_text(item.get("username")), normal_style),
                Paragraph(safe_text(item.get("changed_at")), normal_style),
            ])

        history_table = Table(
            history_data,
            colWidths=[90, 90, 100, 150],
            repeatRows=1,
        )
        history_table.setStyle(
            TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ])
        )
        story.append(history_table)
    else:
        story.append(Paragraph("No status history available.", normal_style))

    document.build(story)
    pdf_buffer.seek(0)

    return send_file(
        pdf_buffer,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"bug_report_{bug_id}.pdf",
    )


# ==============================
# ASSIGN & CLAIM BUG
# ==============================

@app.route("/assign-bug/<int:bug_id>", methods=["POST"])
@login_required
def assign_bug(bug_id):
    raw_assigned = request.form.get("assigned_to", "").strip()
    next_url = request.form.get("next", "").strip()
    redirect_target = (
        next_url
        if is_safe_redirect(next_url)
        else url_for("bug_details", bug_id=bug_id)
    )

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            "SELECT reported_by FROM bugs WHERE id = %s",
            (bug_id,),
        )
        bug = cursor.fetchone()

        if bug is None:
            flash("Bug not found!", "error")
            return redirect(url_for("dashboard"))

        if not can_manage_bug(bug):
            flash("Only the bug reporter or an admin can assign this bug!", "error")
            return redirect(redirect_target)

        if raw_assigned in ("", "0", "unassign"):
            cursor.execute(
                "UPDATE bugs SET assigned_to = NULL WHERE id = %s",
                (bug_id,),
            )
            connection.commit()
            flash("Bug unassigned.", "success")
            return redirect(redirect_target)

        try:
            assigned_to = int(raw_assigned)
        except (ValueError, TypeError):
            flash("Invalid developer selected!", "error")
            return redirect(redirect_target)

        if assigned_to == bug["reported_by"]:
            flash("The bug reporter cannot be assigned as the developer!", "error")
            return redirect(redirect_target)

        cursor.execute(
            "SELECT id FROM users WHERE id = %s AND role = 'developer' AND is_active = 1",
            (assigned_to,),
        )
        developer = cursor.fetchone()

        if developer is None:
            flash("Selected account is not an active developer!", "error")
            return redirect(redirect_target)

        cursor.execute(
            "UPDATE bugs SET assigned_to = %s WHERE id = %s",
            (assigned_to, bug_id),
        )
        connection.commit()
        flash("Bug assigned successfully!", "success")

    except Exception:
        connection.rollback()
        app.logger.exception("Assign Bug Error")
        flash("Unable to assign bug. Please try again!", "error")

    finally:
        cursor.close()
        connection.close()

    return redirect(redirect_target)


@app.route("/claim-bug/<int:bug_id>", methods=["POST"])
@developer_required
def claim_bug(bug_id):
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            "SELECT reported_by, assigned_to FROM bugs WHERE id = %s",
            (bug_id,),
        )
        bug = cursor.fetchone()

        if bug is None:
            flash("Bug not found!", "error")
            return redirect(url_for("dashboard"))

        if bug["reported_by"] == session["user_id"]:
            flash("You cannot claim a bug you reported yourself!", "error")
            return redirect(url_for("bug_details", bug_id=bug_id))

        if bug["assigned_to"]:
            flash("This bug is already assigned to a developer!", "error")
            return redirect(url_for("bug_details", bug_id=bug_id))

        cursor.execute(
            "UPDATE bugs SET assigned_to = %s WHERE id = %s AND assigned_to IS NULL",
            (session["user_id"], bug_id),
        )
        connection.commit()
        flash("You have claimed this bug!", "success")

    except Exception:
        connection.rollback()
        app.logger.exception("Claim Bug Error")
        flash("Unable to claim bug. Please try again!", "error")

    finally:
        cursor.close()
        connection.close()

    return redirect(url_for("bug_details", bug_id=bug_id))


# ==============================
# EDIT BUG
# ==============================

@app.route("/edit-bug/<int:bug_id>", methods=["GET", "POST"])
@login_required
def edit_bug(bug_id):
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        bug = get_bug_by_id(cursor, bug_id)

        if bug is None:
            return render_template(
                "error.html",
                code=404,
                title="Bug Not Found",
                message="Bug not found!",
            ), 404

        if not can_manage_bug(bug):
            flash("You can edit only your own bugs!", "error")
            return redirect(url_for("bug_details", bug_id=bug_id))

        if request.method == "POST":
            project_name = request.form.get("project_name", "").strip()
            website_url = request.form.get("website_url", "").strip()
            repository_url = request.form.get("repository_url", "").strip()
            title = request.form.get("title", "").strip()
            description = request.form.get("description", "").strip()
            category = request.form.get("category", "General").strip() or "General"
            priority = request.form.get("priority", "").strip()
            remove_existing = request.form.get("remove_attachment") == "1"
            new_attachment = request.files.get("attachment")

            form_bug = dict(bug)
            form_bug.update({
                "project_name": project_name,
                "website_url": website_url,
                "repository_url": repository_url,
                "title": title,
                "description": description,
                "category": category,
                "priority": priority,
            })

            if (
                not project_name
                or not website_url
                or not title
                or not description
                or priority not in ALLOWED_PRIORITIES
                or category not in ALLOWED_CATEGORIES
            ):
                flash("Please enter valid bug details!", "error")
                return render_template(
                    "edit_bug.html",
                    bug=form_bug,
                    categories=ALLOWED_CATEGORIES,
                )

            if len(project_name) > 150 or len(title) > 200:
                flash("Project name or title exceeds maximum allowed length!", "error")
                return render_template(
                    "edit_bug.html",
                    bug=form_bug,
                    categories=ALLOWED_CATEGORIES,
                )

            if not is_valid_website_url(website_url) or len(website_url) > 255:
                flash("Enter a valid website URL!", "error")
                return render_template(
                    "edit_bug.html",
                    bug=form_bug,
                    categories=ALLOWED_CATEGORIES,
                )

            if repository_url and (
                not is_valid_website_url(repository_url) or len(repository_url) > 500
            ):
                flash("Enter a valid repository URL!", "error")
                return render_template(
                    "edit_bug.html",
                    bug=form_bug,
                    categories=ALLOWED_CATEGORIES,
                )

            old_attachment = bug.get("attachment")
            try:
                new_filename, new_path = prepare_attachment_save(new_attachment)
            except ValueError as exc:
                flash(str(exc), "error")
                return render_template(
                    "edit_bug.html",
                    bug=form_bug,
                    categories=ALLOWED_CATEGORIES,
                )

            if new_filename:
                final_attachment = new_filename
            elif remove_existing:
                final_attachment = None
            else:
                final_attachment = old_attachment

            if new_filename:
                new_attachment.save(new_path)

            try:
                cursor.execute(
                    """
                    UPDATE bugs
                    SET project_name = %s,
                        website_url = %s,
                        repository_url = %s,
                        title = %s,
                        description = %s,
                        category = %s,
                        priority = %s,
                        attachment = %s
                    WHERE id = %s
                    """,
                    (
                        project_name,
                        website_url,
                        repository_url or None,
                        title,
                        description,
                        category,
                        priority,
                        final_attachment,
                        bug_id,
                    ),
                )
                connection.commit()
            except Exception:
                if new_filename:
                    remove_attachment(new_filename)
                raise

            if old_attachment and (new_filename or remove_existing):
                remove_attachment(old_attachment)

            flash("Bug updated successfully!", "success")
            return redirect(url_for("bug_details", bug_id=bug_id))

    except Exception:
        connection.rollback()
        app.logger.exception("Edit Bug Error")
        flash("Unable to update bug. Please try again!", "error")
        return redirect(url_for("bug_details", bug_id=bug_id))

    finally:
        cursor.close()
        connection.close()

    return render_template(
        "edit_bug.html",
        bug=bug,
        categories=ALLOWED_CATEGORIES,
    )


# ==============================
# COMMENTS
# ==============================

@app.route("/add-comment/<int:bug_id>", methods=["POST"])
@login_required
def add_comment(bug_id):
    comment = request.form.get("comment", "").strip()

    if not comment:
        flash("Comment cannot be empty!", "error")
        return redirect(url_for("bug_details", bug_id=bug_id))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        bug = get_bug_by_id(cursor, bug_id)

        if bug is None:
            return render_template(
                "error.html",
                code=404,
                title="Bug Not Found",
                message="Bug not found!",
            ), 404

        if not can_comment_on_bug(bug):
            flash(
                "Only the bug reporter, assigned developer, or an admin can add comments!",
                "error",
            )
            return redirect(url_for("bug_details", bug_id=bug_id))

        cursor.execute(
            """
            INSERT INTO bug_comments (bug_id, user_id, comment)
            VALUES (%s, %s, %s)
            """,
            (bug_id, session["user_id"], comment),
        )
        connection.commit()

    except Exception:
        connection.rollback()
        app.logger.exception("Add Comment Error")
        flash("Unable to add comment. Please try again!", "error")
        return redirect(url_for("bug_details", bug_id=bug_id))

    finally:
        cursor.close()
        connection.close()

    flash("Comment added successfully!", "success")
    return redirect(url_for("bug_details", bug_id=bug_id))


@app.route("/delete-comment/<int:comment_id>", methods=["POST"])
@login_required
def delete_comment(comment_id):
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            "SELECT * FROM bug_comments WHERE id = %s",
            (comment_id,),
        )
        comment = cursor.fetchone()

        if comment is None:
            flash("Comment not found!", "error")
            return redirect(url_for("dashboard"))

        if (
            comment["user_id"] != session["user_id"]
            and session.get("role") != "admin"
        ):
            flash("You can delete only your own comments!", "error")
            return redirect(url_for("bug_details", bug_id=comment["bug_id"]))

        bug_id = comment["bug_id"]
        cursor.execute("DELETE FROM bug_comments WHERE id = %s", (comment_id,))
        connection.commit()

    except Exception:
        connection.rollback()
        app.logger.exception("Delete Comment Error")
        flash("Unable to delete comment. Please try again!", "error")
        return redirect(url_for("dashboard"))

    finally:
        cursor.close()
        connection.close()

    flash("Comment deleted successfully!", "success")
    return redirect(url_for("bug_details", bug_id=bug_id))


@app.route("/edit-comment/<int:comment_id>", methods=["GET", "POST"])
@login_required
def edit_comment(comment_id):
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            "SELECT * FROM bug_comments WHERE id = %s",
            (comment_id,),
        )
        comment = cursor.fetchone()

        if comment is None:
            flash("Comment not found!", "error")
            return redirect(url_for("dashboard"))

        if (
            comment["user_id"] != session["user_id"]
            and session.get("role") != "admin"
        ):
            flash("You can edit only your own comments!", "error")
            return redirect(url_for("bug_details", bug_id=comment["bug_id"]))

        if request.method == "POST":
            updated_comment = request.form.get("comment", "").strip()
            if not updated_comment:
                flash("Comment cannot be empty!", "error")
                return render_template("edit_comment.html", comment=comment)

            cursor.execute(
                "UPDATE bug_comments SET comment = %s WHERE id = %s",
                (updated_comment, comment_id),
            )
            connection.commit()

            flash("Comment updated successfully!", "success")
            return redirect(url_for("bug_details", bug_id=comment["bug_id"]))

    except Exception:
        connection.rollback()
        app.logger.exception("Edit Comment Error")
        flash("Unable to update comment. Please try again!", "error")
        return redirect(url_for("dashboard"))

    finally:
        cursor.close()
        connection.close()

    return render_template("edit_comment.html", comment=comment)


# ==============================
# UPDATE BUG STATUS
# ==============================

@app.route("/update-status/<int:bug_id>", methods=["POST"])
@login_required
def update_status(bug_id):
    status = request.form.get("status", "").strip()
    resolution = request.form.get("resolution", "").strip()
    next_url = request.form.get("next", "").strip()
    redirect_target = (
        next_url
        if is_safe_redirect(next_url)
        else url_for("bug_details", bug_id=bug_id)
    )

    if status not in ALLOWED_STATUSES:
        flash("Invalid bug status!", "error")
        return redirect(redirect_target)

    if status == "Resolved" and not resolution:
        flash("Please enter resolution notes before resolving the bug!", "error")
        return redirect(redirect_target)

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT reported_by, assigned_to, status, resolution
            FROM bugs
            WHERE id = %s
            """,
            (bug_id,),
        )
        bug = cursor.fetchone()

        if bug is None:
            flash("Bug not found!", "error")
            return redirect(url_for("dashboard"))

        if not can_update_bug_status(bug):
            flash("Only the assigned developer or an admin can update status!", "error")
            return redirect(redirect_target)

        old_status = bug["status"]

        if old_status == status:
            if status == "Resolved":
                cursor.execute(
                    "UPDATE bugs SET resolution = %s WHERE id = %s",
                    (resolution, bug_id),
                )
                connection.commit()
                flash("Resolution notes updated!", "success")
            else:
                flash("The bug already has this status!", "error")
            return redirect(redirect_target)

        if status == "Resolved":
            cursor.execute(
                "UPDATE bugs SET status = %s, resolution = %s WHERE id = %s",
                (status, resolution, bug_id),
            )
        else:
            cursor.execute(
                "UPDATE bugs SET status = %s WHERE id = %s",
                (status, bug_id),
            )

        cursor.execute(
            """
            INSERT INTO bug_status_history (bug_id, changed_by, old_status, new_status)
            VALUES (%s, %s, %s, %s)
            """,
            (bug_id, session["user_id"], old_status, status),
        )
        connection.commit()
        flash("Bug status updated successfully!", "success")

    except Exception:
        connection.rollback()
        app.logger.exception("Update Status Error")
        flash("Could not update bug status. Please try again!", "error")

    finally:
        cursor.close()
        connection.close()

    return redirect(redirect_target)


# ==============================
# DELETE BUG
# ==============================

@app.route("/delete-bug/<int:bug_id>", methods=["POST"])
@login_required
def delete_bug(bug_id):
    attachment_filename = None

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            "SELECT reported_by, attachment FROM bugs WHERE id = %s",
            (bug_id,),
        )
        bug = cursor.fetchone()

        if bug is None:
            flash("Bug not found!", "error")
            return redirect(url_for("dashboard"))

        if not can_manage_bug(bug):
            flash("You can delete only your own bugs!", "error")
            return redirect(url_for("bug_details", bug_id=bug_id))

        attachment_filename = bug.get("attachment")

        cursor.execute("DELETE FROM bug_comments WHERE bug_id = %s", (bug_id,))
        cursor.execute("DELETE FROM bug_status_history WHERE bug_id = %s", (bug_id,))
        cursor.execute("DELETE FROM bugs WHERE id = %s", (bug_id,))
        connection.commit()

        remove_attachment(attachment_filename)
        flash("Bug deleted successfully!", "success")

    except Exception:
        connection.rollback()
        app.logger.exception("Delete Bug Error")
        flash("Could not delete bug. Please try again!", "error")

    finally:
        cursor.close()
        connection.close()

    return redirect(url_for("dashboard"))


# ==============================
# ADMIN: USER MANAGEMENT
# ==============================

@app.route("/admin/users", methods=["GET", "POST"])
@login_required
@admin_required
def admin_users():
    if request.method == "POST":
        action = request.form.get("action", "change_role").strip()
        target_user_id = request.form.get("user_id", type=int)

        if not target_user_id:
            flash("Invalid user selected!", "error")
            return redirect(url_for("admin_users"))

        if target_user_id == session.get("user_id"):
            flash("You cannot modify your own account from here!", "error")
            return redirect(url_for("admin_users"))

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        try:
            cursor.execute(
                "SELECT id, role, is_active FROM users WHERE id = %s",
                (target_user_id,),
            )
            target_user = cursor.fetchone()

            if target_user is None:
                flash("User not found!", "error")
            elif target_user["role"] == "admin":
                flash("Admin accounts cannot be changed from this page.", "error")
            elif action == "toggle_active":
                new_status = 0 if target_user["is_active"] else 1
                cursor.execute(
                    "UPDATE users SET is_active = %s WHERE id = %s",
                    (new_status, target_user_id),
                )
                connection.commit()
                label = "reactivated" if new_status else "deactivated"
                flash(f"User account {label} successfully.", "success")
            else:
                new_role = request.form.get("role", "").strip().lower()
                if new_role not in ("user", "developer"):
                    flash("Invalid role selected!", "error")
                else:
                    cursor.execute(
                        "UPDATE users SET role = %s WHERE id = %s",
                        (new_role, target_user_id),
                    )
                    connection.commit()
                    flash("User role updated successfully.", "success")

        except Exception:
            connection.rollback()
            app.logger.exception("Admin user update failed")
            flash("Unable to update user. Please try again!", "error")

        finally:
            cursor.close()
            connection.close()

        return redirect(url_for("admin_users"))

    search_query = request.args.get("q", "").strip()
    role_filter = request.args.get("role", "all").strip().lower()

    clauses = []
    params = []
    if search_query:
        pattern = f"%{search_query}%"
        clauses.append("(u.username LIKE %s OR u.email LIKE %s)")
        params.extend([pattern, pattern])
    if role_filter in ("user", "developer", "admin"):
        clauses.append("u.role = %s")
        params.append(role_filter)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            f"""
            SELECT
                u.id,
                u.username,
                u.email,
                u.role,
                u.is_active,
                u.created_at,
                (SELECT COUNT(*) FROM bugs WHERE reported_by = u.id) AS reported_count,
                (SELECT COUNT(*) FROM bugs WHERE assigned_to = u.id) AS assigned_count
            FROM users u
            {where_sql}
            ORDER BY u.id ASC
            """,
            tuple(params),
        )
        users = cursor.fetchall()

        cursor.execute(
            """
            SELECT
                COUNT(*) AS total_users,
                SUM(role = 'admin') AS admin_count,
                SUM(role = 'developer') AS developer_count,
                SUM(role = 'user') AS reporter_count
            FROM users
            """
        )
        user_stats = cursor.fetchone()
    finally:
        cursor.close()
        connection.close()

    for key in user_stats:
        user_stats[key] = user_stats[key] or 0

    return render_template(
        "admin_users.html",
        users=users,
        user_stats=user_stats,
        search_query=search_query,
        role_filter=role_filter,
    )


# ==============================
# PROFILE & PASSWORD
# ==============================

@app.route("/profile")
@login_required
def profile():
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            """
            SELECT id, username, email, role, created_at
            FROM users
            WHERE id = %s
            """,
            (session["user_id"],),
        )
        user = cursor.fetchone()

        if user is None:
            session.clear()
            return redirect(url_for("login"))

        cursor.execute(
            """
            SELECT
                COUNT(*) AS total_bugs,
                SUM(status = 'Open') AS open_bugs,
                SUM(status = 'In Progress') AS in_progress_bugs,
                SUM(status = 'Resolved') AS resolved_bugs
            FROM bugs
            WHERE reported_by = %s
            """,
            (session["user_id"],),
        )
        stats = cursor.fetchone()

        assigned_stats = None
        if user["role"] == "developer":
            cursor.execute(
                """
                SELECT
                    COUNT(*) AS total_bugs,
                    SUM(status = 'Open') AS open_bugs,
                    SUM(status = 'In Progress') AS in_progress_bugs,
                    SUM(status = 'Resolved') AS resolved_bugs
                FROM bugs
                WHERE assigned_to = %s
                """,
                (session["user_id"],),
            )
            assigned_stats = cursor.fetchone()

    finally:
        cursor.close()
        connection.close()

    if stats:
        for key in stats:
            stats[key] = stats[key] or 0
    if assigned_stats:
        for key in assigned_stats:
            assigned_stats[key] = assigned_stats[key] or 0

    return render_template(
        "profile.html",
        user=user,
        stats=stats,
        assigned_stats=assigned_stats,
    )


@app.route("/edit-profile", methods=["GET", "POST"])
@login_required
def edit_profile():
    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    try:
        cursor.execute(
            "SELECT id, username, email FROM users WHERE id = %s",
            (session["user_id"],),
        )
        user = cursor.fetchone()

        if user is None:
            session.clear()
            return redirect(url_for("login"))

        if request.method == "POST":
            username = request.form.get("username", "").strip()
            email = request.form.get("email", "").strip().lower()

            form_user = {"id": user["id"], "username": username, "email": email}

            if not username or not email:
                flash("Username and email are required!", "error")
                return render_template("edit_profile.html", user=form_user)

            if len(username) > 100 or not is_valid_email(email):
                flash("Please provide a valid username and email address!", "error")
                return render_template("edit_profile.html", user=form_user)

            cursor.execute(
                "SELECT id FROM users WHERE email = %s AND id != %s",
                (email, session["user_id"]),
            )
            if cursor.fetchone():
                flash("That email address is already in use!", "error")
                return render_template("edit_profile.html", user=form_user)

            cursor.execute(
                "UPDATE users SET username = %s, email = %s WHERE id = %s",
                (username, email, session["user_id"]),
            )
            connection.commit()

            session["username"] = username
            flash("Profile updated successfully!", "success")
            return redirect(url_for("profile"))

    except Exception:
        connection.rollback()
        app.logger.exception("Edit Profile Error")
        flash("Unable to update profile. Please try again!", "error")
        return redirect(url_for("profile"))

    finally:
        cursor.close()
        connection.close()

    return render_template("edit_profile.html", user=user)


@app.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not current_password or not new_password or not confirm_password:
            flash("Please fill in all fields!", "error")
            return render_template("change_password.html")

        if len(new_password) < 8:
            flash("New password must be at least 8 characters!", "error")
            return render_template("change_password.html")

        if new_password != confirm_password:
            flash("New passwords do not match!", "error")
            return render_template("change_password.html")

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        try:
            cursor.execute(
                "SELECT password FROM users WHERE id = %s",
                (session["user_id"],),
            )
            user = cursor.fetchone()

            if user is None:
                session.clear()
                return redirect(url_for("login"))

            if not check_password_hash(user["password"], current_password):
                flash("Current password is incorrect!", "error")
                return render_template("change_password.html")

            hashed_password = generate_password_hash(new_password)
            cursor.execute(
                "UPDATE users SET password = %s WHERE id = %s",
                (hashed_password, session["user_id"]),
            )
            connection.commit()

            session.clear()
            flash("Password changed successfully. Please log in again.", "success")
            return redirect(url_for("login"))

        except Exception:
            connection.rollback()
            app.logger.exception("Change Password Error")
            flash("Unable to change password. Please try again!", "error")

        finally:
            cursor.close()
            connection.close()

    return render_template("change_password.html")


# ==============================
# HEALTH, TEST DB & LOGOUT
# ==============================

@app.route("/health")
def health():
    return {"status": "ok"}, 200


@app.route("/test-db")
@login_required
def test_db():
    connection = None
    cursor = None
    try:
        connection = get_db_connection()
        cursor = connection.cursor()
        cursor.execute("SELECT 1")
        cursor.fetchone()
        return "MySQL Connected Successfully!"
    except Exception:
        app.logger.exception("Database connection test failed")
        return "Database connection failed.", 500
    finally:
        if cursor is not None:
            cursor.close()
        if connection is not None:
            connection.close()


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


# ==============================
# RUN APPLICATION
# ==============================

if __name__ == "__main__":
    debug_mode = os.getenv("FLASK_DEBUG", "false").lower() == "true"
    port = int(os.getenv("PORT", "5000"))
    app.run(debug=debug_mode, port=port)
