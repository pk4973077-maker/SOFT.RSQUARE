import os
import json
import logging
import secrets

from datetime import date
import psycopg2

from psycopg2.extras import RealDictCursor

from dotenv import load_dotenv

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, abort
)

from werkzeug.security import (
    check_password_hash,
    generate_password_hash
)


load_dotenv()

app = Flask(__name__)

@app.after_request
def prevent_client_page_cache(response):

    if request.path.startswith("/client-") or request.path.startswith("/owner/") or request.path == "/owner-dashboard":

        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"

    return response

app.secret_key = os.getenv("SECRET_KEY")

if not app.secret_key:
    raise RuntimeError("SECRET_KEY is not configured in .env")

logging.basicConfig(level=logging.INFO)


# =====================================================
# DATABASE CONNECTION
# =====================================================

def get_db_connection():

    database_url = os.getenv("DATABASE_URL")

    if not database_url:
        raise RuntimeError("DATABASE_URL is not configured.")

    return psycopg2.connect(
        database_url,
        sslmode="require",
        cursor_factory=RealDictCursor
    )


# =====================================================
# DATE FUNCTIONS
# =====================================================

def month_start(value=None):

    value = value or date.today()

    return value.replace(day=1)


def add_months(value, months):

    month_index = value.month - 1 + months

    year = value.year + month_index // 12

    month = month_index % 12 + 1

    return date(year, month, 1)


# =====================================================
# DATABASE TABLES
# =====================================================

def ensure_schema():

    connection = get_db_connection()

    try:

        with connection.cursor() as cursor:

            # CLIENT PROJECT REQUESTS

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS client_requests (
                    id SERIAL PRIMARY KEY,
                    client_name VARCHAR(150) NOT NULL,
                    email VARCHAR(255) NOT NULL,
                    phone VARCHAR(30) NOT NULL,
                    client_type VARCHAR(100) NOT NULL,
                    organization VARCHAR(200),
                    city VARCHAR(150) NOT NULL,
                    services TEXT NOT NULL,
                    project_name VARCHAR(200),
                    requirements TEXT,
                    budget VARCHAR(100),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            cursor.execute("""
                ALTER TABLE client_requests
                ADD COLUMN IF NOT EXISTS approval_status
                VARCHAR(20) NOT NULL DEFAULT 'pending'
            """)

            cursor.execute("""
                ALTER TABLE client_requests
                ADD COLUMN IF NOT EXISTS approved_at TIMESTAMP
            """)

            # MONTHLY PAYMENTS

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS client_payments (
                    id SERIAL PRIMARY KEY,
                    client_id INTEGER NOT NULL
                    REFERENCES client_requests(id)
                    ON DELETE CASCADE,
                    payment_month DATE NOT NULL,
                    paid_at TIMESTAMP,
                    UNIQUE(client_id, payment_month)
                )
            """)

            # CLIENT ACCOUNTS

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS client_accounts (
                    id SERIAL PRIMARY KEY,
                    username VARCHAR(100) NOT NULL,
                    email VARCHAR(255) NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            cursor.execute("""
                ALTER TABLE client_accounts
                ADD COLUMN IF NOT EXISTS client_code VARCHAR(30)
            """)

            cursor.execute("""
                ALTER TABLE client_accounts
                ADD COLUMN IF NOT EXISTS password_changed_at TIMESTAMP
            """)

            cursor.execute("""
                ALTER TABLE client_accounts
                ADD COLUMN IF NOT EXISTS temporary_password_created_at TIMESTAMP
            """)

            cursor.execute("""
                UPDATE client_accounts
                SET client_code = 'SOFT-CL-' || LPAD(id::TEXT, 4, '0')
                WHERE client_code IS NULL OR client_code = ''
            """)

            cursor.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS
                client_accounts_client_code_unique
                ON client_accounts (LOWER(client_code))
            """)

            cursor.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS
                client_accounts_username_unique
                ON client_accounts (LOWER(username))
            """)

            cursor.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS
                client_accounts_email_unique
                ON client_accounts (LOWER(email))
            """)

            # OWNER ACCOUNTS

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS owner_accounts (
                    id SERIAL PRIMARY KEY,
                    username VARCHAR(100) NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            cursor.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS
                owner_accounts_username_unique
                ON owner_accounts (LOWER(username))
            """)

        connection.commit()

    finally:

        connection.close()


# =====================================================
# ADMIN LOGIN CHECK
# =====================================================

def login_required():

    if not session.get("owner_logged_in"):
        return redirect(url_for("owner_login"))

    return None


# =====================================================
# CLIENT LOGIN CHECK
# =====================================================

def client_login_required():

    if not session.get("client_account_id"):
        session.pop("client_account_id", None)
        session.pop("client_username", None)

        return redirect(url_for("client_login"))

    return None



# =====================================================
# PAYMENT MONTH GENERATION
# =====================================================

def ensure_month_rows(cursor, client_id, approved_at):

    if not approved_at:
        return

    start = date(
        approved_at.year,
        approved_at.month,
        1
    )

    current = month_start()

    while start <= current:

        cursor.execute("""
            INSERT INTO client_payments (
                client_id,
                payment_month
            )
            VALUES (%s, %s)
            ON CONFLICT (client_id, payment_month)
            DO NOTHING
        """, (client_id, start))

        start = add_months(start, 1)


# =====================================================
# SERVICES PARSER
# =====================================================

def parse_services(value):

    try:

        parsed = json.loads(value or "[]")

        return parsed if isinstance(parsed, list) else [str(parsed)]

    except (TypeError, ValueError):

        return [str(value)] if value else []


# =====================================================
# HOME PAGE
# =====================================================

@app.route("/")
def home():

    return render_template("index.html")


# =====================================================
# START PROJECT
# =====================================================

@app.route("/start-project", methods=["GET", "POST"])
def start_project():

    if request.method == "POST":

        client_name = request.form.get(
            "client_name", ""
        ).strip()

        email = request.form.get(
            "email", ""
        ).strip().lower()

        phone = request.form.get(
            "phone", ""
        ).strip()

        client_type = request.form.get(
            "client_type", ""
        ).strip()

        organization = request.form.get(
            "organization", ""
        ).strip()

        city = request.form.get(
            "city", ""
        ).strip()

        services = request.form.getlist("services")

        project_name = request.form.get(
            "project_name", ""
        ).strip()

        requirements = request.form.get(
            "requirements", ""
        ).strip()

        budget = request.form.get(
            "budget", ""
        ).strip()

        if not all([
            client_name,
            email,
            phone,
            client_type,
            city
        ]):

            return render_template(
                "start_project.html",
                error="Please fill all required fields."
            )

        if not services:

            return render_template(
                "start_project.html",
                error="Please select at least one service."
            )

        connection = None

        try:

            ensure_schema()

            connection = get_db_connection()

            with connection.cursor() as cursor:

                cursor.execute("""
                    INSERT INTO client_requests (
                        client_name, email, phone, client_type,
                        organization, city, services, project_name,
                        requirements, budget
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                """, (
                    client_name, email, phone, client_type,
                    organization, city, json.dumps(services),
                    project_name, requirements, budget
                ))

                request_row = cursor.fetchone()

                cursor.execute("""
                    SELECT id, client_code
                    FROM client_accounts
                    WHERE LOWER(email) = LOWER(%s)
                    LIMIT 1
                """, (email,))

                account = cursor.fetchone()

                temporary_password = None

                account_already_exists = bool(account)

                if account:

                    client_id = account["client_code"]

                else:

                    temporary_password = secrets.token_urlsafe(9)

                    cursor.execute("""
                        INSERT INTO client_accounts (
                            username, email, password_hash,
                            temporary_password_created_at
                        )
                        VALUES (%s, %s, %s, CURRENT_TIMESTAMP)
                        RETURNING id
                    """, (
                        "client" + str(request_row["id"]),
                        email,
                        generate_password_hash(temporary_password)
                    ))

                    new_account = cursor.fetchone()

                    client_id = (
                        "SOFT-CL-" +
                        str(new_account["id"]).zfill(4)
                    )

                    cursor.execute("""
                        UPDATE client_accounts
                        SET client_code = %s
                        WHERE id = %s
                    """, (client_id, new_account["id"]))

            connection.commit()

            return render_template(
                "start_project.html",
                success=True,
                client_name=client_name,
                client_id=client_id,
                temporary_password=temporary_password,
                account_already_exists=account_already_exists
            )

        except Exception:

            if connection:
                connection.rollback()

            app.logger.exception(
                "Client request could not be saved."
            )

            return render_template(
                "start_project.html",
                error="Something went wrong. Please try again later."
            )

        finally:

            if connection:
                connection.close()

    return render_template("start_project.html")


# =====================================================
# CLIENT REGISTRATION
# =====================================================

@app.route("/client-register", methods=["GET", "POST"])
def client_register():

    return redirect(url_for("start_project"))


# =====================================================
# CLIENT LOGIN
# =====================================================

@app.route("/client-login", methods=["GET", "POST"])
def client_login():

    session.pop("client_account_id", None)
    session.pop("client_username", None)

    error = None

    if request.method == "POST":

        client_code = request.form.get(
            "client_id", request.form.get("username", "")
        ).strip()

        password = request.form.get("password", "")

        connection = None

        try:

            ensure_schema()

            connection = get_db_connection()

            with connection.cursor() as cursor:

                cursor.execute("""
                    SELECT *
                    FROM client_accounts
                    WHERE LOWER(client_code) = LOWER(%s)
                """, (client_code,))

                account = cursor.fetchone()

            if account and check_password_hash(
                account["password_hash"],
                password
            ):

                session.clear()

                session["client_account_id"] = account["id"]

                session["client_username"] = account["username"]

                return redirect(url_for("client_dashboard"))

            error = "Invalid Client ID or password."

        except Exception:

            app.logger.exception("Client login failed.")

            error = "Unable to login. Please try again."

        finally:

            if connection:
                connection.close()

    return render_template(
        "client_login.html",
        error=error
    )


# =====================================================
# CLIENT DASHBOARD
# =====================================================

@app.route("/client-dashboard")
def client_dashboard():

    redirect_response = client_login_required()

    if redirect_response:
        return redirect_response

    ensure_schema()

    account_id = session.get("client_account_id")

    connection = get_db_connection()

    try:

        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT id, client_code, username, email, created_at,
                       password_changed_at, temporary_password_created_at
                FROM client_accounts
                WHERE id = %s
            """, (account_id,))

            account = cursor.fetchone()

            if not account:

                session.clear()

                return redirect(url_for("client_login"))

            cursor.execute("""
                SELECT *
                FROM client_requests
                WHERE LOWER(email) = LOWER(%s)
                ORDER BY created_at DESC, id DESC
            """, (account["email"],))

            projects = cursor.fetchall()

            approved_project_ids = []

            for project in projects:

                if project["approval_status"] == "approved":

                    approved_project_ids.append(project["id"])

                    ensure_month_rows(
                        cursor,
                        project["id"],
                        project["approved_at"]
                    )

            connection.commit()

            current_payments = {}

            if approved_project_ids:

                cursor.execute("""
                    SELECT client_id, payment_month, paid_at
                    FROM client_payments
                    WHERE payment_month = %s
                    AND client_id = ANY(%s)
                """, (
                    month_start(),
                    approved_project_ids
                ))

                current_payments = {
                    row["client_id"]: row
                    for row in cursor.fetchall()
                }

            payment_history = []

            if approved_project_ids:

                cursor.execute("""
                    SELECT
                        p.payment_month,
                        p.paid_at,
                        c.project_name
                    FROM client_payments p
                    JOIN client_requests c
                    ON c.id = p.client_id
                    WHERE p.client_id = ANY(%s)
                    ORDER BY p.payment_month DESC
                """, (approved_project_ids,))

                payment_history = cursor.fetchall()

        project_list = []

        for project in projects:

            project_view = dict(project)

            project_view["services_list"] = parse_services(
                project["services"]
            )

            project_view["approval_status"] = (
                project["approval_status"] or "pending"
            )

            payment = current_payments.get(project["id"])

            if project_view["approval_status"] == "approved":

                project_view["current_month_paid"] = bool(
                    payment and payment["paid_at"]
                )

                project_view["current_payment_date"] = (
                    payment["paid_at"] if payment else None
                )

            else:

                project_view["current_month_paid"] = False

                project_view["current_payment_date"] = None

            project_list.append(project_view)

        return render_template(
            "client_dashboard.html",
            account=account,
            projects=project_list,
            payment_history=payment_history,
            current_month=month_start().strftime("%B %Y")
        )

    finally:

        connection.close()


# =====================================================
# CLIENT ACCOUNT SETTINGS
# =====================================================

@app.route("/client-settings", methods=["GET", "POST"])
def client_settings():

    redirect_response = client_login_required()

    if redirect_response:
        return redirect_response

    account_id = session.get("client_account_id")

    error = None
    success = None

    connection = None

    if request.method == "POST":

        client_code = request.form.get(
            "client_code", ""
        ).strip().upper()

        current_password = request.form.get(
            "current_password", ""
        )

        new_password = request.form.get(
            "new_password", ""
        )

        confirm_password = request.form.get(
            "confirm_password", ""
        )

        try:

            ensure_schema()

            connection = get_db_connection()

            with connection.cursor() as cursor:

                cursor.execute("""
                    SELECT *
                    FROM client_accounts
                    WHERE id = %s
                """, (account_id,))

                account = cursor.fetchone()

                if not account:
                    session.clear()
                    return redirect(url_for("client_login"))

                if client_code != (account["client_code"] or "").strip().upper():

                    error = "Incorrect Client ID."

                elif not check_password_hash(
                    account["password_hash"],
                    current_password
                ):

                    error = "Current password is incorrect."

                elif not new_password:

                    error = "Please enter a new password."

                elif len(new_password) < 8:

                    error = "New password must contain at least 8 characters."

                elif new_password != confirm_password:

                    error = "New passwords do not match."

                elif check_password_hash(
                    account["password_hash"],
                    new_password
                ):

                    error = "New password must be different from current password."

                else:

                    new_hash = generate_password_hash(new_password)

                    cursor.execute("""
                        UPDATE client_accounts
                        SET password_hash = %s,
                            password_changed_at = CURRENT_TIMESTAMP,
                            temporary_password_created_at = NULL
                        WHERE id = %s
                    """, (
                        new_hash,
                        account_id
                    ))

                    connection.commit()

                    success = "Password changed successfully. Use your new password next time you log in."

        except Exception:

            if connection:
                connection.rollback()

            app.logger.exception("Client password change failed.")

            error = "Unable to change password. Please try again."

        finally:

            if connection:
                connection.close()

    connection = get_db_connection()

    try:

        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT id, client_code, username, email
                FROM client_accounts
                WHERE id = %s
            """, (account_id,))

            account = cursor.fetchone()

        return render_template(
            "client_settings.html",
            account=account,
            error=error,
            success=success
        )

    finally:

        connection.close()



# =====================================================
# CLIENT LOGOUT
# =====================================================

@app.route("/client-logout", methods=["POST"])
def client_logout():

    session.pop("client_account_id", None)
    session.pop("client_username", None)

    session.clear()

    response = redirect(url_for("client_login"))

    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"

    return response



# =====================================================
# OWNER FIRST-TIME SETUP
# =====================================================

@app.route("/owner-setup", methods=["GET", "POST"])
def owner_setup():

    ensure_schema()

    error = None

    connection = get_db_connection()

    try:

        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT COUNT(*) AS total
                FROM owner_accounts
            """)

            total = cursor.fetchone()["total"]

    finally:

        connection.close()

    if total > 0:

        return redirect(url_for("owner_login"))

    if request.method == "POST":

        setup_key = request.form.get("setup_key", "")

        username = request.form.get(
            "username", ""
        ).strip()

        password = request.form.get("password", "")

        confirm_password = request.form.get(
            "confirm_password", ""
        )

        saved_key = os.getenv("OWNER_SETUP_KEY", "")

        if not saved_key:

            error = "Owner setup key is not configured."

        elif not secrets.compare_digest(setup_key, saved_key):

            error = "Invalid setup key."

        elif len(username) < 3:

            error = "Username must contain at least 3 characters."

        elif len(password) < 8:

            error = "Password must contain at least 8 characters."

        elif password != confirm_password:

            error = "Passwords do not match."

        else:

            connection = get_db_connection()

            try:

                with connection.cursor() as cursor:

                    # Prevent simultaneous first-time setup attempts.
                    cursor.execute(
                        "LOCK TABLE owner_accounts IN EXCLUSIVE MODE"
                    )

                    cursor.execute("""
                        SELECT COUNT(*) AS total
                        FROM owner_accounts
                    """)

                    if cursor.fetchone()["total"] > 0:

                        return redirect(url_for("owner_login"))

                    cursor.execute("""
                        INSERT INTO owner_accounts (
                            username,
                            password_hash
                        )
                        VALUES (%s, %s)
                        RETURNING id
                    """, (
                        username,
                        generate_password_hash(password)
                    ))

                    owner = cursor.fetchone()

                connection.commit()

                session.clear()

                session["owner_logged_in"] = True

                session["owner_id"] = owner["id"]

                session["owner_username"] = username

                flash(
                    "Owner account created successfully.",
                    "success"
                )

                return redirect(url_for("owner_dashboard"))

            except psycopg2.errors.UniqueViolation:

                connection.rollback()

                error = "This username is already taken."

            except Exception:

                connection.rollback()

                app.logger.exception("Owner setup failed.")

                error = "Unable to create owner account."

            finally:

                connection.close()

    return render_template(
        "owner_setup.html",
        error=error
    )


# =====================================================
# OWNER LOGIN
# =====================================================

@app.route("/owner-login", methods=["GET", "POST"])
def owner_login():

    session.pop("owner_logged_in", None)
    session.pop("owner_id", None)
    session.pop("owner_username", None)

    ensure_schema()

    connection = get_db_connection()

    try:

        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT COUNT(*) AS total
                FROM owner_accounts
            """)

            total = cursor.fetchone()["total"]

    finally:

        connection.close()

    if total == 0:

        return redirect(url_for("owner_setup"))

    error = None

    if request.method == "POST":

        username = request.form.get(
            "username", ""
        ).strip()

        password = request.form.get("password", "")

        connection = get_db_connection()

        try:

            with connection.cursor() as cursor:

                cursor.execute("""
                    SELECT id, username, password_hash
                    FROM owner_accounts
                    WHERE LOWER(username) = LOWER(%s)
                """, (username,))

                owner = cursor.fetchone()

            if owner and check_password_hash(
                owner["password_hash"],
                password
            ):

                session.clear()

                session["owner_logged_in"] = True

                session["owner_id"] = owner["id"]

                session["owner_username"] = owner["username"]

                return redirect(url_for("owner_dashboard"))

            error = "Invalid owner username or password."

        except Exception:

            app.logger.exception("Owner login failed.")

            error = "Unable to login. Please try again."

        finally:

            connection.close()

    return render_template(
        "owner_login.html",
        error=error
    )


# =====================================================
# OWNER ACCOUNT SETTINGS
# =====================================================

@app.route("/owner-settings", methods=["GET", "POST"])
def owner_settings():

    redirect_response = login_required()

    if redirect_response:
        return redirect_response

    ensure_schema()

    owner_id = session.get("owner_id")

    error = None

    success = None

    if request.method == "POST":

        username = request.form.get(
            "username", ""
        ).strip()

        current_password = request.form.get(
            "current_password", ""
        )

        new_password = request.form.get(
            "new_password", ""
        )

        confirm_password = request.form.get(
            "confirm_password", ""
        )

        connection = get_db_connection()

        try:

            with connection.cursor() as cursor:

                cursor.execute("""
                    SELECT *
                    FROM owner_accounts
                    WHERE id = %s
                """, (owner_id,))

                owner = cursor.fetchone()

                if not owner:

                    session.clear()

                    return redirect(url_for("owner_login"))

                if not check_password_hash(
                    owner["password_hash"],
                    current_password
                ):

                    error = "Current password is incorrect."

                elif len(username) < 3:

                    error = "Username must contain at least 3 characters."

                elif new_password and len(new_password) < 8:

                    error = "New password must contain at least 8 characters."

                elif new_password != confirm_password:

                    error = "New passwords do not match."

                else:

                    password_hash = (
                        generate_password_hash(new_password)
                        if new_password
                        else owner["password_hash"]
                    )

                    cursor.execute("""
                        UPDATE owner_accounts
                        SET username = %s,
                            password_hash = %s,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                    """, (
                        username,
                        password_hash,
                        owner_id
                    ))

                    connection.commit()

                    session["owner_username"] = username

                    success = "Owner account updated successfully."

        except psycopg2.errors.UniqueViolation:

            connection.rollback()

            error = "This username is already taken."

        except Exception:

            connection.rollback()

            app.logger.exception("Owner settings update failed.")

            error = "Unable to update account settings."

        finally:

            connection.close()

    connection = get_db_connection()

    try:

        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT id, username, created_at, updated_at
                FROM owner_accounts
                WHERE id = %s
            """, (owner_id,))

            owner = cursor.fetchone()

        if not owner:

            session.clear()

            return redirect(url_for("owner_login"))

        return render_template(
            "owner_settings.html",
            owner=owner,
            error=error,
            success=success
        )

    finally:

        connection.close()


        # =====================================================
# PERMANENTLY DELETE CLIENT
# =====================================================

@app.route("/owner/delete-client/<int:client_id>", methods=["POST"])
def delete_client(client_id):

    redirect_response = login_required()

    if redirect_response:
        return redirect_response

    ensure_schema()

    connection = get_db_connection()

    try:

        with connection.cursor() as cursor:

            # Find selected client's email
            cursor.execute("""
                SELECT email
                FROM client_requests
                WHERE id = %s
            """, (client_id,))

            client = cursor.fetchone()

            if not client:
                abort(404)

            email = client["email"]

            # Delete all payment records of this client
            cursor.execute("""
                DELETE FROM client_payments
                WHERE client_id IN (
                    SELECT id
                    FROM client_requests
                    WHERE LOWER(email) = LOWER(%s)
                )
            """, (email,))

            # Delete client login account
            cursor.execute("""
                DELETE FROM client_accounts
                WHERE LOWER(email) = LOWER(%s)
            """, (email,))

            # Delete all project requests of this client
            cursor.execute("""
                DELETE FROM client_requests
                WHERE LOWER(email) = LOWER(%s)
            """, (email,))

        connection.commit()

        flash(
            "Client and all associated records permanently deleted.",
            "success"
        )

    except Exception:

        connection.rollback()

        app.logger.exception("Client deletion failed.")

        flash(
            "Unable to delete client records.",
            "error"
        )

    finally:

        connection.close()

    return redirect(url_for("owner_dashboard"))


# =====================================================
# OWNER LOGOUT
# =====================================================

@app.route("/owner-logout", methods=["POST"])
def owner_logout():

    session.clear()

    return redirect(url_for("home"))


# =====================================================
# OWNER DASHBOARD
# =====================================================

@app.route("/owner-dashboard")
def owner_dashboard():

    redirect_response = login_required()

    if redirect_response:
        return redirect_response

    ensure_schema()

    connection = get_db_connection()

    try:

        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT *
                FROM client_requests
                ORDER BY created_at DESC, id DESC
            """)

            all_clients = cursor.fetchall()

            cursor.execute("""
                SELECT id, client_code, username, email, created_at,
                       password_changed_at, temporary_password_created_at
                FROM client_accounts
            """)

            account_by_email = {
                row["email"].lower(): row
                for row in cursor.fetchall()
            }

            for client in all_clients:

                account = account_by_email.get(
                    client["email"].lower()
                )

                client["client_account"] = account

            approved_clients = [
                c for c in all_clients
                if c["approval_status"] == "approved"
            ]

            pending_clients = [
                c for c in all_clients
                if c["approval_status"] == "pending"
            ]

            rejected_clients = [
                c for c in all_clients
                if c["approval_status"] == "rejected"
            ]

            for client in approved_clients:

                ensure_month_rows(
                    cursor,
                    client["id"],
                    client["approved_at"]
                )

            connection.commit()

            cursor.execute("""
                SELECT
                    p.client_id,
                    p.payment_month,
                    p.paid_at
                FROM client_payments p
                WHERE p.payment_month = %s
            """, (month_start(),))

            current_payments = {
                row["client_id"]: row
                for row in cursor.fetchall()
            }

        payment_done = []

        payment_not_done = []

        for client in approved_clients:

            payment = current_payments.get(client["id"])

            client_view = dict(client)

            client_view["services_list"] = parse_services(
                client["services"]
            )

            client_view["current_month_paid"] = bool(
                payment and payment["paid_at"]
            )

            client_view["current_payment_date"] = (
                payment["paid_at"] if payment else None
            )

            if client_view["current_month_paid"]:

                payment_done.append(client_view)

            else:

                payment_not_done.append(client_view)

        for client in pending_clients + rejected_clients:

            client["services_list"] = parse_services(
                client["services"]
            )

        return render_template(
            "owner_dashboard.html",
            pending_clients=pending_clients,
            approved_clients=approved_clients,
            rejected_clients=rejected_clients,
            payment_done=payment_done,
            payment_not_done=payment_not_done,
            current_month=month_start().strftime("%B %Y")
        )

    finally:

        connection.close()




# =====================================================
# ADMIN APPROVE CLIENT
# =====================================================

@app.route("/owner/approve/<int:client_id>", methods=["POST"])
def approve_client(client_id):

    redirect_response = login_required()

    if redirect_response:
        return redirect_response

    ensure_schema()

    connection = get_db_connection()

    try:

        with connection.cursor() as cursor:

            cursor.execute("""
                UPDATE client_requests
                SET approval_status = 'approved',
                    approved_at = COALESCE(
                        approved_at,
                        CURRENT_TIMESTAMP
                    )
                WHERE id = %s
                RETURNING id, approved_at
            """, (client_id,))

            client = cursor.fetchone()

            if not client:
                abort(404)

            ensure_month_rows(
                cursor,
                client["id"],
                client["approved_at"]
            )

        connection.commit()

        flash(
            "Client approved successfully.",
            "success"
        )

    finally:

        connection.close()

    return redirect(
        url_for("owner_dashboard") + "#approved"
    )


# =====================================================
# ADMIN REJECT CLIENT
# =====================================================

@app.route("/owner/reject/<int:client_id>", methods=["POST"])
def reject_client(client_id):

    redirect_response = login_required()

    if redirect_response:
        return redirect_response

    connection = get_db_connection()

    try:

        with connection.cursor() as cursor:

            cursor.execute("""
                UPDATE client_requests
                SET approval_status = 'rejected'
                WHERE id = %s
                AND approval_status = 'pending'
                RETURNING id
            """, (client_id,))

            client = cursor.fetchone()

            if not client:
                abort(404)

        connection.commit()

        flash(
            "Client request rejected.",
            "success"
        )

    finally:

        connection.close()

    return redirect(
        url_for("owner_dashboard") + "#pending"
    )


# =====================================================
# ADMIN MARK PAYMENT DONE
# =====================================================

@app.route("/owner/payment-done/<int:client_id>", methods=["POST"])
def mark_payment_done(client_id):

    redirect_response = login_required()

    if redirect_response:
        return redirect_response

    ensure_schema()

    connection = get_db_connection()

    try:

        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT id, approved_at
                FROM client_requests
                WHERE id = %s
                AND approval_status = 'approved'
            """, (client_id,))

            client = cursor.fetchone()

            if not client:
                abort(404)

            ensure_month_rows(
                cursor,
                client_id,
                client["approved_at"]
            )

            cursor.execute("""
                UPDATE client_payments
                SET paid_at = CURRENT_TIMESTAMP
                WHERE client_id = %s
                AND payment_month = %s
            """, (
                client_id,
                month_start()
            ))

        connection.commit()

        flash(
            "Payment marked as done for this month.",
            "success"
        )

    finally:

        connection.close()

    return redirect(
        url_for("owner_dashboard") + "#payment-done"
    )


# =====================================================
# ADMIN RESET CLIENT PASSWORD
# =====================================================

@app.route("/owner/reset-client-password/<int:account_id>", methods=["POST"])
def reset_client_password(account_id):

    redirect_response = login_required()

    if redirect_response:
        return redirect_response

    temporary_password = secrets.token_urlsafe(9)

    client_id = request.form.get("client_id", type=int)

    connection = get_db_connection()

    try:

        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT id, client_code, email
                FROM client_accounts
                WHERE id = %s
            """, (account_id,))

            account = cursor.fetchone()

            if not account:
                abort(404)

            cursor.execute("""
                UPDATE client_accounts
                SET password_hash = %s,
                    temporary_password_created_at = CURRENT_TIMESTAMP,
                    password_changed_at = NULL
                WHERE id = %s
            """, (
                generate_password_hash(temporary_password),
                account_id
            ))

            # Verify that selected project belongs to this account
            if client_id:

                cursor.execute("""
                    SELECT id
                    FROM client_requests
                    WHERE id = %s
                    AND LOWER(email) = LOWER(%s)
                """, (client_id, account["email"]))

                project = cursor.fetchone()

                if not project:
                    abort(404)

        connection.commit()

        flash(
            "New temporary password for "
            + account["client_code"]
            + ": "
            + temporary_password,
            "success"
        )

    except Exception:

        connection.rollback()
        app.logger.exception("Client password reset failed.")
        raise

    finally:

        connection.close()

    if client_id:
        return redirect(
            url_for("payment_history", client_id=client_id)
        )

    return redirect(url_for("owner_dashboard"))


# =====================================================
# ADMIN PAYMENT HISTORY
# =====================================================

@app.route("/owner/payment-history/<int:client_id>")
def payment_history(client_id):

    redirect_response = login_required()

    if redirect_response:
        return redirect_response

    ensure_schema()

    connection = get_db_connection()

    try:

        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT *
                FROM client_requests
                WHERE id = %s
            """, (client_id,))

            client = cursor.fetchone()

            if not client:
                abort(404)

            # Find existing account using normalized email
            cursor.execute("""
                SELECT id, client_code, username, email
                FROM client_accounts
                WHERE LOWER(TRIM(email)) = LOWER(TRIM(%s))
                LIMIT 1
            """, (client["email"],))

            client_account = cursor.fetchone()

            if client["approval_status"] == "approved":

                ensure_month_rows(
                    cursor,
                    client_id,
                    client["approved_at"]
                )

                connection.commit()

            cursor.execute("""
                SELECT payment_month, paid_at
                FROM client_payments
                WHERE client_id = %s
                ORDER BY payment_month DESC
            """, (client_id,))

            payments = cursor.fetchall()

        return render_template(
            "payment_history.html",
            client=client,
            client_account=client_account,
            payments=payments,
            current_month=month_start()
        )

    finally:
        connection.close()


# =====================================================
# TEST ROUTES
# =====================================================

@app.route("/test")
def test():

    return {
        "status": "success",
        "message": "SOFT.RSQUARE Backend Connected Successfully!"
    }


@app.route("/test-db")
def test_db():

    try:

        connection = get_db_connection()

        with connection.cursor() as cursor:

            cursor.execute("SELECT 1")

            cursor.fetchone()

        connection.close()

        return {
            "status": "success",
            "message": "Neon Database Connected Successfully!"
        }

    except Exception:

        app.logger.exception(
            "Database connection test failed."
        )

        return {
            "status": "error",
            "message": "Database connection failed."
        }, 500

@app.route("/check-owner-account")
def check_owner_account():
    connection = get_db_connection()

    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT id, username,
                       LENGTH(password_hash) AS hash_length
                FROM owner_accounts
            """)
            owners = cursor.fetchall()

        return {
            "total_accounts": len(owners),
            "accounts": owners
        }

    finally:
        connection.close()


# =====================================================
# RUN APPLICATION
# =====================================================

if __name__ == "__main__":

    app.run(debug=True)