
import os
import re
import hmac
import secrets
from functools import wraps

import oracledb
from dotenv import load_dotenv
from flask import (
    Flask, abort, flash, jsonify, redirect,
    render_template, request, session, url_for
)
from werkzeug.security import check_password_hash, generate_password_hash
from db import get_connection
from datetime import date, datetime, timedelta
import math
from decimal import Decimal, InvalidOperation

load_dotenv()

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ["FLASK_SECRET_KEY"]

DEFAULT_HOUSE_FEE_PER_MARLA = Decimal("500")
DEFAULT_PLOT_FEE_PER_MARLA = Decimal("300")


def get_fees_per_marla():
    """Current house and plot fees per marla, from SOCIETY_SETTING."""
    fees = {
        "house": DEFAULT_HOUSE_FEE_PER_MARLA,
        "plot": DEFAULT_PLOT_FEE_PER_MARLA,
    }
    try:
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT SETTING_KEY, SETTING_VALUE FROM SOCIETY_SETTING "
                    "WHERE SETTING_KEY IN ('HOUSE_FEE_PER_MARLA', 'PLOT_FEE_PER_MARLA')"
                )
                for key, val in cursor.fetchall():
                    parsed = Decimal(str(val))
                    if parsed > 0:
                        if key == "HOUSE_FEE_PER_MARLA":
                            fees["house"] = parsed
                        elif key == "PLOT_FEE_PER_MARLA":
                            fees["plot"] = parsed
    except Exception:
        pass
    return fees


def set_fees_per_marla(house_fee, plot_fee, username):
    items = [
        ("HOUSE_FEE_PER_MARLA", str(house_fee)),
        ("PLOT_FEE_PER_MARLA", str(plot_fee)),
    ]
    with get_connection() as connection:
        with connection.cursor() as cursor:
            for key, val in items:
                cursor.execute(
                    "UPDATE SOCIETY_SETTING SET SETTING_VALUE = :v, "
                    "UPDATED_AT = SYSDATE, UPDATED_BY = :u "
                    "WHERE SETTING_KEY = :k",
                    {"v": val, "u": username, "k": key},
                )
                if cursor.rowcount == 0:
                    cursor.execute(
                        "INSERT INTO SOCIETY_SETTING "
                        "(SETTING_KEY, SETTING_VALUE, UPDATED_AT, UPDATED_BY) "
                        "VALUES (:k, :v, SYSDATE, :u)",
                        {"k": key, "v": val, "u": username},
                    )
        connection.commit()


def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login_page"))
        return func(*args, **kwargs)
    return wrapper


# Role-based access. "view" = list page only, no Add/Edit/Delete.
# "full" = list + create + edit + delete. Anything not listed
# for a role is denied entirely (sidebar hides it, direct
# URLs are blocked server-side, not just hidden in the UI).
#   ADMIN:    everything, plus Settings (change the fee).
#   SECURITY: Visitors full; Residents + Vehicles view-only.
#   STAFF:    Complaints, Bookings, Bills full; Houses,
#             Residents, Visitors, Vehicles, Facilities view-only.
ROLE_ACCESS = {
    "ADMIN": {
        "owners": "full", "houses": "full", "residents": "full",
        "tenants": "full", "leases": "full", "vehicles": "full",
        "visitors": "full", "employees": "full", "facilities": "full",
        "bills": "full", "complaints": "full", "bookings": "full",
        "expenses": "full",
        "settings": "full",
    },
    "SECURITY": {
        "visitors": "full",
        "residents": "view", "vehicles": "view",
    },
    "STAFF": {
        "complaints": "full", "bookings": "full",
        "houses": "view", "residents": "view", "visitors": "view",
        "vehicles": "view", "facilities": "view",
    },
}


def can_access(module, level="view"):
    """True if the logged-in role may use a module at this level."""
    role = session.get("role")
    if role is None:
        return False
    access = ROLE_ACCESS.get(role, {}).get(module)
    if access is None:
        return False
    if level == "view":
        return access in ("view", "full")
    return access == "full"


def require_access(module, level="view"):
    """login_required + role check for one module/level."""
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            if "user_id" not in session:
                flash("Please log in to continue.", "warning")
                return redirect(url_for("login_page"))
            if not can_access(module, level):
                flash("You do not have access to that page "
                      "for your role (%s)." % session.get("role"),
                      "danger")
                return redirect(url_for("home"))
            return func(*args, **kwargs)
        return wrapper
    return decorator


@app.context_processor
def inject_access():
    return {"can_access": can_access,
            "current_role": session.get("role")}


def fetch_owners():
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT OWNER_ID, FIRST_NAME, LAST_NAME,
                       MOBILE_NUMBER, EMAIL_ADDRESS
                FROM OWNER
                ORDER BY OWNER_ID
            """)
            records = cursor.fetchall()

    owners = []

    for record in records:
        owners.append({
            "owner_id": record[0],
            "first_name": record[1],
            "last_name": record[2],
            "mobile_number": record[3],
            "email_address": record[4]
        })

    return owners



# =========================================
# DASHBOARD
# =========================================

@app.route("/")
@login_required
def home():
    tables = (
        "OWNER", "HOUSE", "RESIDENT", "TENANT", "LEASE",
        "VEHICLE", "VISITOR", "EMPLOYEE", "FACILITY",
        "MAINTENANCE_BILL", "COMPLAINT", "BOOKING", "EXPENSE",
    )
    counts = {}
    unpaid_count = 0
    unpaid_total = Decimal("0")
    overdue_count = 0
    overdue_total = Decimal("0")
    open_complaints = 0
    active_residents = 0
    active_leases = 0
    expiring_leases_count = 0
    expiring_leases = []
    occupancy_counts = {
        "OWNER-OCCUPIED": 0,
        "TENANT-OCCUPIED": 0,
        "VACANT": 0,
    }
    recent_visitors = []
    recent_complaints = []
    with get_connection() as connection:
        with connection.cursor() as cursor:
            for table in tables:
                try:
                    cursor.execute(
                        "SELECT COUNT(*) FROM " + table
                    )
                    counts[table.lower()] = cursor.fetchone()[0]
                except oracledb.DatabaseError:
                    # EXPENSE table not created yet on an old database.
                    counts[table.lower()] = 0
            cursor.execute("""
                SELECT COUNT(*), NVL(SUM(TOTAL_AMOUNT), 0)
                FROM MAINTENANCE_BILL
                WHERE PAYMENT_STATUS = 'UNPAID'
            """)
            row = cursor.fetchone()
            unpaid_count = row[0]
            unpaid_total = row[1]
            cursor.execute("""
                SELECT COUNT(*), NVL(SUM(TOTAL_AMOUNT), 0)
                FROM MAINTENANCE_BILL
                WHERE PAYMENT_STATUS = 'UNPAID'
                  AND DUE_DATE < TRUNC(SYSDATE)
            """)
            row = cursor.fetchone()
            overdue_count = row[0]
            overdue_total = row[1]
            cursor.execute("""
                SELECT COUNT(*)
                FROM COMPLAINT
                WHERE COMPLAINT_STATUS = 'OPEN'
            """)
            open_complaints = cursor.fetchone()[0]
            cursor.execute("""
                SELECT OCCUPANCY_STATUS, COUNT(*)
                FROM HOUSE
                GROUP BY OCCUPANCY_STATUS
            """)
            for status_val, cnt in cursor.fetchall():
                if status_val in occupancy_counts:
                    occupancy_counts[status_val] = cnt
            cursor.execute("""
                SELECT COUNT(*)
                FROM RESIDENT
                WHERE MOVE_OUT_DATE IS NULL
            """)
            active_residents = cursor.fetchone()[0]
            cursor.execute("""
                SELECT COUNT(*)
                FROM LEASE
                WHERE LEASE_STATUS = 'ACTIVE'
            """)
            active_leases = cursor.fetchone()[0]
            cursor.execute("""
                SELECT COUNT(*)
                FROM LEASE
                WHERE LEASE_STATUS = 'ACTIVE'
                  AND LEASE_END_DATE >= TRUNC(SYSDATE)
                  AND LEASE_END_DATE <= TRUNC(SYSDATE) + 30
            """)
            expiring_leases_count = cursor.fetchone()[0]
            cursor.execute("""
                SELECT * FROM (
                    SELECT H.HOUSE_NO, H.BLOCK_NAME, T.FULL_NAME,
                           TO_CHAR(L.LEASE_END_DATE, 'YYYY-MM-DD')
                    FROM LEASE L
                    JOIN HOUSE H ON L.HOUSE_ID = H.HOUSE_ID
                    JOIN TENANT T ON L.TENANT_ID = T.TENANT_ID
                    WHERE L.LEASE_STATUS = 'ACTIVE'
                      AND L.LEASE_END_DATE >= TRUNC(SYSDATE)
                      AND L.LEASE_END_DATE <= TRUNC(SYSDATE) + 30
                    ORDER BY L.LEASE_END_DATE ASC
                ) WHERE ROWNUM <= 3
            """)
            for r in cursor.fetchall():
                expiring_leases.append({
                    "house_no": r[0],
                    "block_name": r[1],
                    "tenant_name": r[2],
                    "end_date": r[3],
                })
            cursor.execute("""
                SELECT * FROM (
                    SELECT V.VISITOR_NAME, V.PURPOSE_OF_VISIT,
                           TO_CHAR(V.ENTRY_TIME, 'YYYY-MM-DD HH24:MI'),
                           TO_CHAR(V.EXIT_TIME, 'YYYY-MM-DD HH24:MI'),
                           H.HOUSE_NO, H.BLOCK_NAME
                    FROM VISITOR V
                    JOIN HOUSE H ON V.HOUSE_ID = H.HOUSE_ID
                    ORDER BY V.ENTRY_TIME DESC
                ) WHERE ROWNUM <= 5
            """)
            for r in cursor.fetchall():
                recent_visitors.append({
                    "visitor_name": r[0], "purpose": r[1],
                    "entry_time": r[2], "exit_time": r[3],
                    "house_no": r[4], "block_name": r[5],
                })
            cursor.execute("""
                SELECT * FROM (
                    SELECT C.COMPLAINT_ID, C.COMPLAINT_CATEGORY,
                           C.ISSUE_DESCRIPTION, C.COMPLAINT_STATUS,
                           TO_CHAR(C.DATE_REPORTED, 'YYYY-MM-DD'),
                           H.HOUSE_NO, H.BLOCK_NAME
                    FROM COMPLAINT C
                    JOIN HOUSE H ON C.HOUSE_ID = H.HOUSE_ID
                    ORDER BY C.DATE_REPORTED DESC
                ) WHERE ROWNUM <= 5
            """)
            for r in cursor.fetchall():
                recent_complaints.append({
                    "complaint_id": r[0], "category": r[1],
                    "description": r[2], "status": r[3],
                    "date_reported": r[4],
                    "house_no": r[5], "block_name": r[6],
                })
    # Net earning (all time):
    #   income   = all maintenance bills + all booking charges
    #   outgoing = all expenses + monthly salaries of ACTIVE employees
    #   net      = income - outgoing
    # Bills/bookings are counted at their full charged amount,
    # whether PAID or UNPAID. Salaries are the current monthly
    # salary bill, not a per-month history.
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT NVL(SUM(TOTAL_AMOUNT), 0) FROM MAINTENANCE_BILL")
            bills_total = Decimal(str(cursor.fetchone()[0]))
            cursor.execute(
                "SELECT NVL(SUM(TOTAL_CALCULATED_FEE), 0) FROM BOOKING")
            bookings_total = Decimal(str(cursor.fetchone()[0]))
            cursor.execute(
                "SELECT NVL(SUM(MONTHLY_SALARY), 0) FROM EMPLOYEE "
                "WHERE STATUS = 'ACTIVE'")
            salaries_total = Decimal(str(cursor.fetchone()[0]))
            try:
                cursor.execute("SELECT NVL(SUM(AMOUNT), 0) FROM EXPENSE")
                expenses_total = Decimal(str(cursor.fetchone()[0]))
            except oracledb.DatabaseError:
                # EXPENSE table not created yet on an old database:
                # dashboard still works, expenses count as zero.
                expenses_total = Decimal("0")
    total_income = bills_total + bookings_total
    total_outgoing = expenses_total + salaries_total
    net_earning = total_income - total_outgoing
    return render_template(
        "dashboard.html",
        counts=counts,
        unpaid_count=unpaid_count,
        unpaid_total=unpaid_total,
        overdue_count=overdue_count,
        overdue_total=overdue_total,
        open_complaints=open_complaints,
        active_residents=active_residents,
        active_leases=active_leases,
        expiring_leases_count=expiring_leases_count,
        expiring_leases=expiring_leases,
        occupancy_counts=occupancy_counts,
        recent_visitors=recent_visitors,
        recent_complaints=recent_complaints,
        bills_total=bills_total,
        bookings_total=bookings_total,
        expenses_total=expenses_total,
        salaries_total=salaries_total,
        total_income=total_income,
        total_outgoing=total_outgoing,
        net_earning=net_earning,
    )


@app.route("/login", methods=["GET", "POST"])
def login_page():
    if "user_id" in session:
        return redirect(url_for("home"))
    error = None
    username = ""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = None
        try:
            with get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("""
                        SELECT USER_ID, USERNAME, PASSWORD_HASH,
                               FULL_NAME, ROLE, STATUS
                        FROM APP_USER
                        WHERE UPPER(USERNAME) = :username
                    """, {"username": username.upper()})
                    row = cursor.fetchone()
            if row:
                user = {"user_id": row[0], "username": row[1],
                        "password_hash": row[2], "full_name": row[3],
                        "role": row[4], "status": row[5]}
        except oracledb.DatabaseError:
            app.logger.exception("Login lookup failed")
            error = "Database error. Please try again."
        if error is None:
            if (user is None or user["status"] != "ACTIVE"
                    or not check_password_hash(user["password_hash"], password)):
                error = "Invalid username or password."
            else:
                session["user_id"] = user["user_id"]
                session["username"] = user["username"]
                session["full_name"] = user["full_name"]
                session["role"] = user["role"]
                flash("Welcome, %s!" % user["full_name"], "success")
                return redirect(url_for("home"))
    return render_template("login.html", error=error, username=username)



@app.route("/settings", methods=["GET", "POST"])
@require_access("settings", "full")
def settings_page():
    _ensure_csrf("settings_csrf_token")
    error = None
    fees = get_fees_per_marla()
    if request.method == "POST":
        _check_csrf("settings_csrf_token")
        raw_house = request.form.get("house_fee_per_marla", "").strip()
        raw_plot = request.form.get("plot_fee_per_marla", "").strip()
        try:
            new_house = Decimal(raw_house)
            new_plot = Decimal(raw_plot)
            if (
                new_house <= 0 or new_house > 100000
                or new_plot <= 0 or new_plot > 100000
            ):
                raise ValueError
            new_house = new_house.quantize(Decimal("0.01"))
            new_plot = new_plot.quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            error = "Enter fees per marla between 0.01 and 100000 PKR."
            new_house = None
            new_plot = None

        if new_house is not None:
            try:
                set_fees_per_marla(new_house, new_plot, session.get("username", ""))
            except oracledb.DatabaseError:
                app.logger.exception("Fee update failed")
                error = "Database error. The fees were not changed."
            else:
                flash(
                    "Society fees updated: House %s PKR, Plot %s PKR per marla. "
                    "New bills will use these rates; existing bills are not changed."
                    % (new_house, new_plot),
                    "success",
                )
                return redirect(url_for("settings_page"))

    return render_template(
        "settings.html",
        fees=fees,
        error=error,
        csrf_token=session["settings_csrf_token"],
    )


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login_page"))


def _ensure_csrf(key):
    if key not in session:
        session[key] = secrets.token_urlsafe(32)
    return session[key]


def _check_csrf(key):
    submitted = request.form.get("_csrf_token", "")
    if not hmac.compare_digest(session.get(key, ""), submitted):
        abort(400, "Invalid form security token.")


def _parse_date(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value or ""):
        raise ValueError
    return date.fromisoformat(value)


def _parse_datetime(value):
    if not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", value or ""
    ):
        raise ValueError
    return datetime.strptime(value, "%Y-%m-%dT%H:%M")


def _parse_decimal(value, max_value="99999999.99"):
    amount = Decimal(value)
    if (not amount.is_finite() or amount < 0
            or amount > Decimal(max_value)
            or amount.as_tuple().exponent < -2):
        raise InvalidOperation
    return amount


NAME_RE = re.compile(r"^[A-Za-z][A-Za-z .'-]*$")


def _is_valid_name(value, max_len):
    """Letters, spaces, hyphen, apostrophe and dot only, starting with a letter."""
    return bool(value) and len(value) <= max_len and bool(NAME_RE.fullmatch(value.strip()))


def _is_digits(value, min_len=1, max_len=20):
    return bool(re.fullmatch(r"[0-9]{%d,%d}" % (min_len, max_len), value or ""))


def _maintenance_weekday(schedule):
    """Weekday (0=Mon..6=Sun) named in a schedule like 'EVERY MONDAY', else None."""
    if not schedule:
        return None
    days = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
    upper = schedule.upper()
    for i, day in enumerate(days):
        if day in upper:
            return i
    return None


def _is_maintenance_day(schedule, booking_date):
    weekday = _maintenance_weekday(schedule)
    return weekday is not None and booking_date.weekday() == weekday


def _parse_operational_hours(hours_text):
    """Parse 'HH:MM - HH:MM' into (open_time, close_time) or None."""
    if not hours_text:
        return None
    m = re.fullmatch(r"\s*([0-9]{1,2}):([0-9]{2})\s*-\s*([0-9]{1,2}):([0-9]{2})\s*", hours_text)
    if not m:
        return None
    try:
        from datetime import time as _time
        open_t = _time(int(m.group(1)), int(m.group(2)))
        close_t = _time(int(m.group(3)), int(m.group(4)))
    except ValueError:
        return None
    return (open_t, close_t)


def _fetch_houses_for_form():
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT HOUSE_ID, HOUSE_NO, STREET_NUMBER, BLOCK_NAME,
                       SIZE_IN_MARLA, CONSTRUCTION_STATUS
                FROM HOUSE
                ORDER BY BLOCK_NAME, STREET_NUMBER, HOUSE_NO
            """)
            return [
                {
                    "id": row[0],
                    "label": f"House {row[1]}, Street {row[2]}, {row[3]}",
                    "size": float(row[4] or 0),
                    "status": (row[5] or "HOUSE").upper(),
                }
                for row in cursor.fetchall()
            ]

# =========================================
# VEHICLE MANAGEMENT - UPDATE
# =========================================

def _fetch_vehicle(vehicle_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT LICENSE_PLATE_NO, VEHICLE_MAKE,
                       VEHICLE_MODEL, VEHICLE_COLOR,
                       RESIDENT_ID
                FROM VEHICLE
                WHERE VEHICLE_ID = :vehicle_id
            """, {"vehicle_id": vehicle_id})
            row = cursor.fetchone()
    if row is None:
        return None
    return {
        "license_plate_no": row[0],
        "vehicle_make": row[1],
        "vehicle_model": row[2] or "",
        "vehicle_color": row[3] or "",
        "resident_id": str(row[4]),
    }


def _validate_vehicle(values, residents, vehicle_id=None):
    if not values["license_plate_no"]:
        return "License plate number is required."
    if len(values["license_plate_no"]) > 20:
        return "License plate cannot exceed 20 characters."
    if not values["vehicle_make"]:
        return "Vehicle make is required."
    if len(values["vehicle_make"]) > 50:
        return "Vehicle make cannot exceed 50 characters."
    if not _is_valid_name(values["vehicle_make"], 50):
        return "Vehicle make may contain letters, spaces, hyphens and apostrophes only."
    if values["vehicle_model"] and not _is_valid_name(values["vehicle_model"], 50):
        return "Vehicle model may contain letters, spaces, hyphens and apostrophes only."
    if values["vehicle_color"] and not _is_valid_name(values["vehicle_color"], 30):
        return "Vehicle colour may contain letters, spaces, hyphens and apostrophes only."
    if values["resident_id"] not in {
        str(r["id"]) for r in residents
    }:
        return "Please select a current registered resident."
    return None


@app.route("/vehicles/<int:vehicle_id>/edit", methods=["GET", "POST"])
@require_access('vehicles', 'full')
def edit_vehicle(vehicle_id):
    values = _fetch_vehicle(vehicle_id)
    if values is None:
        abort(404)
    residents = fetch_vehicle_resident_options()
    if values["resident_id"] not in {str(r["id"]) for r in residents}:
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT R.RESIDENT_ID, R.FULL_NAME,
                           R.RELATION_TYPE, H.HOUSE_NO,
                           H.STREET_NUMBER, H.BLOCK_NAME
                    FROM RESIDENT R
                    JOIN HOUSE H ON R.HOUSE_ID = H.HOUSE_ID
                    WHERE R.RESIDENT_ID = :resident_id
                """, {"resident_id": int(values["resident_id"])})
                row = cursor.fetchone()
                if row:
                    residents.append({
                        "id": row[0], "name": row[1],
                        "relation_type": row[2], "house_no": row[3],
                        "street_number": row[4], "block_name": row[5],
                    })
    _ensure_csrf("vehicle_csrf_token")
    error = None
    if request.method == "POST":
        _check_csrf("vehicle_csrf_token")
        for field in (
            "license_plate_no", "vehicle_make", "vehicle_model",
            "vehicle_color", "resident_id",
        ):
            values[field] = request.form.get(field, "").strip()
        for field in (
            "license_plate_no", "vehicle_make", "vehicle_model",
            "vehicle_color",
        ):
            values[field] = values[field].upper()
        error = _validate_vehicle(values, residents)
        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            SELECT COUNT(*) FROM VEHICLE
                            WHERE UPPER(LICENSE_PLATE_NO) = :plate
                              AND VEHICLE_ID != :vehicle_id
                        """, {"plate": values["license_plate_no"],
                              "vehicle_id": vehicle_id})
                        if cursor.fetchone()[0]:
                            error = ("This license plate is already "
                                     "registered.")
                        if error is None:
                            cursor.execute("""
                                UPDATE VEHICLE
                                SET LICENSE_PLATE_NO = :plate,
                                    VEHICLE_MAKE = :make,
                                    VEHICLE_MODEL = :model,
                                    VEHICLE_COLOR = :color,
                                    RESIDENT_ID = :resident_id
                                WHERE VEHICLE_ID = :vehicle_id
                            """, {
                                "plate": values["license_plate_no"],
                                "make": values["vehicle_make"],
                                "model": values["vehicle_model"] or None,
                                "color": values["vehicle_color"] or None,
                                "resident_id": int(values["resident_id"]),
                                "vehicle_id": vehicle_id,
                            })
                            if cursor.rowcount == 0:
                                abort(404)
                            connection.commit()
                if error is None:
                    flash("Vehicle updated successfully!", "success")
                    return redirect(url_for("vehicles_page"))
            except oracledb.IntegrityError as exc:
                code = getattr(exc.args[0], "code", None)
                if code == 1:
                    error = ("Duplicate license plate. Check the "
                             "existing records.")
                elif code == 2291:
                    error = "The selected resident does not exist."
                else:
                    app.logger.exception("Vehicle update failed")
                    error = "Could not update the vehicle."
            except oracledb.DatabaseError:
                app.logger.exception("Vehicle update failed")
                error = "Database error. Vehicle was not updated."
    return render_template(
        "vehicle_edit.html",
        vehicle_id=vehicle_id,
        residents=residents,
        values=values,
        error=error,
        csrf_token=session["vehicle_csrf_token"],
        today=date.today().isoformat(),
    )


@app.route("/vehicles/<int:vehicle_id>/delete", methods=["GET", "POST"])
@require_access('vehicles', 'full')
def delete_vehicle(vehicle_id):
    _ensure_csrf("vehicle_csrf_token")
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT V.LICENSE_PLATE_NO, V.VEHICLE_MAKE,
                       V.VEHICLE_MODEL, R.FULL_NAME,
                       H.HOUSE_NO, H.BLOCK_NAME
                FROM VEHICLE V
                JOIN RESIDENT R ON V.RESIDENT_ID = R.RESIDENT_ID
                JOIN HOUSE H ON R.HOUSE_ID = H.HOUSE_ID
                WHERE V.VEHICLE_ID = :vehicle_id
            """, {"vehicle_id": vehicle_id})
            row = cursor.fetchone()
    if row is None:
        abort(404)
    vehicle = {
        "license_plate_no": row[0], "vehicle_make": row[1],
        "vehicle_model": row[2], "resident_name": row[3],
        "house_no": row[4], "block_name": row[5],
    }
    if request.method == "POST":
        _check_csrf("vehicle_csrf_token")
        try:
            with get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("""
                        DELETE FROM VEHICLE
                        WHERE VEHICLE_ID = :vehicle_id
                    """, {"vehicle_id": vehicle_id})
                    deleted = cursor.rowcount
                    if deleted == 1:
                        connection.commit()
            if deleted == 0:
                abort(404)
            flash("Vehicle deleted successfully!", "success")
            return redirect(url_for("vehicles_page"))
        except oracledb.DatabaseError:
            app.logger.exception("Vehicle deletion failed")
            flash("Database error. Vehicle was not deleted.", "danger")
            return redirect(url_for("vehicles_page"))
    return render_template(
        "vehicle_delete.html",
        vehicle_id=vehicle_id,
        vehicle=vehicle,
        csrf_token=session["vehicle_csrf_token"],
    )


# =========================================
# VISITOR MANAGEMENT
# =========================================

def fetch_visitors():
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT V.VISITOR_ID, V.VISITOR_NAME,
                       V.CNIC_NUMBER, V.VEHICLE_REGISTRATION,
                       TO_CHAR(V.ENTRY_TIME, 'YYYY-MM-DD HH24:MI'),
                       TO_CHAR(V.EXIT_TIME, 'YYYY-MM-DD HH24:MI'),
                       V.PURPOSE_OF_VISIT,
                       H.HOUSE_ID, H.HOUSE_NO,
                       H.STREET_NUMBER, H.BLOCK_NAME
                FROM VISITOR V
                JOIN HOUSE H ON V.HOUSE_ID = H.HOUSE_ID
                ORDER BY V.ENTRY_TIME DESC, V.VISITOR_ID DESC
            """)
            records = cursor.fetchall()
    return [{
        "visitor_id": r[0], "visitor_name": r[1],
        "cnic_number": r[2], "vehicle_registration": r[3],
        "entry_time": r[4], "exit_time": r[5],
        "purpose": r[6], "house_id": r[7],
        "house_no": r[8], "street_number": r[9],
        "block_name": r[10],
    } for r in records]


@app.route("/visitors")
@require_access('visitors', 'view')
def visitors_page():
    return render_template("visitors.html", visitors=fetch_visitors())


def _visitor_values():
    fields = ("visitor_name", "cnic_number", "vehicle_registration",
              "entry_time", "exit_time", "purpose_of_visit", "house_id")
    return {f: request.form.get(f, "").strip() for f in fields}


def _validate_visitor(values, houses):
    if not _is_valid_name(values["visitor_name"], 100):
        return "Visitor name may contain letters, spaces, hyphens and apostrophes only (maximum 100 characters)."
    cnic = values["cnic_number"].replace("-", "")
    if cnic and not re.fullmatch(r"[0-9]{13}", cnic):
        return "CNIC must contain 13 digits (hyphens are optional)."
    if len(values["vehicle_registration"]) > 20:
        return "Vehicle registration cannot exceed 20 characters."
    if not values["purpose_of_visit"] or len(values["purpose_of_visit"]) > 150:
        return "Purpose of visit is required (maximum 150 characters)."
    if values["house_id"] not in {str(h["id"]) for h in houses}:
        return "Choose a registered house."
    try:
        entry = _parse_datetime(values["entry_time"]) if values["entry_time"] else None
    except ValueError:
        return "Enter a valid entry date and time."
    if values["exit_time"]:
        try:
            exit_time = _parse_datetime(values["exit_time"])
        except ValueError:
            return "Enter a valid exit date and time."
        if entry is not None and exit_time < entry:
            return "Exit time cannot be before entry time."
    return None


@app.route("/visitors/new", methods=["GET", "POST"])
@require_access('visitors', 'full')
def register_visitor():
    houses = _fetch_houses_for_form()
    _ensure_csrf("visitor_csrf_token")
    values = _visitor_values()
    if request.method == "GET":
        values["entry_time"] = datetime.now().strftime("%Y-%m-%dT%H:%M")
    error = None
    if request.method == "POST":
        _check_csrf("visitor_csrf_token")
        if not values["entry_time"]:
            values["entry_time"] = datetime.now().strftime("%Y-%m-%dT%H:%M")
        error = _validate_visitor(values, houses)
        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            INSERT INTO VISITOR (
                                VISITOR_ID, VISITOR_NAME, CNIC_NUMBER,
                                VEHICLE_REGISTRATION, ENTRY_TIME,
                                EXIT_TIME, PURPOSE_OF_VISIT, HOUSE_ID
                            ) VALUES (
                                SEQ_VISITOR_ID.NEXTVAL, :name, :cnic,
                                :vehicle_reg,
                                TO_DATE(:entry_time, 'YYYY-MM-DD HH24:MI'),
                                TO_DATE(:exit_time, 'YYYY-MM-DD HH24:MI'),
                                :purpose, :house_id
                            )
                        """, {
                            "name": values["visitor_name"],
                            "cnic": values["cnic_number"].replace("-", "") or None,
                            "vehicle_reg": values["vehicle_registration"] or None,
                            "entry_time": values["entry_time"].replace("T", " "),
                            "exit_time": values["exit_time"].replace("T", " ") or None,
                            "purpose": values["purpose_of_visit"],
                            "house_id": int(values["house_id"]),
                        })
                    connection.commit()
                flash("Visitor registered successfully!", "success")
                return redirect(url_for("visitors_page"))
            except oracledb.IntegrityError as exc:
                code = getattr(exc.args[0], "code", None)
                if code == 2291:
                    error = "The selected house no longer exists."
                else:
                    app.logger.exception("Visitor registration failed")
                    error = "Could not register the visitor."
            except oracledb.DatabaseError:
                app.logger.exception("Visitor registration failed")
                error = "Database error. Visitor was not registered."
    return render_template(
        "visitor_form.html", houses=houses, values=values,
        error=error, csrf_token=session["visitor_csrf_token"],
    )


def _fetch_visitor(visitor_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT VISITOR_NAME, CNIC_NUMBER,
                       VEHICLE_REGISTRATION,
                       TO_CHAR(ENTRY_TIME, 'YYYY-MM-DD"T"HH24:MI'),
                       TO_CHAR(EXIT_TIME, 'YYYY-MM-DD"T"HH24:MI'),
                       PURPOSE_OF_VISIT, HOUSE_ID
                FROM VISITOR
                WHERE VISITOR_ID = :visitor_id
            """, {"visitor_id": visitor_id})
            row = cursor.fetchone()
    if row is None:
        return None
    return {
        "visitor_name": row[0], "cnic_number": row[1] or "",
        "vehicle_registration": row[2] or "",
        "entry_time": row[3] or "",
        "exit_time": row[4] or "",
        "purpose_of_visit": row[5], "house_id": str(row[6]),
    }


@app.route("/visitors/<int:visitor_id>/edit", methods=["GET", "POST"])
@require_access('visitors', 'full')
def edit_visitor(visitor_id):
    values = _fetch_visitor(visitor_id)
    if values is None:
        abort(404)
    houses = _fetch_houses_for_form()
    _ensure_csrf("visitor_csrf_token")
    error = None
    if request.method == "POST":
        _check_csrf("visitor_csrf_token")
        values = _visitor_values()
        error = _validate_visitor(values, houses)
        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            UPDATE VISITOR
                            SET VISITOR_NAME = :name,
                                CNIC_NUMBER = :cnic,
                                VEHICLE_REGISTRATION = :vehicle_reg,
                                ENTRY_TIME = TO_DATE(:entry_time, 'YYYY-MM-DD HH24:MI'),
                                EXIT_TIME = TO_DATE(:exit_time, 'YYYY-MM-DD HH24:MI'),
                                PURPOSE_OF_VISIT = :purpose,
                                HOUSE_ID = :house_id
                            WHERE VISITOR_ID = :visitor_id
                        """, {
                            "name": values["visitor_name"],
                            "cnic": values["cnic_number"].replace("-", "") or None,
                            "vehicle_reg": values["vehicle_registration"] or None,
                            "entry_time": values["entry_time"].replace("T", " "),
                            "exit_time": values["exit_time"].replace("T", " ") or None,
                            "purpose": values["purpose_of_visit"],
                            "house_id": int(values["house_id"]),
                            "visitor_id": visitor_id,
                        })
                        if cursor.rowcount == 0:
                            abort(404)
                    connection.commit()
                flash("Visitor updated successfully!", "success")
                return redirect(url_for("visitors_page"))
            except oracledb.IntegrityError as exc:
                code = getattr(exc.args[0], "code", None)
                if code == 2291:
                    error = "The selected house no longer exists."
                else:
                    app.logger.exception("Visitor update failed")
                    error = "Could not update the visitor."
            except oracledb.DatabaseError:
                app.logger.exception("Visitor update failed")
                error = "Database error. Visitor was not updated."
    return render_template(
        "visitor_edit.html", visitor_id=visitor_id, houses=houses,
        values=values, error=error,
        csrf_token=session["visitor_csrf_token"],
    )


@app.route("/visitors/<int:visitor_id>/delete", methods=["GET", "POST"])
@require_access('visitors', 'full')
def delete_visitor(visitor_id):
    _ensure_csrf("visitor_csrf_token")
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT V.VISITOR_NAME, V.PURPOSE_OF_VISIT,
                       TO_CHAR(V.ENTRY_TIME, 'YYYY-MM-DD HH24:MI'),
                       H.HOUSE_NO, H.BLOCK_NAME
                FROM VISITOR V
                JOIN HOUSE H ON V.HOUSE_ID = H.HOUSE_ID
                WHERE V.VISITOR_ID = :visitor_id
            """, {"visitor_id": visitor_id})
            row = cursor.fetchone()
    if row is None:
        abort(404)
    visitor = {"visitor_name": row[0], "purpose": row[1],
               "entry_time": row[2], "house_no": row[3],
               "block_name": row[4]}
    if request.method == "POST":
        _check_csrf("visitor_csrf_token")
        try:
            with get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("""
                        DELETE FROM VISITOR
                        WHERE VISITOR_ID = :visitor_id
                    """, {"visitor_id": visitor_id})
                    deleted = cursor.rowcount
                    if deleted == 1:
                        connection.commit()
            if deleted == 0:
                abort(404)
            flash("Visitor deleted successfully!", "success")
            return redirect(url_for("visitors_page"))
        except oracledb.DatabaseError:
            app.logger.exception("Visitor deletion failed")
            flash("Database error. Visitor was not deleted.", "danger")
            return redirect(url_for("visitors_page"))
    return render_template(
        "visitor_delete.html", visitor_id=visitor_id,
        visitor=visitor, csrf_token=session["visitor_csrf_token"],
    )


# =========================================
# EMPLOYEE MANAGEMENT
# =========================================

def fetch_employees():
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT EMPLOYEE_ID, EMP_FULL_NAME, JOB_ROLE,
                       SHIFT_TIMING, MONTHLY_SALARY,
                       CONTACT_NUMBER, CNIC_NUMBER,
                       TO_CHAR(HIRE_DATE, 'YYYY-MM-DD'), STATUS
                FROM EMPLOYEE
                ORDER BY EMPLOYEE_ID
            """)
            records = cursor.fetchall()
    return [{
        "employee_id": r[0], "full_name": r[1], "job_role": r[2],
        "shift_timing": r[3], "salary": r[4],
        "contact_number": r[5], "cnic_number": r[6],
        "hire_date": r[7], "status": r[8],
    } for r in records]


@app.route("/employees")
@require_access('employees', 'view')
def employees_page():
    return render_template("employees.html", employees=fetch_employees())


def _employee_values():
    fields = ("full_name", "job_role", "shift_timing",
              "monthly_salary", "contact_number", "cnic_number",
              "hire_date", "status")
    return {f: request.form.get(f, "").strip() for f in fields}


def _validate_employee(values):
    if not _is_valid_name(values["full_name"], 100):
        return "Full name may contain letters, spaces, hyphens and apostrophes only (maximum 100 characters)."
    if not _is_valid_name(values["job_role"], 50):
        return "Job role may contain letters, spaces, hyphens and apostrophes only (maximum 50 characters)."
    if values["shift_timing"] not in {"DAY", "NIGHT"}:
        return "Shift must be DAY or NIGHT."
    if values["contact_number"] and not _is_digits(values["contact_number"], 10, 15):
        return "Contact number must contain digits only (10 to 15 digits)."
    cnic = values["cnic_number"].replace("-", "")
    if not re.fullmatch(r"[0-9]{13}", cnic):
        return "Enter a valid 13-digit CNIC."
    if values["status"] not in {"ACTIVE", "INACTIVE"}:
        return "Choose a valid status."
    try:
        _parse_decimal(values["monthly_salary"])
    except (InvalidOperation, ValueError):
        return "Enter a valid monthly salary of 0 or more."
    if values["hire_date"]:
        try:
            if _parse_date(values["hire_date"]) > date.today():
                return "Hire date cannot be in the future."
        except ValueError:
            return "Enter a valid hire date in YYYY-MM-DD format."
    return None


@app.route("/employees/new", methods=["GET", "POST"])
@require_access('employees', 'full')
def register_employee():
    _ensure_csrf("employee_csrf_token")
    values = _employee_values()
    if request.method == "GET":
        values["hire_date"] = date.today().isoformat()
        values["status"] = "ACTIVE"
        values["shift_timing"] = "DAY"
    error = None
    if request.method == "POST":
        _check_csrf("employee_csrf_token")
        error = _validate_employee(values)
        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            INSERT INTO EMPLOYEE (
                                EMPLOYEE_ID, EMP_FULL_NAME, JOB_ROLE,
                                SHIFT_TIMING, MONTHLY_SALARY,
                                CONTACT_NUMBER, CNIC_NUMBER,
                                HIRE_DATE, STATUS
                            ) VALUES (
                                SEQ_EMPLOYEE_ID.NEXTVAL, :name, :role,
                                :shift, :salary, :contact, :cnic,
                                TO_DATE(:hire_date, 'YYYY-MM-DD'), :status
                            )
                        """, {
                            "name": values["full_name"],
                            "role": values["job_role"],
                            "shift": values["shift_timing"],
                            "salary": Decimal(values["monthly_salary"]),
                            "contact": values["contact_number"] or None,
                            "cnic": values["cnic_number"].replace("-", ""),
                            "hire_date": values["hire_date"] or date.today().isoformat(),
                            "status": values["status"],
                        })
                    connection.commit()
                flash("Employee registered successfully!", "success")
                return redirect(url_for("employees_page"))
            except oracledb.IntegrityError as exc:
                code = getattr(exc.args[0], "code", None)
                if code == 1:
                    error = ("An employee with this CNIC already "
                             "exists. Check the CNIC.")
                else:
                    app.logger.exception("Employee registration failed")
                    error = "Could not register the employee."
            except oracledb.DatabaseError:
                app.logger.exception("Employee registration failed")
                error = "Database error. Employee was not registered."
    return render_template(
        "employee_form.html", values=values, error=error,
        csrf_token=session["employee_csrf_token"],
    )


def _fetch_employee(employee_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT EMP_FULL_NAME, JOB_ROLE, SHIFT_TIMING,
                       MONTHLY_SALARY, CONTACT_NUMBER, CNIC_NUMBER,
                       TO_CHAR(HIRE_DATE, 'YYYY-MM-DD'), STATUS
                FROM EMPLOYEE
                WHERE EMPLOYEE_ID = :employee_id
            """, {"employee_id": employee_id})
            row = cursor.fetchone()
    if row is None:
        return None
    return {
        "full_name": row[0], "job_role": row[1],
        "shift_timing": row[2] or "",
        "monthly_salary": str(row[3]),
        "contact_number": row[4] or "",
        "cnic_number": row[5], "hire_date": row[6] or "",
        "status": row[7],
    }


@app.route("/employees/<int:employee_id>/edit", methods=["GET", "POST"])
@require_access('employees', 'full')
def edit_employee(employee_id):
    values = _fetch_employee(employee_id)
    if values is None:
        abort(404)
    _ensure_csrf("employee_csrf_token")
    error = None
    if request.method == "POST":
        _check_csrf("employee_csrf_token")
        values = _employee_values()
        error = _validate_employee(values)
        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            UPDATE EMPLOYEE
                            SET EMP_FULL_NAME = :name, JOB_ROLE = :role,
                                SHIFT_TIMING = :shift,
                                MONTHLY_SALARY = :salary,
                                CONTACT_NUMBER = :contact,
                                CNIC_NUMBER = :cnic,
                                HIRE_DATE = TO_DATE(:hire_date, 'YYYY-MM-DD'),
                                STATUS = :status
                            WHERE EMPLOYEE_ID = :employee_id
                        """, {
                            "name": values["full_name"],
                            "role": values["job_role"],
                            "shift": values["shift_timing"],
                            "salary": Decimal(values["monthly_salary"]),
                            "contact": values["contact_number"] or None,
                            "cnic": values["cnic_number"].replace("-", ""),
                            "hire_date": values["hire_date"] or date.today().isoformat(),
                            "status": values["status"],
                            "employee_id": employee_id,
                        })
                        if cursor.rowcount == 0:
                            abort(404)
                    connection.commit()
                flash("Employee updated successfully!", "success")
                return redirect(url_for("employees_page"))
            except oracledb.IntegrityError as exc:
                code = getattr(exc.args[0], "code", None)
                if code == 1:
                    error = ("An employee with this CNIC already "
                             "exists. Check the CNIC.")
                else:
                    app.logger.exception("Employee update failed")
                    error = "Could not update the employee."
            except oracledb.DatabaseError:
                app.logger.exception("Employee update failed")
                error = "Database error. Employee was not updated."
    return render_template(
        "employee_edit.html", employee_id=employee_id,
        values=values, error=error,
        csrf_token=session["employee_csrf_token"],
    )


@app.route("/employees/<int:employee_id>/delete", methods=["GET", "POST"])
@require_access('employees', 'full')
def delete_employee(employee_id):
    _ensure_csrf("employee_csrf_token")
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT EMP_FULL_NAME, JOB_ROLE, STATUS
                FROM EMPLOYEE
                WHERE EMPLOYEE_ID = :employee_id
            """, {"employee_id": employee_id})
            row = cursor.fetchone()
            if row is None:
                abort(404)
            cursor.execute("""
                SELECT COUNT(*) FROM MAINTENANCE_BILL
                WHERE EMPLOYEE_ID = :employee_id
            """, {"employee_id": employee_id})
            bill_count = cursor.fetchone()[0]
            cursor.execute("""
                SELECT COUNT(*) FROM COMPLAINT_ASSIGNMENT
                WHERE EMPLOYEE_ID = :employee_id
            """, {"employee_id": employee_id})
            assignment_count = cursor.fetchone()[0]
    employee = {"full_name": row[0], "job_role": row[1], "status": row[2]}
    has_dependencies = bill_count > 0 or assignment_count > 0
    if request.method == "POST":
        _check_csrf("employee_csrf_token")
        if has_dependencies:
            flash("Cannot delete this employee because related "
                  "bills or complaint assignments exist.", "warning")
            return redirect(url_for("employees_page"))
        try:
            with get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("""
                        DELETE FROM EMPLOYEE
                        WHERE EMPLOYEE_ID = :employee_id
                    """, {"employee_id": employee_id})
                    deleted = cursor.rowcount
                    if deleted == 1:
                        connection.commit()
            if deleted == 0:
                abort(404)
            flash("Employee deleted successfully!", "success")
            return redirect(url_for("employees_page"))
        except oracledb.DatabaseError as exc:
            code = getattr(exc.args[0], "code", None)
            if code == 2292:
                flash("Deletion blocked: related records exist.", "warning")
            else:
                app.logger.exception("Employee deletion failed")
                flash("Database error. Employee was not deleted.", "danger")
            return redirect(url_for("employees_page"))
    return render_template(
        "employee_delete.html", employee_id=employee_id,
        employee=employee, bill_count=bill_count,
        assignment_count=assignment_count,
        has_dependencies=has_dependencies,
        csrf_token=session["employee_csrf_token"],
    )


# =========================================
# FACILITY MANAGEMENT
# =========================================

def fetch_facilities():
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT FACILITY_ID, FACILITY_NAME, LOCATION_BLOCK,
                       MAX_CAPACITY, OPERATIONAL_HOURS, BOOKING_FEE,
                       OPERATIONAL_STATUS
                FROM FACILITY
                ORDER BY FACILITY_ID
            """)
            records = cursor.fetchall()
    return [{
        "facility_id": r[0], "facility_name": r[1],
        "location_block": r[2], "max_capacity": r[3],
        "operational_hours": r[4], "booking_fee": r[5],
        "status": r[6],
    } for r in records]


@app.route("/facilities")
@require_access('facilities', 'view')
def facilities_page():
    return render_template("facilities.html", facilities=fetch_facilities())


TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")  # 00:00 to 23:59


def _split_hours(text):
    """Turn '00:00-23:00' into ('00:00', '23:00'). Old-style text gives blanks."""
    m = re.fullmatch(r"(\d{2}:\d{2})-(\d{2}:\d{2})", text or "")
    return (m.group(1), m.group(2)) if m else ("", "")


def _facility_values():
    fields = ["facility_name", "location_block", "max_capacity",
              "booking_fee", "status",
              "opening_time", "closing_time"]
    values = {f: request.form.get(f, "").strip() for f in fields}
    if values["opening_time"] and values["closing_time"]:
        values["operational_hours"] = (
            f"{values['opening_time']}-{values['closing_time']}"
        )
    else:
        values["operational_hours"] = ""
    return values


def _validate_facility(values):
    if not _is_valid_name(values["facility_name"], 100):
        return "Facility name may contain letters, spaces, hyphens and apostrophes only (maximum 100 characters)."
    if not values["location_block"] or len(values["location_block"]) > 50:
        return "Location block is required (maximum 50 characters)."
    if not values["max_capacity"].isdigit() or int(values["max_capacity"]) <= 0:
        return "Maximum capacity must be a whole number above 0."

    for label, key in (("Opening time", "opening_time"),
                       ("Closing time", "closing_time")):
        if not TIME_RE.match(values[key]):
            return f"{label} must be a valid time between 00:00 and 23:59."
    if values["opening_time"] == values["closing_time"]:
        return "Opening and closing time cannot be the same."
    try:
        _parse_decimal(values["booking_fee"])
    except (InvalidOperation, ValueError):
        return "Enter a valid booking fee of 0 or more."
    if values["status"] not in ("ACTIVE", "INACTIVE"):
        return "Choose a valid operational status."
    return None


@app.route("/facilities/new", methods=["GET", "POST"])
@require_access('facilities', 'full')
def register_facility():
    _ensure_csrf("facility_csrf_token")
    values = _facility_values()
    if request.method == "GET":
        values["status"] = "ACTIVE"
        values["booking_fee"] = "0"
    error = None
    if request.method == "POST":
        _check_csrf("facility_csrf_token")
        error = _validate_facility(values)
        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            INSERT INTO FACILITY (
                                FACILITY_ID, FACILITY_NAME,
                                LOCATION_BLOCK, MAX_CAPACITY,
                                OPERATIONAL_HOURS, BOOKING_FEE,
                                OPERATIONAL_STATUS
                            ) VALUES (
                                SEQ_FACILITY_ID.NEXTVAL, :name, :block,
                                :capacity, :hours, :fee, :status
                            )
                        """, {
                            "name": values["facility_name"],
                            "block": values["location_block"],
                            "capacity": int(values["max_capacity"]),
                            "hours": values["operational_hours"] or None,
                            "fee": Decimal(values["booking_fee"]),
                            "status": values["status"],
                        })
                    connection.commit()
                flash("Facility registered successfully!", "success")
                return redirect(url_for("facilities_page"))
            except oracledb.DatabaseError:
                app.logger.exception("Facility registration failed")
                error = "Database error. Facility was not registered."
    return render_template(
        "facility_form.html", values=values, error=error,
        csrf_token=session["facility_csrf_token"],
    )


def _fetch_facility(facility_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT FACILITY_NAME, LOCATION_BLOCK, MAX_CAPACITY,
                       OPERATIONAL_HOURS, BOOKING_FEE,
                       OPERATIONAL_STATUS
                FROM FACILITY
                WHERE FACILITY_ID = :facility_id
            """, {"facility_id": facility_id})
            row = cursor.fetchone()
    if row is None:
        return None
    opening, closing = _split_hours(row[3])
    return {
        "facility_name": row[0], "location_block": row[1],
        "max_capacity": str(row[2]),
        "operational_hours": row[3] or "",
        "opening_time": opening,
        "closing_time": closing,
        "booking_fee": str(row[4]),
        "status": row[5],
    }


@app.route("/facilities/<int:facility_id>/edit", methods=["GET", "POST"])
@require_access('facilities', 'full')
def edit_facility(facility_id):
    values = _fetch_facility(facility_id)
    if values is None:
        abort(404)
    _ensure_csrf("facility_csrf_token")
    error = None
    if request.method == "POST":
        _check_csrf("facility_csrf_token")
        values = _facility_values()
        error = _validate_facility(values)
        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            UPDATE FACILITY
                            SET FACILITY_NAME = :name,
                                LOCATION_BLOCK = :block,
                                MAX_CAPACITY = :capacity,
                                OPERATIONAL_HOURS = :hours,
                                BOOKING_FEE = :fee,
                                OPERATIONAL_STATUS = :status
                            WHERE FACILITY_ID = :facility_id
                        """, {
                            "name": values["facility_name"],
                            "block": values["location_block"],
                            "capacity": int(values["max_capacity"]),
                            "hours": values["operational_hours"] or None,
                            "fee": Decimal(values["booking_fee"]),
                            "status": values["status"],
                            "facility_id": facility_id,
                        })
                        if cursor.rowcount == 0:
                            abort(404)
                    connection.commit()
                flash("Facility updated successfully!", "success")
                return redirect(url_for("facilities_page"))
            except oracledb.DatabaseError:
                app.logger.exception("Facility update failed")
                error = "Database error. Facility was not updated."
    return render_template(
        "facility_edit.html", facility_id=facility_id,
        values=values, error=error,
        csrf_token=session["facility_csrf_token"],
    )


@app.route("/facilities/<int:facility_id>/delete", methods=["GET", "POST"])
@require_access('facilities', 'full')
def delete_facility(facility_id):
    _ensure_csrf("facility_csrf_token")
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT FACILITY_NAME, LOCATION_BLOCK, OPERATIONAL_STATUS
                FROM FACILITY
                WHERE FACILITY_ID = :facility_id
            """, {"facility_id": facility_id})
            row = cursor.fetchone()
            if row is None:
                abort(404)
            cursor.execute("""
                SELECT COUNT(*) FROM BOOKING
                WHERE FACILITY_ID = :facility_id
            """, {"facility_id": facility_id})
            booking_count = cursor.fetchone()[0]
    facility = {"facility_name": row[0], "location_block": row[1],
                "status": row[2]}
    has_dependencies = booking_count > 0
    if request.method == "POST":
        _check_csrf("facility_csrf_token")
        if has_dependencies:
            flash("Cannot delete this facility because booking "
                  "records exist.", "warning")
            return redirect(url_for("facilities_page"))
        try:
            with get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("""
                        DELETE FROM FACILITY
                        WHERE FACILITY_ID = :facility_id
                    """, {"facility_id": facility_id})
                    deleted = cursor.rowcount
                    if deleted == 1:
                        connection.commit()
            if deleted == 0:
                abort(404)
            flash("Facility deleted successfully!", "success")
            return redirect(url_for("facilities_page"))
        except oracledb.DatabaseError as exc:
            code = getattr(exc.args[0], "code", None)
            if code == 2292:
                flash("Deletion blocked: related records exist.", "warning")
            else:
                app.logger.exception("Facility deletion failed")
                flash("Database error. Facility was not deleted.", "danger")
            return redirect(url_for("facilities_page"))
    return render_template(
        "facility_delete.html", facility_id=facility_id,
        facility=facility, booking_count=booking_count,
        has_dependencies=has_dependencies,
        csrf_token=session["facility_csrf_token"],
    )

# =========================================
# EXPENSE MANAGEMENT
# =========================================

def fetch_expenses():
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT EXPENSE_ID,
                       TO_CHAR(EXPENSE_DATE, 'YYYY-MM-DD'),
                       CATEGORY, DESCRIPTION, AMOUNT
                FROM EXPENSE
                ORDER BY EXPENSE_DATE DESC, EXPENSE_ID DESC
            """)
            records = cursor.fetchall()
    return [{
        "expense_id": r[0], "expense_date": r[1],
        "category": r[2], "description": r[3], "amount": r[4],
    } for r in records]


@app.route("/expenses")
@require_access('expenses', 'view')
def expenses_page():
    _ensure_csrf("expense_csrf_token")
    return render_template("expenses.html", expenses=fetch_expenses(),
                           csrf_token=session["expense_csrf_token"])


def _expense_values():
    fields = ("expense_date", "category", "description", "amount")
    return {f: request.form.get(f, "").strip() for f in fields}


def _validate_expense(values):
    try:
        expense_date = _parse_date(values["expense_date"])
    except ValueError:
        return "Enter a valid expense date in YYYY-MM-DD format.", None
    if not _is_valid_name(values["category"], 50):
        return ("Category may contain letters, spaces, hyphens and "
                "apostrophes only (maximum 50 characters)."), None
    if not values["description"] or len(values["description"]) > 500:
        return "Description is required (maximum 500 characters).", None
    try:
        amount = _parse_decimal(values["amount"])
    except (InvalidOperation, ValueError):
        return "Enter a valid amount of 0 or more.", None
    if amount <= 0:
        return "Amount must be more than 0.", None
    return None, expense_date


@app.route("/expenses/new", methods=["GET", "POST"])
@require_access('expenses', 'full')
def register_expense():
    _ensure_csrf("expense_csrf_token")
    values = _expense_values()
    if request.method == "GET":
        values["expense_date"] = date.today().isoformat()
    error = None
    if request.method == "POST":
        _check_csrf("expense_csrf_token")
        error, expense_date = _validate_expense(values)
        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            INSERT INTO EXPENSE (
                                EXPENSE_ID, EXPENSE_DATE,
                                CATEGORY, DESCRIPTION, AMOUNT
                            ) VALUES (
                                SEQ_EXPENSE_ID.NEXTVAL,
                                TO_DATE(:expense_date, 'YYYY-MM-DD'),
                                :category, :description, :amount
                            )
                        """, {
                            "expense_date": expense_date.isoformat(),
                            "category": values["category"],
                            "description": values["description"],
                            "amount": Decimal(values["amount"]),
                        })
                    connection.commit()
                flash("Expense recorded successfully!", "success")
                return redirect(url_for("expenses_page"))
            except oracledb.DatabaseError:
                app.logger.exception("Expense creation failed")
                error = "Database error. Expense was not recorded."
    return render_template(
        "expense_form.html", values=values, error=error,
        csrf_token=session["expense_csrf_token"],
    )


def _fetch_expense(expense_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT TO_CHAR(EXPENSE_DATE, 'YYYY-MM-DD'),
                       CATEGORY, DESCRIPTION, AMOUNT
                FROM EXPENSE
                WHERE EXPENSE_ID = :expense_id
            """, {"expense_id": expense_id})
            row = cursor.fetchone()
    if row is None:
        return None
    return {
        "expense_date": row[0], "category": row[1],
        "description": row[2], "amount": str(row[3]),
    }


@app.route("/expenses/<int:expense_id>/edit", methods=["GET", "POST"])
@require_access('expenses', 'full')
def edit_expense(expense_id):
    values = _fetch_expense(expense_id)
    if values is None:
        abort(404)
    _ensure_csrf("expense_csrf_token")
    error = None
    if request.method == "POST":
        _check_csrf("expense_csrf_token")
        values = _expense_values()
        error, expense_date = _validate_expense(values)
        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            UPDATE EXPENSE
                            SET EXPENSE_DATE = TO_DATE(:expense_date, 'YYYY-MM-DD'),
                                CATEGORY = :category,
                                DESCRIPTION = :description,
                                AMOUNT = :amount
                            WHERE EXPENSE_ID = :expense_id
                        """, {
                            "expense_date": expense_date.isoformat(),
                            "category": values["category"],
                            "description": values["description"],
                            "amount": Decimal(values["amount"]),
                            "expense_id": expense_id,
                        })
                        if cursor.rowcount == 0:
                            abort(404)
                    connection.commit()
                flash("Expense updated successfully!", "success")
                return redirect(url_for("expenses_page"))
            except oracledb.DatabaseError:
                app.logger.exception("Expense update failed")
                error = "Database error. Expense was not updated."
    return render_template(
        "expense_edit.html", expense_id=expense_id,
        values=values, error=error,
        csrf_token=session["expense_csrf_token"],
    )


@app.route("/expenses/<int:expense_id>/delete", methods=["GET", "POST"])
@require_access('expenses', 'full')
def delete_expense(expense_id):
    _ensure_csrf("expense_csrf_token")
    values = _fetch_expense(expense_id)
    if values is None:
        abort(404)
    if request.method == "POST":
        _check_csrf("expense_csrf_token")
        try:
            with get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("""
                        DELETE FROM EXPENSE
                        WHERE EXPENSE_ID = :expense_id
                    """, {"expense_id": expense_id})
                    deleted = cursor.rowcount
                    if deleted == 1:
                        connection.commit()
            if deleted == 0:
                abort(404)
            flash("Expense deleted successfully!", "success")
            return redirect(url_for("expenses_page"))
        except oracledb.DatabaseError:
            app.logger.exception("Expense deletion failed")
            flash("Database error. Expense was not deleted.", "danger")
            return redirect(url_for("expenses_page"))
    return render_template(
        "expense_delete.html", expense_id=expense_id,
        expense=values, csrf_token=session["expense_csrf_token"],
    )


# =========================================
# MAINTENANCE BILL MANAGEMENT
# =========================================

def fetch_bills():
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT B.BILL_ID,
                       TO_CHAR(B.BILLING_MONTH, 'YYYY-MM'),
                       B.TOTAL_AMOUNT,
                       TO_CHAR(B.DUE_DATE, 'YYYY-MM-DD'),
                       B.PAYMENT_STATUS,
                       TO_CHAR(B.PAYMENT_DATE, 'YYYY-MM-DD'),
                       B.PAYMENT_METHOD,
                       H.HOUSE_NO, H.STREET_NUMBER, H.BLOCK_NAME,
                       E.EMP_FULL_NAME
                FROM MAINTENANCE_BILL B
                JOIN HOUSE H ON B.HOUSE_ID = H.HOUSE_ID
                JOIN EMPLOYEE E ON B.EMPLOYEE_ID = E.EMPLOYEE_ID
                ORDER BY B.BILLING_MONTH DESC, B.BILL_ID DESC
            """)
            records = cursor.fetchall()
    return [{
        "bill_id": r[0], "billing_month": r[1],
        "total_amount": r[2], "due_date": r[3],
        "payment_status": r[4], "payment_date": r[5],
        "payment_method": r[6], "house_no": r[7],
        "street_number": r[8], "block_name": r[9],
        "employee_name": r[10],
    } for r in records]


@app.route("/bills")
@require_access('bills', 'view')
def bills_page():
    _ensure_csrf("bill_csrf_token")
    return render_template("bills.html", bills=fetch_bills(),
                           employees=_fetch_employees_for_form(),
                           current_month=date.today().strftime("%Y-%m"),
                           fees=get_fees_per_marla(),
                           csrf_token=session["bill_csrf_token"])


def _fetch_employees_for_form():
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT EMPLOYEE_ID, EMP_FULL_NAME, JOB_ROLE
                FROM EMPLOYEE
                WHERE UPPER(JOB_ROLE) = 'ADMIN'
                ORDER BY EMP_FULL_NAME
            """)
            return [{"id": row[0], "name": row[1], "role": row[2]}
                    for row in cursor.fetchall()]


def _bill_values():
    fields = ("billing_month", "total_amount", "due_date",
              "payment_status", "payment_date", "payment_method",
              "house_id", "employee_id")
    return {f: request.form.get(f, "").strip() for f in fields}


def _house_size_and_status(house_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT SIZE_IN_MARLA, CONSTRUCTION_STATUS FROM HOUSE WHERE HOUSE_ID = :house_id",
                {"house_id": int(house_id)},
            )
            row = cursor.fetchone()
    if row is None:
        return None, None
    return Decimal(str(row[0])), (row[1] or "HOUSE")


def _calculate_bill_amount(house_id):
    size, status = _house_size_and_status(house_id)
    if size is None:
        return None
    fees = get_fees_per_marla()
    rate = fees["plot"] if status == "PLOT" else fees["house"]
    return (size * rate).quantize(Decimal("0.01"))

LATE_FINE_PER_DAY = Decimal("50.00")

def _apply_late_fine(base_amount, due_date_obj, payment_status, payment_date_str):
    """Add 50 PKR/day fine if status is PAID and payment_date is after due_date."""
    if payment_status == "PAID" and payment_date_str:
        pay_date = _parse_date(payment_date_str)
        if pay_date > due_date_obj:
            late_days = (pay_date - due_date_obj).days
            fine = (Decimal(late_days) * LATE_FINE_PER_DAY).quantize(Decimal("0.01"))
            return (base_amount + fine).quantize(Decimal("0.01")), late_days, fine
    return base_amount, 0, Decimal("0.00")

def _bill_due_date(billing_month):
    # Due on the 15th of the billing month.
    return billing_month + timedelta(days=14)


def _validate_bill(values, houses, employees):
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", values["billing_month"]):
            raise ValueError
        billing_month = date(
            int(values["billing_month"][:4]),
            int(values["billing_month"][5:7]), 1)
    except ValueError:
        return "Enter a valid billing month in YYYY-MM format.", None
    # Amount and due date are automatic (see _calculate_bill_amount /
    # _bill_due_date): current fee per marla, due on the 15th. Any
    # submitted total_amount / due_date is ignored.
    if values["payment_status"] not in {"UNPAID", "PAID"}:
        return "Choose a valid payment status.", None
    if values["payment_status"] == "UNPAID":
        if values["payment_date"] or values["payment_method"]:
            return ("Clear the payment date and method for an "
                    "unpaid bill.", None)
    else:
        if not values["payment_date"] or not values["payment_method"]:
            return ("Payment date and payment method are both "
                    "required for a paid bill.", None)
        if values["payment_method"] not in {
            "CASH", "BANK_TRANSFER", "CARD", "ONLINE"
        }:
            return "Choose a valid payment method.", None
        try:
            payment_date = _parse_date(values["payment_date"])
        except ValueError:
            return "Enter a valid payment date in YYYY-MM-DD format.", None
        if payment_date < billing_month:
            return "Payment date cannot be before the billing month.", None
    if values["house_id"] not in {str(h["id"]) for h in houses}:
        return "Choose a registered house.", None
    if values["employee_id"] not in {str(e["id"]) for e in employees}:
        return "Choose a registered employee.", None
    return None, billing_month


@app.route("/bills/new", methods=["GET", "POST"])
@require_access('bills', 'full')
def register_bill():
    houses = _fetch_houses_for_form()
    employees = _fetch_employees_for_form()
    _ensure_csrf("bill_csrf_token")
    values = _bill_values()
    if request.method == "GET":
        values["billing_month"] = date.today().strftime("%Y-%m")
        values["due_date"] = (date.today() + timedelta(days=15)).isoformat()
        values["payment_status"] = "UNPAID"
    error = None
    if request.method == "POST":
        _check_csrf("bill_csrf_token")
        error, billing_month = _validate_bill(values, houses, employees)
        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            SELECT COUNT(*) FROM MAINTENANCE_BILL
                            WHERE HOUSE_ID = :house_id
                            AND BILLING_MONTH = TO_DATE(:month, 'YYYY-MM-DD')
                        """, {"house_id": int(values["house_id"]),
                            "month": billing_month.isoformat()})
                        if cursor.fetchone()[0]:
                            error = ("A bill already exists for this "
                                    "house and billing month.")
                        amount = _calculate_bill_amount(values["house_id"]) if error is None else None
                        if error is None and amount is None:
                            error = "The selected house no longer exists."
                        late_days = 0
                        fine = Decimal("0.00")
                        if error is None:
                            due_date = _bill_due_date(billing_month)
                            amount, late_days, fine = _apply_late_fine(
                                amount,
                                due_date,
                                values["payment_status"],
                                values["payment_date"],
                            )
                            cursor.execute("""
                                        INSERT INTO MAINTENANCE_BILL (
                                            BILL_ID, BILLING_MONTH, TOTAL_AMOUNT,
                                            DUE_DATE, PAYMENT_STATUS, PAYMENT_DATE,
                                            PAYMENT_METHOD, HOUSE_ID, EMPLOYEE_ID
                                        ) VALUES (
                                            SEQ_MAINTENANCE_BILL_ID.NEXTVAL,
                                            TO_DATE(:month, 'YYYY-MM-DD'),
                                            :amount, TO_DATE(:due, 'YYYY-MM-DD'),
                                            :status,
                                            TO_DATE(:pay_date, 'YYYY-MM-DD'),
                                            :method, :house_id, :employee_id
                                        )
                                    """, {
                                        "month": billing_month.isoformat(),
                                        "amount": amount,
                                        "due": due_date.isoformat(),
                                        "status": values["payment_status"],
                                        "pay_date": values["payment_date"] or None,
                                        "method": values["payment_method"] or None,
                                        "house_id": int(values["house_id"]),
                                        "employee_id": int(values["employee_id"]),
                                    })
                            connection.commit()
                if error is None:
                    if late_days > 0:
                        flash(
                 "Maintenance bill created! Includes %s PKR late fine (%s day(s) late). Total: %s PKR."
                 % (fine, late_days, amount),
                 "success",
             )
                    else:
                        flash("Maintenance bill created successfully! Amount: %s PKR." % amount, "success")
                    return redirect(url_for("bills_page"))
            except oracledb.IntegrityError as exc:
                code = getattr(exc.args[0], "code", None)
                if code == 1:
                    error = ("A bill already exists for this house "
                             "and billing month.")
                elif code == 2291:
                    error = "The selected house or employee no longer exists."
                else:
                    app.logger.exception("Bill creation failed")
                    error = "Could not create the bill."
            except oracledb.DatabaseError:
                app.logger.exception("Bill creation failed")
                error = "Database error. Bill was not created."
    return render_template(
        "bill_form.html", houses=houses, employees=employees,
        values=values, error=error, fees=get_fees_per_marla(),
        csrf_token=session["bill_csrf_token"],
    )


@app.route("/bills/generate", methods=["POST"])
@require_access('bills', 'full')
def generate_bills():
    _check_csrf("bill_csrf_token")
    month_text = request.form.get("billing_month", "").strip()
    employee_id = request.form.get("employee_id", "").strip()
    print(">>> GENERATE FORM:", repr(month_text), repr(employee_id))
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", month_text):
            raise ValueError
        billing_month = date(int(month_text[:4]), int(month_text[5:7]), 1)
    except ValueError:
        flash("Enter a valid billing month in YYYY-MM format.", "danger")
        return redirect(url_for("bills_page"))
    if not employee_id.isdigit():
        flash("Choose the employee who issues the bills.", "danger")
        return redirect(url_for("bills_page"))
    due_date = _bill_due_date(billing_month)
    generated = 0
    skipped = 0
    try:
        with get_connection() as connection:
         with connection.cursor() as cursor:
             fees = get_fees_per_marla()
             cursor.execute(
                 "SELECT HOUSE_ID, SIZE_IN_MARLA, CONSTRUCTION_STATUS FROM HOUSE ORDER BY HOUSE_ID"
             )
             houses = cursor.fetchall()
             print(">>> HOUSES FETCHED:", len(houses))
             for house_id, size, status in houses:
                 cursor.execute("""
                     SELECT COUNT(*) FROM MAINTENANCE_BILL
                     WHERE HOUSE_ID = :house_id
                       AND BILLING_MONTH = TO_DATE(:month, 'YYYY-MM-DD')
                 """, {"house_id": house_id, "month": billing_month.isoformat()})
                 if cursor.fetchone()[0]:
                        skipped += 1
                        continue
                 rate = fees["plot"] if status == "PLOT" else fees["house"]
                 amount = (Decimal(str(size)) * rate).quantize(Decimal("0.01"))
                 cursor.execute("""
                        INSERT INTO MAINTENANCE_BILL (
                            BILL_ID, BILLING_MONTH, TOTAL_AMOUNT,
                            DUE_DATE, PAYMENT_STATUS, HOUSE_ID, EMPLOYEE_ID
                        ) VALUES (
                            SEQ_MAINTENANCE_BILL_ID.NEXTVAL,
                            TO_DATE(:month, 'YYYY-MM-DD'),
                            :amount, TO_DATE(:due, 'YYYY-MM-DD'),
                            'UNPAID', :house_id, :employee_id
                        )
                    """, {"month": billing_month.isoformat(), "amount": amount,
                          "due": due_date.isoformat(), "house_id": house_id,
                          "employee_id": int(employee_id)})
                 generated += 1
                 connection.commit()
        flash("Generated %d bill(s) for %s, %d house(s) already had a bill."
              % (generated, month_text, skipped), "success")
    except oracledb.DatabaseError:
        app.logger.exception("Bill generation failed")
        flash("Database error. Bills were not generated.", "danger")
    return redirect(url_for("bills_page"))


def _fetch_bill(bill_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT TO_CHAR(BILLING_MONTH, 'YYYY-MM'),
                       TOTAL_AMOUNT,
                       TO_CHAR(DUE_DATE, 'YYYY-MM-DD'),
                       PAYMENT_STATUS,
                       TO_CHAR(PAYMENT_DATE, 'YYYY-MM-DD'),
                       PAYMENT_METHOD, HOUSE_ID, EMPLOYEE_ID
                FROM MAINTENANCE_BILL
                WHERE BILL_ID = :bill_id
            """, {"bill_id": bill_id})
            row = cursor.fetchone()
    if row is None:
        return None
    return {
        "billing_month": row[0], "total_amount": str(row[1]),
        "due_date": row[2], "payment_status": row[3],
        "payment_date": row[4] or "",
        "payment_method": row[5] or "",
        "house_id": str(row[6]), "employee_id": str(row[7]),
    }


@app.route("/bills/<int:bill_id>/edit", methods=["GET", "POST"])
@require_access('bills', 'full')
def edit_bill(bill_id):
    values = _fetch_bill(bill_id)
    if values is None:
        abort(404)
    houses = _fetch_houses_for_form()
    employees = _fetch_employees_for_form()
    _ensure_csrf("bill_csrf_token")
    error = None
    if request.method == "POST":
        _check_csrf("bill_csrf_token")
        values = _bill_values()
        error, billing_month = _validate_bill(values, houses, employees)
        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            SELECT COUNT(*) FROM MAINTENANCE_BILL
                            WHERE HOUSE_ID = :house_id
                              AND BILLING_MONTH = TO_DATE(:month, 'YYYY-MM-DD')
                              AND BILL_ID != :bill_id
                        """, {"house_id": int(values["house_id"]),
                              "month": billing_month.isoformat(),
                              "bill_id": bill_id})
                        if cursor.fetchone()[0]:
                            error = ("A bill already exists for this "
                                     "house and billing month.")
                        amount = _calculate_bill_amount(values["house_id"]) if error is None else None
                        if error is None and amount is None:
                            error = "The selected house no longer exists."
                            late_days = 0
                            fine = Decimal("0.00")
                        if error is None:
                            due_date = _bill_due_date(billing_month)
                            amount, late_days, fine = _apply_late_fine(
                            amount,
                            due_date,
                            values["payment_status"],
                            values["payment_date"],
                            )
                            cursor.execute("""
                                UPDATE MAINTENANCE_BILL
                                SET BILLING_MONTH = TO_DATE(:month, 'YYYY-MM-DD'),
                                    TOTAL_AMOUNT = :amount,
                                    DUE_DATE = TO_DATE(:due, 'YYYY-MM-DD'),
                                    PAYMENT_STATUS = :status,
                                    PAYMENT_DATE = TO_DATE(:pay_date, 'YYYY-MM-DD'),
                                    PAYMENT_METHOD = :method,
                                    HOUSE_ID = :house_id,
                                    EMPLOYEE_ID = :employee_id
                                WHERE BILL_ID = :bill_id
                            """, {
                                "month": billing_month.isoformat(),
                                "amount": amount,
                                "due": due_date.isoformat(),
                                "status": values["payment_status"],
                                "pay_date": values["payment_date"] or None,
                                "method": values["payment_method"] or None,
                                "house_id": int(values["house_id"]),
                                "employee_id": int(values["employee_id"]),
                                "bill_id": bill_id,
                            })
                            if cursor.rowcount == 0:
                                abort(404)
                        connection.commit()
                    if error is None:
                        if late_days > 0:
                            flash(
                                "Maintenance bill updated! Includes %s PKR late fine (%s day(s) late). Total: %s PKR."
                                % (fine, late_days, amount),
                                "success",
                        )
                    else:
                        flash("Maintenance bill updated successfully!", "success")
                    return redirect(url_for("bills_page"))
            except oracledb.IntegrityError as exc:
                code = getattr(exc.args[0], "code", None)
                if code == 1:
                    error = ("A bill already exists for this house "
                             "and billing month.")
                elif code == 2291:
                    error = "The selected house or employee no longer exists."
                else:
                    app.logger.exception("Bill update failed")
                    error = "Could not update the bill."
            except oracledb.DatabaseError:
                app.logger.exception("Bill update failed")
                error = "Database error. Bill was not updated."
    return render_template(
        "bill_edit.html", bill_id=bill_id, houses=houses,
        employees=employees, values=values, error=error,
        fees=get_fees_per_marla(),
        csrf_token=session["bill_csrf_token"],
    )


@app.route("/bills/<int:bill_id>/delete", methods=["GET", "POST"])
@require_access('bills', 'full')
def delete_bill(bill_id):
    _ensure_csrf("bill_csrf_token")
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT TO_CHAR(B.BILLING_MONTH, 'YYYY-MM'),
                       B.TOTAL_AMOUNT, B.PAYMENT_STATUS,
                       H.HOUSE_NO, H.BLOCK_NAME
                FROM MAINTENANCE_BILL B
                JOIN HOUSE H ON B.HOUSE_ID = H.HOUSE_ID
                WHERE B.BILL_ID = :bill_id
            """, {"bill_id": bill_id})
            row = cursor.fetchone()
    if row is None:
        abort(404)
    bill = {"billing_month": row[0], "total_amount": row[1],
            "payment_status": row[2], "house_no": row[3],
            "block_name": row[4]}
    if request.method == "POST":
        _check_csrf("bill_csrf_token")
        try:
            with get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("""
                        DELETE FROM MAINTENANCE_BILL
                        WHERE BILL_ID = :bill_id
                    """, {"bill_id": bill_id})
                    deleted = cursor.rowcount
                    if deleted == 1:
                        connection.commit()
            if deleted == 0:
                abort(404)
            flash("Maintenance bill deleted successfully!", "success")
            return redirect(url_for("bills_page"))
        except oracledb.DatabaseError:
            app.logger.exception("Bill deletion failed")
            flash("Database error. Bill was not deleted.", "danger")
            return redirect(url_for("bills_page"))
    return render_template(
        "bill_delete.html", bill_id=bill_id, bill=bill,
        csrf_token=session["bill_csrf_token"],
    )


# =========================================
# COMPLAINT MANAGEMENT
# =========================================

def fetch_complaints():
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT C.COMPLAINT_ID, C.COMPLAINT_CATEGORY,
                       C.ISSUE_DESCRIPTION,
                       TO_CHAR(C.DATE_REPORTED, 'YYYY-MM-DD'),
                       TO_CHAR(C.DATE_RESOLVED, 'YYYY-MM-DD'),
                       C.COMPLAINT_STATUS,
                       H.HOUSE_NO, H.BLOCK_NAME,
                       (SELECT LISTAGG(E.EMP_FULL_NAME, ', ')
                               WITHIN GROUP (ORDER BY E.EMP_FULL_NAME)
                        FROM COMPLAINT_ASSIGNMENT CA
                        JOIN EMPLOYEE E
                          ON CA.EMPLOYEE_ID = E.EMPLOYEE_ID
                        WHERE CA.COMPLAINT_ID = C.COMPLAINT_ID)
                FROM COMPLAINT C
                JOIN HOUSE H ON C.HOUSE_ID = H.HOUSE_ID
                ORDER BY C.DATE_REPORTED DESC, C.COMPLAINT_ID DESC
            """)
            records = cursor.fetchall()
    return [{
        "complaint_id": r[0], "category": r[1],
        "description": r[2], "date_reported": r[3],
        "date_resolved": r[4], "status": r[5],
        "house_no": r[6], "block_name": r[7],
        "assigned_employees": r[8],
    } for r in records]


@app.route("/complaints")
@require_access('complaints', 'view')
def complaints_page():
    return render_template(
        "complaints.html", complaints=fetch_complaints())


def _complaint_values():
    fields = ("category", "description", "date_reported",
              "date_resolved", "status", "house_id")
    return {f: request.form.get(f, "").strip() for f in fields}


def _validate_complaint(values, houses, assigned_dates=None):
    if not _is_valid_name(values["category"], 50):
        return "Category may contain letters, spaces, hyphens and apostrophes only (maximum 50 characters)."
    if not values["description"] or len(values["description"]) > 500:
        return "Description is required (maximum 500 characters)."
    if values["status"] not in {
        "OPEN", "IN_PROGRESS", "RESOLVED", "CLOSED"
    }:
        return "Choose a valid complaint status."
    if values["status"] in {"RESOLVED", "CLOSED"}:
        if not values["date_resolved"]:
            return ("A resolved date is required when the status "
                    "is CLOSED.")
    else:
        if values["date_resolved"]:
            return ("Clear the resolved date while the complaint "
                    "is OPEN or IN_PROGRESS.")
    try:
        reported = _parse_date(values["date_reported"])
    except ValueError:
        return "Enter a valid reported date in YYYY-MM-DD format."
    if values["date_resolved"]:
        try:
            resolved = _parse_date(values["date_resolved"])
        except ValueError:
            return "Enter a valid resolved date in YYYY-MM-DD format."
        if resolved < reported:
            return "Resolved date cannot be before the reported date."
        if assigned_dates:
            latest_assigned = max(assigned_dates)
        if resolved < latest_assigned:
                return f"Resolved date cannot be before the employee assignment date ({latest_assigned.isoformat()})."
    if values["house_id"] not in {str(h["id"]) for h in houses}:
        return "Choose a registered house."
    return None


@app.route("/complaints/new", methods=["GET", "POST"])
@require_access('complaints', 'full')
def register_complaint():
    houses = _fetch_houses_for_form()
    _ensure_csrf("complaint_csrf_token")
    values = _complaint_values()
    if request.method == "GET":
        values["date_reported"] = date.today().isoformat()
        values["status"] = "OPEN"
    error = None
    if request.method == "POST":
        _check_csrf("complaint_csrf_token")
        error = _validate_complaint(values, houses)
        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            INSERT INTO COMPLAINT (
                                COMPLAINT_ID, COMPLAINT_CATEGORY,
                                ISSUE_DESCRIPTION, DATE_REPORTED,
                                DATE_RESOLVED, COMPLAINT_STATUS, HOUSE_ID
                            ) VALUES (
                                SEQ_COMPLAINT_ID.NEXTVAL, :category,
                                :description,
                                TO_DATE(:reported, 'YYYY-MM-DD'),
                                TO_DATE(:resolved, 'YYYY-MM-DD'),
                                :status, :house_id
                            )
                        """, {
                            "category": values["category"],
                            "description": values["description"],
                            "reported": values["date_reported"],
                            "resolved": values["date_resolved"] or None,
                            "status": values["status"],
                            "house_id": int(values["house_id"]),
                        })
                    connection.commit()
                flash("Complaint recorded successfully!", "success")
                return redirect(url_for("complaints_page"))
            except oracledb.IntegrityError as exc:
                code = getattr(exc.args[0], "code", None)
                if code == 2291:
                    error = "The selected house no longer exists."
                else:
                    app.logger.exception("Complaint creation failed")
                    error = "Could not record the complaint."
            except oracledb.DatabaseError:
                app.logger.exception("Complaint creation failed")
                error = "Database error. Complaint was not recorded."
    return render_template(
        "complaint_form.html", houses=houses, values=values,
        error=error, csrf_token=session["complaint_csrf_token"],
    )


def _fetch_complaint(complaint_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT COMPLAINT_CATEGORY, ISSUE_DESCRIPTION,
                       TO_CHAR(DATE_REPORTED, 'YYYY-MM-DD'),
                       TO_CHAR(DATE_RESOLVED, 'YYYY-MM-DD'),
                       COMPLAINT_STATUS, HOUSE_ID
                FROM COMPLAINT
                WHERE COMPLAINT_ID = :complaint_id
            """, {"complaint_id": complaint_id})
            row = cursor.fetchone()
            if row is None:
                return None, []

            cursor.execute("""
                SELECT CA.EMPLOYEE_ID, E.EMP_FULL_NAME,
                       TO_CHAR(CA.ASSIGNMENT_DATE, 'YYYY-MM-DD')
                FROM COMPLAINT_ASSIGNMENT CA
                JOIN EMPLOYEE E ON CA.EMPLOYEE_ID = E.EMPLOYEE_ID
                WHERE CA.COMPLAINT_ID = :complaint_id
                ORDER BY CA.ASSIGNMENT_DATE
            """, {"complaint_id": complaint_id})
            # MUST be indented inside 'with connection.cursor() as cursor:'
            assignments = [
                {
                    "employee_id": r[0],
                    "employee_name": r[1],
                    "assignment_date": r[2],
                }
                for r in cursor.fetchall()
            ]
            values = {
                "category": row[0],
                "description": row[1],
                "date_reported": row[2],
                "date_resolved": row[3] or "",
                "status": row[4],
                "house_id": str(row[5]),
            }
            return values, assignments


@app.route("/complaints/<int:complaint_id>/edit", methods=["GET", "POST"])
@require_access('complaints', 'full')
def edit_complaint(complaint_id):
    values, assignments = _fetch_complaint(complaint_id)
    if values is None:
        abort(404)
    houses = _fetch_houses_for_form()
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT EMPLOYEE_ID, EMP_FULL_NAME, JOB_ROLE
                FROM EMPLOYEE
                WHERE UPPER(JOB_ROLE) <> 'ADMIN'
                ORDER BY EMP_FULL_NAME
            """)
            employees = [{"id": row[0], "name": row[1], "role": row[2]}
                    for row in cursor.fetchall()]
    _ensure_csrf("complaint_csrf_token")
    error = None
    if request.method == "POST":
        _check_csrf("complaint_csrf_token")
        values = _complaint_values()
        assigned_dates = [
            _parse_date(a["assignment_date"])
            for a in assignments
            if a.get("assignment_date")
        ]
        error = _validate_complaint(values, houses, assigned_dates=assigned_dates)
        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            UPDATE COMPLAINT
                            SET COMPLAINT_CATEGORY = :category,
                                ISSUE_DESCRIPTION = :description,
                                DATE_REPORTED = TO_DATE(:reported, 'YYYY-MM-DD'),
                                DATE_RESOLVED = TO_DATE(:resolved, 'YYYY-MM-DD'),
                                COMPLAINT_STATUS = :status,
                                HOUSE_ID = :house_id
                            WHERE COMPLAINT_ID = :complaint_id
                        """, {
                            "category": values["category"],
                            "description": values["description"],
                            "reported": values["date_reported"],
                            "resolved": values["date_resolved"] or None,
                            "status": values["status"],
                            "house_id": int(values["house_id"]),
                            "complaint_id": complaint_id,
                        })
                        if cursor.rowcount == 0:
                            abort(404)
                    connection.commit()
                flash("Complaint updated successfully!", "success")
                return redirect(url_for("complaints_page"))
            except oracledb.IntegrityError as exc:
                code = getattr(exc.args[0], "code", None)
                if code == 2291:
                    error = "The selected house no longer exists."
                else:
                    app.logger.exception("Complaint update failed")
                    error = "Could not update the complaint."
            except oracledb.DatabaseError:
                app.logger.exception("Complaint update failed")
                error = "Database error. Complaint was not updated."
    return render_template(
        "complaint_edit.html", complaint_id=complaint_id,
        houses=houses, employees=employees, values=values,
        assignments=assignments, error=error,
        csrf_token=session["complaint_csrf_token"],
    )


@app.route("/complaints/<int:complaint_id>/assign", methods=["POST"])
@require_access('complaints', 'full')
def assign_complaint(complaint_id):
    _ensure_csrf("complaint_csrf_token")
    _check_csrf("complaint_csrf_token")
    values, assignments = _fetch_complaint(complaint_id)
    if values is None:
        abort(404)

    employee_id = request.form.get("employee_id", "").strip()
    if not employee_id.isdigit():
        flash("Choose a registered employee to assign.", "danger")
        return redirect(url_for("edit_complaint", complaint_id=complaint_id))

    try:
        with get_connection() as connection:
            with connection.cursor() as cursor:
                # 1. Insert the employee assignment (without status)
                cursor.execute("""
                    INSERT INTO COMPLAINT_ASSIGNMENT (
                        COMPLAINT_ID, EMPLOYEE_ID, ASSIGNMENT_DATE
                    ) VALUES (
                        :complaint_id, :employee_id, TRUNC(SYSDATE)
                    )
                """, {
                    "complaint_id": complaint_id,
                    "employee_id": int(employee_id),
                })

                # 2. Update complaint status from OPEN (or CLOSED) to IN_PROGRESS
                cursor.execute("""
                    UPDATE COMPLAINT
                    SET COMPLAINT_STATUS = 'IN_PROGRESS',
                        DATE_RESOLVED = NULL
                    WHERE COMPLAINT_ID = :complaint_id
                      AND COMPLAINT_STATUS IN ('OPEN', 'CLOSED')
                """, {"complaint_id": complaint_id})

            connection.commit()
        flash("Complaint assigned successfully and status set to In Progress!", "success")
    except oracledb.IntegrityError as exc:
        code = getattr(exc.args[0], "code", None)
        if code == 1:
            flash("This employee is already assigned to this complaint.", "warning")
        elif code == 2291:
            flash("The selected employee no longer exists.", "danger")
        else:
            app.logger.exception("Complaint assignment failed")
            flash("Could not assign the complaint.", "danger")
    except oracledb.DatabaseError:
        app.logger.exception("Complaint assignment failed")
        flash("Database error. Complaint was not assigned.", "danger")
    return redirect(url_for("edit_complaint", complaint_id=complaint_id))


@app.route("/complaints/<int:complaint_id>/unassign/<int:employee_id>", methods=["POST"])
@require_access('complaints', 'full')
def unassign_complaint(complaint_id, employee_id):
    _ensure_csrf("complaint_csrf_token")
    _check_csrf("complaint_csrf_token")
    try:
        with get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute("""
                    DELETE FROM COMPLAINT_ASSIGNMENT
                    WHERE COMPLAINT_ID = :complaint_id
                      AND EMPLOYEE_ID = :employee_id
                """, {
                    "complaint_id": complaint_id,
                    "employee_id": employee_id,
                })
                if cursor.rowcount == 0:
                    flash("Assignment not found or already removed.", "warning")
                else:
                    # Check if any employees are still assigned to this complaint
                    cursor.execute("""
                        SELECT COUNT(*)
                        FROM COMPLAINT_ASSIGNMENT
                        WHERE COMPLAINT_ID = :complaint_id
                    """, {"complaint_id": complaint_id})
                    remaining = cursor.fetchone()[0]

                    # If no employees remain, set complaint status back to OPEN
                    if remaining == 0:
                        cursor.execute("""
                            UPDATE COMPLAINT
                            SET COMPLAINT_STATUS = 'OPEN'
                            WHERE COMPLAINT_ID = :complaint_id
                              AND COMPLAINT_STATUS = 'IN_PROGRESS'
                        """, {"complaint_id": complaint_id})

                    connection.commit()
                    flash("Employee unassigned from complaint.", "info")
    except oracledb.DatabaseError:
        app.logger.exception("Failed to unassign employee")
        flash("Database error. Could not unassign employee.", "danger")
    return redirect(url_for("edit_complaint", complaint_id=complaint_id))


@app.route("/complaints/<int:complaint_id>/delete", methods=["GET", "POST"])
@require_access('complaints', 'full')
def delete_complaint(complaint_id):
    _ensure_csrf("complaint_csrf_token")
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT C.COMPLAINT_CATEGORY, C.ISSUE_DESCRIPTION,
                       C.COMPLAINT_STATUS, H.HOUSE_NO, H.BLOCK_NAME
                FROM COMPLAINT C
                JOIN HOUSE H ON C.HOUSE_ID = H.HOUSE_ID
                WHERE C.COMPLAINT_ID = :complaint_id
            """, {"complaint_id": complaint_id})
            row = cursor.fetchone()
            if row is None:
                abort(404)
            cursor.execute("""
                SELECT COUNT(*) FROM COMPLAINT_ASSIGNMENT
                WHERE COMPLAINT_ID = :complaint_id
            """, {"complaint_id": complaint_id})
            assignment_count = cursor.fetchone()[0]
    complaint = {"category": row[0], "description": row[1],
                 "status": row[2], "house_no": row[3],
                 "block_name": row[4]}
    has_dependencies = assignment_count > 0
    if request.method == "POST":
        _check_csrf("complaint_csrf_token")
        if has_dependencies:
            flash("Cannot delete this complaint because employee "
                  "assignments exist.", "warning")
            return redirect(url_for("complaints_page"))
        try:
            with get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("""
                        DELETE FROM COMPLAINT
                        WHERE COMPLAINT_ID = :complaint_id
                    """, {"complaint_id": complaint_id})
                    deleted = cursor.rowcount
                    if deleted == 1:
                        connection.commit()
            if deleted == 0:
                abort(404)
            flash("Complaint deleted successfully!", "success")
            return redirect(url_for("complaints_page"))
        except oracledb.DatabaseError as exc:
            code = getattr(exc.args[0], "code", None)
            if code == 2292:
                flash("Deletion blocked: related records exist.", "warning")
            else:
                app.logger.exception("Complaint deletion failed")
                flash("Database error. Complaint was not deleted.", "danger")
            return redirect(url_for("complaints_page"))
    return render_template(
        "complaint_delete.html", complaint_id=complaint_id,
        complaint=complaint, assignment_count=assignment_count,
        has_dependencies=has_dependencies,
        csrf_token=session["complaint_csrf_token"],
    )


# =========================================
# FACILITY BOOKING MANAGEMENT
# =========================================

def fetch_bookings():
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT B.BOOKING_ID,
                       TO_CHAR(B.BOOKING_DATE, 'YYYY-MM-DD'),
                       TO_CHAR(B.EVENT_TIME_START, 'YYYY-MM-DD HH24:MI'),
                       TO_CHAR(B.EVENT_TIME_END, 'YYYY-MM-DD HH24:MI'),
                       B.TOTAL_CALCULATED_FEE, B.PAYMENT_STATUS,
                       B.BOOKING_STATUS,
                       F.FACILITY_ID, F.FACILITY_NAME, F.BOOKING_FEE,
                       H.HOUSE_NO, H.BLOCK_NAME
                FROM BOOKING B
                JOIN FACILITY F ON B.FACILITY_ID = F.FACILITY_ID
                JOIN HOUSE H ON B.HOUSE_ID = H.HOUSE_ID
                ORDER BY B.EVENT_TIME_START DESC, B.BOOKING_ID DESC
            """)
            records = cursor.fetchall()
    return [{
        "booking_id": r[0], "booking_date": r[1],
        "event_start": r[2], "event_end": r[3],
        "total_fee": r[4], "payment_status": r[5],
        "booking_status": r[6], "facility_id": r[7],
        "facility_name": r[8], "facility_fee": r[9],
        "house_no": r[10], "block_name": r[11],
    } for r in records]


@app.route("/bookings")
@require_access('bookings', 'view')
def bookings_page():
    return render_template("bookings.html", bookings=fetch_bookings())


def _booking_values():
    fields = ("facility_id", "house_id", "event_start",
              "event_end", "payment_status", "booking_status")
    return {f: request.form.get(f, "").strip() for f in fields}


def _calculate_fee(facility_fee, start, end):
    hours = math.ceil((end - start).total_seconds() / 3600)
    if hours < 1:
        hours = 1
    return Decimal(str(facility_fee)) * hours, hours


def _validate_booking(values, facilities, houses):
    facility = None
    for f in facilities:
        if str(f["facility_id"]) == values["facility_id"]:
            facility = f
            break
    if facility is None:
        return "Choose a registered facility.", None, None, None
    # NOTE: active / maintenance / hours are checked AFTER overlap,
    # in _check_facility_booking_rules(), not here.
    if values["house_id"] not in {str(h["id"]) for h in houses}:
        return "Choose a registered house.", None, None, None
    try:
        start = _parse_datetime(values["event_start"])
        end = _parse_datetime(values["event_end"])
    except ValueError:
        return "Enter valid event start and end dates and times.", None, None, None
    if end <= start:
        return "Event end must be after event start.", None, None, None
    if values["payment_status"] not in {"UNPAID", "PAID"}:
        return "Choose a valid payment status.", None, None, None
    if values["booking_status"] not in {
        "PENDING", "APPROVED", "CANCELLED", "COMPLETED"
    }:
        return "Choose a valid booking status.", None, None, None
    fee, hours = _calculate_fee(facility["booking_fee"], start, end)
    return None, facility, (start, end), (fee, hours)


def _has_overlap(facility_id, start_time, end_time, booking_id=None):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            if booking_id is None:
                cursor.execute("""
                    SELECT COUNT(*) FROM BOOKING
                    WHERE FACILITY_ID = :facility_id
                      AND BOOKING_STATUS IN ('PENDING', 'APPROVED')
                      AND TO_DATE(:start_time, 'YYYY-MM-DD HH24:MI') < EVENT_TIME_END
                      AND TO_DATE(:end_time, 'YYYY-MM-DD HH24:MI') > EVENT_TIME_START
                """, {"facility_id": facility_id,
                      "start_time": start_time.strftime("%Y-%m-%d %H:%M"),
                      "end_time": end_time.strftime("%Y-%m-%d %H:%M")})
            else:
                cursor.execute("""
                    SELECT COUNT(*) FROM BOOKING
                    WHERE FACILITY_ID = :facility_id
                      AND BOOKING_ID != :booking_id
                      AND BOOKING_STATUS IN ('PENDING', 'APPROVED')
                      AND TO_DATE(:start_time, 'YYYY-MM-DD HH24:MI') < EVENT_TIME_END
                      AND TO_DATE(:end_time, 'YYYY-MM-DD HH24:MI') > EVENT_TIME_START
                """, {"facility_id": facility_id,
                      "booking_id": booking_id,
                      "start_time": start_time.strftime("%Y-%m-%d %H:%M"),
                      "end_time": end_time.strftime("%Y-%m-%d %H:%M")})
            return cursor.fetchone()[0] > 0


def _check_facility_booking_rules(facility, start, end):
    """Check order (2) then (3): active/maintenance, then hours."""
    # (2) Facility active and not on maintenance.
    if facility["status"] != "ACTIVE":
        return "This facility is not active."
    # (3) Operational hours, same calendar date, within opening hours.
    if start.date() != end.date():
        return "Booking must start and end on the same day."
    hours = _parse_operational_hours(facility.get("operational_hours"))
    if hours is None:
        return None
    open_t, close_t = hours
    if start.time() < open_t or end.time() > close_t:
        return ("Booking must be within the facility's operational "
                "hours (%s - %s)."
                % (open_t.strftime("%H:%M"), close_t.strftime("%H:%M")))
    return None


@app.route("/bookings/new", methods=["GET", "POST"])
@require_access('bookings', 'full')
def register_booking():
    facilities = fetch_facilities()
    houses = _fetch_houses_for_form()
    _ensure_csrf("booking_csrf_token")
    values = _booking_values()
    if request.method == "GET":
        values["payment_status"] = "UNPAID"
        values["booking_status"] = "PENDING"
    error = None
    fee_info = None
    if request.method == "POST":
        _check_csrf("booking_csrf_token")
        error, facility, times, fee_info = _validate_booking(
            values, facilities, houses)
        if error is None:
            start_time, end_time = times
            fee, hours = fee_info
            # (1) Overlap first.
            if _has_overlap(int(values["facility_id"]), start_time, end_time):
                error = "This facility is already booked for that time."
            # (2) Active / maintenance, then (3) operational hours.
            if error is None:
                error = _check_facility_booking_rules(facility, start_time, end_time)
            if error is None:
                try:
                    with get_connection() as connection:
                        with connection.cursor() as cursor:
                            cursor.execute("""
                                INSERT INTO BOOKING (
                                    BOOKING_ID, BOOKING_DATE,
                                    EVENT_TIME_START, EVENT_TIME_END,
                                    TOTAL_CALCULATED_FEE, PAYMENT_STATUS,
                                    BOOKING_STATUS, FACILITY_ID, HOUSE_ID
                                ) VALUES (
                                    SEQ_BOOKING_ID.NEXTVAL, TRUNC(SYSDATE),
                                    TO_DATE(:start_time, 'YYYY-MM-DD HH24:MI'),
                                    TO_DATE(:end_time, 'YYYY-MM-DD HH24:MI'),
                                    :fee, :pay_status, :status,
                                    :facility_id, :house_id
                                )
                            """, {
                                "start_time": start_time.strftime("%Y-%m-%d %H:%M"),
                                "end_time": end_time.strftime("%Y-%m-%d %H:%M"),
                                "fee": fee,
                                "pay_status": values["payment_status"],
                                "status": values["booking_status"],
                                "facility_id": int(values["facility_id"]),
                                "house_id": int(values["house_id"]),
                            })
                        connection.commit()
                    flash("Booking created successfully! Fee: %s for %s hour(s)."
                          % (fee, hours), "success")
                    return redirect(url_for("bookings_page"))
                except oracledb.IntegrityError as exc:
                    code = getattr(exc.args[0], "code", None)
                    if code == 2291:
                        error = ("The selected facility or house no "
                                 "longer exists.")
                    else:
                        app.logger.exception("Booking creation failed")
                        error = "Could not create the booking."
                except oracledb.DatabaseError:
                    app.logger.exception("Booking creation failed")
                    error = "Database error. Booking was not created."
    return render_template(
        "booking_form.html", facilities=facilities, houses=houses,
        values=values, error=error, fee_info=fee_info,
        csrf_token=session["booking_csrf_token"],
    )


def _fetch_booking(booking_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT FACILITY_ID, HOUSE_ID,
                       TO_CHAR(EVENT_TIME_START, 'YYYY-MM-DD"T"HH24:MI'),
                       TO_CHAR(EVENT_TIME_END, 'YYYY-MM-DD"T"HH24:MI'),
                       TOTAL_CALCULATED_FEE, PAYMENT_STATUS, BOOKING_STATUS
                FROM BOOKING
                WHERE BOOKING_ID = :booking_id
            """, {"booking_id": booking_id})
            row = cursor.fetchone()
    if row is None:
        return None
    return {
        "facility_id": str(row[0]), "house_id": str(row[1]),
        "event_start": row[2], "event_end": row[3],
        "total_fee": row[4], "payment_status": row[5],
        "booking_status": row[6],
    }


@app.route("/bookings/<int:booking_id>/edit", methods=["GET", "POST"])
@require_access('bookings', 'full')
def edit_booking(booking_id):
    values = _fetch_booking(booking_id)
    if values is None:
        abort(404)
    facilities = fetch_facilities()
    houses = _fetch_houses_for_form()
    _ensure_csrf("booking_csrf_token")
    error = None
    fee_info = None
    if request.method == "POST":
        _check_csrf("booking_csrf_token")
        values = _booking_values()
        error, facility, times, fee_info = _validate_booking(
            values, facilities, houses)
        if error is None:
            start_time, end_time = times
            fee, hours = fee_info
            # (1) Overlap first.
            if values["booking_status"] in {"PENDING", "APPROVED"} and _has_overlap(
                    int(values["facility_id"]), start_time, end_time, booking_id):
                error = "This facility is already booked for that time."
            # (2) Active / maintenance, then (3) operational hours.
            if error is None and values["booking_status"] in {"PENDING", "APPROVED"}:
                error = _check_facility_booking_rules(facility, start_time, end_time)
            if error is None:
                try:
                    with get_connection() as connection:
                        with connection.cursor() as cursor:
                            cursor.execute("""
                                UPDATE BOOKING
                                SET EVENT_TIME_START = TO_DATE(:start_time, 'YYYY-MM-DD HH24:MI'),
                                    EVENT_TIME_END = TO_DATE(:end_time, 'YYYY-MM-DD HH24:MI'),
                                    TOTAL_CALCULATED_FEE = :fee,
                                    PAYMENT_STATUS = :pay_status,
                                    BOOKING_STATUS = :status,
                                    FACILITY_ID = :facility_id,
                                    HOUSE_ID = :house_id
                                WHERE BOOKING_ID = :booking_id
                            """, {
                                "start_time": start_time.strftime("%Y-%m-%d %H:%M"),
                                "end_time": end_time.strftime("%Y-%m-%d %H:%M"),
                                "fee": fee,
                                "pay_status": values["payment_status"],
                                "status": values["booking_status"],
                                "facility_id": int(values["facility_id"]),
                                "house_id": int(values["house_id"]),
                                "booking_id": booking_id,
                            })
                            if cursor.rowcount == 0:
                                abort(404)
                            connection.commit()
                    flash("Booking updated successfully! Fee: %s for %s hour(s)."
                          % (fee, hours), "success")
                    return redirect(url_for("bookings_page"))
                except oracledb.IntegrityError as exc:
                    code = getattr(exc.args[0], "code", None)
                    if code == 2291:
                        error = ("The selected facility or house no "
                                 "longer exists.")
                    else:
                        app.logger.exception("Booking update failed")
                        error = "Could not update the booking."
                except oracledb.DatabaseError:
                    app.logger.exception("Booking update failed")
                    error = "Database error. Booking was not updated."
    return render_template(
        "booking_edit.html", booking_id=booking_id,
        facilities=facilities, houses=houses, values=values,
        error=error, fee_info=fee_info,
        csrf_token=session["booking_csrf_token"],
    )


@app.route("/bookings/<int:booking_id>/delete", methods=["GET", "POST"])
@require_access('bookings', 'full')
def delete_booking(booking_id):
    _ensure_csrf("booking_csrf_token")
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT TO_CHAR(B.EVENT_TIME_START, 'YYYY-MM-DD HH24:MI'),
                       TO_CHAR(B.EVENT_TIME_END, 'YYYY-MM-DD HH24:MI'),
                       B.TOTAL_CALCULATED_FEE, B.BOOKING_STATUS,
                       F.FACILITY_NAME, H.HOUSE_NO, H.BLOCK_NAME
                FROM BOOKING B
                JOIN FACILITY F ON B.FACILITY_ID = F.FACILITY_ID
                JOIN HOUSE H ON B.HOUSE_ID = H.HOUSE_ID
                WHERE B.BOOKING_ID = :booking_id
            """, {"booking_id": booking_id})
            row = cursor.fetchone()
    if row is None:
        abort(404)
    booking = {"event_start": row[0], "event_end": row[1],
               "total_fee": row[2], "status": row[3],
               "facility_name": row[4], "house_no": row[5],
               "block_name": row[6]}
    if request.method == "POST":
        _check_csrf("booking_csrf_token")
        try:
            with get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("""
                        DELETE FROM BOOKING
                        WHERE BOOKING_ID = :booking_id
                    """, {"booking_id": booking_id})
                    deleted = cursor.rowcount
                    if deleted == 1:
                        connection.commit()
            if deleted == 0:
                abort(404)
            flash("Booking deleted successfully!", "success")
            return redirect(url_for("bookings_page"))
        except oracledb.DatabaseError:
            app.logger.exception("Booking deletion failed")
            flash("Database error. Booking was not deleted.", "danger")
            return redirect(url_for("bookings_page"))
    return render_template(
        "booking_delete.html", booking_id=booking_id,
        booking=booking, csrf_token=session["booking_csrf_token"],
    )



@app.route("/owners")
@require_access('owners', 'view')
def owners_page():
    return render_template(
        "owners.html",
        owners=fetch_owners()
    )


@app.route("/api/owners")
@require_access('owners', 'view')
def owners_api():
    return jsonify(fetch_owners())


@app.route("/owners/new", methods=["GET", "POST"])
@require_access('owners', 'full')
def register_owner():

    if "owner_csrf_token" not in session:
        session["owner_csrf_token"] = secrets.token_urlsafe(32)

    fields = (
        "first_name", "last_name", "cnic_number",
        "mobile_number", "email_address"
    )

    values = {
        field: request.form.get(field, "").strip()
        for field in fields
    }

    error = None

    if request.method == "POST":

        submitted_token = request.form.get("_csrf_token", "")

        if not hmac.compare_digest(
            session["owner_csrf_token"],
            submitted_token
        ):
            abort(400, "Invalid form security token.")

        first_name = values["first_name"]
        last_name = values["last_name"]
        cnic = values["cnic_number"]
        mobile = values["mobile_number"]
        email = values["email_address"]

        if not first_name or not last_name or not cnic:
            error = "First name, last name and CNIC are required."

        elif not _is_valid_name(first_name, 50) or not _is_valid_name(last_name, 50):
            error = "Names may contain letters, spaces, hyphens and apostrophes only."

        elif not re.fullmatch(
            r"(?:[0-9]{13}|[0-9]{5}-[0-9]{7}-[0-9])",
            cnic
        ):
            error = "Enter a valid 13-digit CNIC."

        elif mobile and not _is_digits(mobile, 10, 15):
            error = "Mobile number must contain digits only (10 to 15 digits)."

        elif len(email) > 100 or (email and "@" not in email):
            error = "Enter a valid email address."

        else:
            # Store CNIC consistently without hyphens.
            cnic = cnic.replace("-", "")

            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            INSERT INTO OWNER (
                                OWNER_ID,
                                FIRST_NAME,
                                LAST_NAME,
                                CNIC_NUMBER,
                                MOBILE_NUMBER,
                                EMAIL_ADDRESS
                            )
                            VALUES (
                                SEQ_OWNER_ID.NEXTVAL,
                                :first_name,
                                :last_name,
                                :cnic_number,
                                :mobile_number,
                                :email_address
                            )
                        """, {
                            "first_name": first_name,
                            "last_name": last_name,
                            "cnic_number": cnic,
                            "mobile_number": mobile or None,
                            "email_address": email or None
                        })

                    connection.commit()

                flash("Owner registered successfully!", "success")
                return redirect(url_for("owners_page"))

            except oracledb.IntegrityError as exc:
                if exc.args[0].code == 1:
                    error = (
                        "A unique value already exists. "
                        "Check the CNIC or owner ID sequence."
                    )
                else:
                    app.logger.exception("Owner registration failed")
                    error = "Could not register the owner."

            except oracledb.DatabaseError:
                app.logger.exception("Owner registration failed")
                error = "Database error. Please try again."

    return render_template(
        "owner_form.html",
        values=values,
        error=error,
        csrf_token=session["owner_csrf_token"]
    )

@app.route("/owners/<int:owner_id>/edit", methods=["GET", "POST"])
@require_access('owners', 'full')
def edit_owner(owner_id):

    # Retrieve the existing owner.
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT FIRST_NAME, LAST_NAME, CNIC_NUMBER,
                       MOBILE_NUMBER, EMAIL_ADDRESS
                FROM OWNER
                WHERE OWNER_ID = :owner_id
            """, {"owner_id": owner_id})

            owner = cursor.fetchone()

    if owner is None:
        abort(404)

    # Reuse the form security token.
    if "owner_csrf_token" not in session:
        session["owner_csrf_token"] = secrets.token_urlsafe(32)

    values = {
        "first_name": owner[0],
        "last_name": owner[1],
        "cnic_number": owner[2],
        "mobile_number": owner[3] or "",
        "email_address": owner[4] or ""
    }

    error = None

    if request.method == "POST":

        submitted_token = request.form.get("_csrf_token", "")

        if not hmac.compare_digest(
            session["owner_csrf_token"],
            submitted_token
        ):
            abort(400, "Invalid form security token.")

        for field in (
            "first_name", "last_name",
            "mobile_number", "email_address"
        ):
            values[field] = request.form.get(field, "").strip()

        if not values["first_name"] or not values["last_name"]:
            error = "First and last names are required."

        elif (not _is_valid_name(values["first_name"], 50)
                or not _is_valid_name(values["last_name"], 50)):
            error = "Names may contain letters, spaces, hyphens and apostrophes only."

        elif (values["mobile_number"]
                and not _is_digits(values["mobile_number"], 10, 15)):
            error = "Mobile number must contain digits only (10 to 15 digits)."

        elif (
            len(values["email_address"]) > 100
            or (
                values["email_address"]
                and "@" not in values["email_address"]
            )
        ):
            error = "Enter a valid email address."

        else:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:

                        cursor.execute("""
                            UPDATE OWNER
                            SET FIRST_NAME = :first_name,
                                LAST_NAME = :last_name,
                                MOBILE_NUMBER = :mobile_number,
                                EMAIL_ADDRESS = :email_address
                            WHERE OWNER_ID = :owner_id
                        """, {
                            "first_name": values["first_name"],
                            "last_name": values["last_name"],
                            "mobile_number": values["mobile_number"] or None,
                            "email_address": values["email_address"] or None,
                            "owner_id": owner_id
                        })

                        if cursor.rowcount == 0:
                            abort(404)

                    connection.commit()

                flash("Owner updated successfully!", "success")
                return redirect(url_for("owners_page"))

            except oracledb.DatabaseError:
                app.logger.exception("Owner update failed")
                error = "Database error. Owner was not updated."

    return render_template(
        "owner_edit.html",
        owner_id=owner_id,
        values=values,
        error=error,
        csrf_token=session["owner_csrf_token"]
    )

@app.route("/owners/<int:owner_id>/delete", methods=["GET", "POST"])
@require_access('owners', 'full')
def delete_owner(owner_id):

    # Create a security token for the confirmation form.
    if "owner_csrf_token" not in session:
        session["owner_csrf_token"] = secrets.token_urlsafe(32)

    # Find the owner and check related records.
    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT FIRST_NAME, LAST_NAME
                FROM OWNER
                WHERE OWNER_ID = :owner_id
            """, {"owner_id": owner_id})

            owner = cursor.fetchone()

            if owner is None:
                abort(404)

            cursor.execute("""
                SELECT COUNT(*)
                FROM HOUSE
                WHERE OWNER_ID = :owner_id
            """, {"owner_id": owner_id})

            house_count = cursor.fetchone()[0]

            cursor.execute("""
                SELECT COUNT(*)
                FROM RESIDENT
                WHERE OWNER_ID = :owner_id
            """, {"owner_id": owner_id})

            resident_count = cursor.fetchone()[0]

    has_dependencies = house_count > 0 or resident_count > 0

    if request.method == "POST":

        submitted_token = request.form.get("_csrf_token", "")

        if not hmac.compare_digest(
            session["owner_csrf_token"],
            submitted_token
        ):
            abort(400, "Invalid form security token.")

        if has_dependencies:
            flash(
                "Cannot delete this owner because related "
                "house or resident records exist.",
                "warning"
            )
            return redirect(url_for("owners_page"))

        try:
            with get_connection() as connection:
                with connection.cursor() as cursor:

                    cursor.execute("""
                        DELETE FROM OWNER
                        WHERE OWNER_ID = :owner_id
                    """, {"owner_id": owner_id})

                    deleted_rows = cursor.rowcount

                if deleted_rows == 1:
                    connection.commit()

            if deleted_rows == 0:
                abort(404)

            flash("Owner deleted successfully!", "success")
            return redirect(url_for("owners_page"))

        except oracledb.DatabaseError as exc:

            error_code = getattr(exc.args[0], "code", None)

            if error_code == 2292:
                flash(
                    "Deletion blocked: related records exist.",
                    "warning"
                )
            else:
                app.logger.exception("Owner deletion failed")
                flash(
                    "Database error. Owner was not deleted.",
                    "danger"
                )

            return redirect(url_for("owners_page"))

    return render_template(
        "owner_delete.html",
        owner_id=owner_id,
        owner=owner,
        house_count=house_count,
        resident_count=resident_count,
        has_dependencies=has_dependencies,
        csrf_token=session["owner_csrf_token"]
    )

# -----------------------------------------
# HOUSE MANAGEMENT - READ
# -----------------------------------------

def fetch_houses():
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT
                    H.HOUSE_ID,
                    H.HOUSE_NO,
                    H.STREET_NUMBER,
                    H.BLOCK_NAME,
                    H.SIZE_IN_MARLA,
                    H.CONSTRUCTION_STATUS,
                    H.OCCUPANCY_STATUS,
                    O.OWNER_ID,
                    O.FIRST_NAME,
                    O.LAST_NAME
                FROM HOUSE H
                JOIN OWNER O
                    ON H.OWNER_ID = O.OWNER_ID
                ORDER BY H.HOUSE_ID
            """)

            records = cursor.fetchall()

    houses = []

    for record in records:
        houses.append({
            "house_id": record[0],
            "house_no": record[1],
            "street_number": record[2],
            "block_name": record[3],
            "size_in_marla": record[4],
            "construction_status": record[5],
            "occupancy_status": record[6],
            "owner_id": record[7],
            "owner_name": f"{record[8]} {record[9]}"
        })

    return houses


@app.route("/houses")
@require_access('houses', 'view')
def houses_page():
    houses = fetch_houses()

    return render_template(
        "houses.html",
        houses=houses
    )


# -----------------------------------------
# HOUSE MANAGEMENT - CREATE
# -----------------------------------------

@app.route("/houses/new", methods=["GET", "POST"])
@require_access('houses', 'full')
def register_house():

    owners = fetch_owners()

    if "house_csrf_token" not in session:
        session["house_csrf_token"] = secrets.token_urlsafe(32)

    fields = (
        "house_no",
        "street_number",
        "block_name",
        "size_in_marla",
        "construction_status",
        "owner_id"
    )

    values = {
        field: request.form.get(field, "").strip()
        for field in fields
    }

    if request.method == "GET":
        values["construction_status"] = "HOUSE"

    error = None

    if request.method == "POST":

        submitted_token = request.form.get("_csrf_token", "")

        if not hmac.compare_digest(
            session["house_csrf_token"],
            submitted_token
        ):
            abort(400, "Invalid form security token.")

        # Normalize location values before saving.
        values["house_no"] = values["house_no"].upper()
        values["street_number"] = values["street_number"].upper()
        values["block_name"] = values["block_name"].upper()

        valid_owner_ids = {
            str(owner["owner_id"]) for owner in owners
        }

        allowed_statuses = {
            "HOUSE",
            "UNDER_CONSTRUCTION",
            "PLOT"
        }

        if any(not values[field] for field in fields):
            error = "All fields are required."

        elif (
            len(values["house_no"]) > 20
            or len(values["street_number"]) > 20
            or len(values["block_name"]) > 50
        ):
            error = "House location information is too long."

        elif (not _is_digits(values["house_no"], 1, 20)
                or not _is_digits(values["street_number"], 1, 20)):
            error = "House number and street number must contain digits only."

        elif values["owner_id"] not in valid_owner_ids:
            error = "Please select a registered owner."

        elif values["construction_status"] not in allowed_statuses:
            error = "Invalid construction status."

        else:
            try:
                size = Decimal(values["size_in_marla"])

                if (
                    not size.is_finite()
                    or size <= 0
                    or size > Decimal("9999.99")
                    or size.as_tuple().exponent < -2
                ):
                    error = (
                        "House size must be positive, at most "
                        "9999.99, with up to two decimal places."
                    )

            except InvalidOperation:
                error = "Enter a valid numeric house size."

        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:

                        cursor.execute("""
                            INSERT INTO HOUSE (
                                HOUSE_ID,
                                HOUSE_NO,
                                STREET_NUMBER,
                                BLOCK_NAME,
                                SIZE_IN_MARLA,
                                CONSTRUCTION_STATUS,
                                OCCUPANCY_STATUS,
                                OWNER_ID
                            )
                            VALUES (
                                SEQ_HOUSE_ID.NEXTVAL,
                                :house_no,
                                :street_number,
                                :block_name,
                                :size_in_marla,
                                :construction_status,
                                'VACANT',
                                :owner_id
                            )
                        """, {
                            "house_no": values["house_no"],
                            "street_number": values["street_number"],
                            "block_name": values["block_name"],
                            "size_in_marla": size,
                            "construction_status":
                                values["construction_status"],
                            "owner_id": int(values["owner_id"])
                        })

                    connection.commit()

                flash("House registered successfully!", "success")
                return redirect(url_for("houses_page"))

            except oracledb.IntegrityError as exc:
                error_code = getattr(exc.args[0], "code", None)

                if error_code == 1:
                    error = (
                        "This property location already exists, "
                        "or its generated ID conflicts with a record."
                    )

                elif error_code == 2291:
                    error = "The selected owner no longer exists."

                else:
                    app.logger.exception("House registration failed")
                    error = "Could not register the house."

            except oracledb.DatabaseError:
                app.logger.exception("House registration failed")
                error = "Database error. House was not registered."

    return render_template(
        "house_form.html",
        owners=owners,
        values=values,
        error=error,
        csrf_token=session["house_csrf_token"]
    )


# -----------------------------------------
# HOUSE MANAGEMENT - UPDATE
# -----------------------------------------

@app.route("/houses/<int:house_id>/edit", methods=["GET", "POST"])
@require_access('houses', 'full')
def edit_house(house_id):

    owners = fetch_owners()

    # Fetch the existing house details.
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT HOUSE_NO,
                       STREET_NUMBER,
                       BLOCK_NAME,
                       SIZE_IN_MARLA,
                       CONSTRUCTION_STATUS,
                       OCCUPANCY_STATUS,
                       OWNER_ID
                FROM HOUSE
                WHERE HOUSE_ID = :house_id
            """, {"house_id": house_id})

            house = cursor.fetchone()

    if house is None:
        abort(404)

    original_owner_id = house[6]

    if "house_csrf_token" not in session:
        session["house_csrf_token"] = secrets.token_urlsafe(32)

    values = {
        "house_no": house[0],
        "street_number": house[1],
        "block_name": house[2],
        "size_in_marla": str(house[3]),
        "construction_status": house[4],
        "occupancy_status": house[5],
        "owner_id": str(house[6])
    }

    error = None

    if request.method == "POST":

        submitted_token = request.form.get("_csrf_token", "")

        if not hmac.compare_digest(
            session["house_csrf_token"],
            submitted_token
        ):
            abort(400, "Invalid form security token.")

        for field in (
            "house_no",
            "street_number",
            "block_name",
            "size_in_marla",
            "construction_status",
            "owner_id"
        ):
            values[field] = request.form.get(field, "").strip()

        values["house_no"] = values["house_no"].upper()
        values["street_number"] = values["street_number"].upper()
        values["block_name"] = values["block_name"].upper()

        valid_owner_ids = {
            str(owner["owner_id"]) for owner in owners
        }

        valid_statuses = {
            "HOUSE",
            "UNDER_CONSTRUCTION",
            "PLOT"
        }

        if any(not values[field] for field in (
            "house_no",
            "street_number",
            "block_name",
            "size_in_marla",
            "construction_status",
            "owner_id"
        )):
            error = "All fields are required."

        elif (
            len(values["house_no"]) > 20
            or len(values["street_number"]) > 20
            or len(values["block_name"]) > 50
        ):
            error = "Property location information is too long."

        elif (not _is_digits(values["house_no"], 1, 20)
                or not _is_digits(values["street_number"], 1, 20)):
            error = "House number and street number must contain digits only."

        elif values["construction_status"] not in valid_statuses:
            error = "Invalid construction status."

        elif values["owner_id"] not in valid_owner_ids:
            error = "Please select a registered owner."

        else:
            try:
                size = Decimal(values["size_in_marla"])

                if (
                    not size.is_finite()
                    or size <= 0
                    or size > Decimal("9999.99")
                    or size.as_tuple().exponent < -2
                ):
                    error = "Enter a valid size up to 9999.99 marla."

            except InvalidOperation:
                error = "House size must be numeric."

        if error is None:

            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:

                        # Prevent changing the owner while
                        # resident or lease records exist.
                        if int(values["owner_id"]) != original_owner_id:

                            cursor.execute("""
                                SELECT
                                    (SELECT COUNT(*)
                                     FROM RESIDENT
                                     WHERE HOUSE_ID = :house_id)
                                    +
                                    (SELECT COUNT(*)
                                     FROM LEASE
                                     WHERE HOUSE_ID = :house_id)
                                FROM DUAL
                            """, {"house_id": house_id})

                            dependencies = cursor.fetchone()[0]

                            if dependencies > 0:
                                error = (
                                    "Cannot change the owner while "
                                    "resident or lease records exist."
                                )

                        if error is None:
                            cursor.execute("""
                                UPDATE HOUSE
                                SET HOUSE_NO = :house_no,
                                    STREET_NUMBER = :street_number,
                                    BLOCK_NAME = :block_name,
                                    SIZE_IN_MARLA = :size_in_marla,
                                    CONSTRUCTION_STATUS =
                                        :construction_status,
                                    OWNER_ID = :owner_id
                                WHERE HOUSE_ID = :house_id
                            """, {
                                "house_no": values["house_no"],
                                "street_number": values["street_number"],
                                "block_name": values["block_name"],
                                "size_in_marla": size,
                                "construction_status":
                                    values["construction_status"],
                                "owner_id": int(values["owner_id"]),
                                "house_id": house_id
                            })

                            updated_rows = cursor.rowcount

                            if updated_rows == 1:
                                connection.commit()

                if error is None:
                    if updated_rows == 0:
                        abort(404)

                    flash("House updated successfully!", "success")
                    return redirect(url_for("houses_page"))

            except oracledb.IntegrityError as exc:

                code = getattr(exc.args[0], "code", None)

                if code == 1:
                    error = (
                        "Another house already uses this "
                        "block, street and house number."
                    )

                elif code == 2291:
                    error = "Selected owner no longer exists."

                else:
                    app.logger.exception("House update failed")
                    error = "Could not update the house."

            except oracledb.DatabaseError:
                app.logger.exception("House update failed")
                error = "Database error. House was not updated."

    return render_template(
        "house_edit.html",
        house_id=house_id,
        owners=owners,
        values=values,
        error=error,
        csrf_token=session["house_csrf_token"]
    )


# -----------------------------------------
# HOUSE MANAGEMENT - DELETE
# -----------------------------------------

@app.route("/houses/<int:house_id>/delete", methods=["GET", "POST"])
@require_access('houses', 'full')
def delete_house(house_id):

    # Create the form security token if it is missing.
    if "house_csrf_token" not in session:
        session["house_csrf_token"] = secrets.token_urlsafe(32)

    # Retrieve house details and related record counts.
    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT H.HOUSE_NO,
                       H.STREET_NUMBER,
                       H.BLOCK_NAME,
                       O.FIRST_NAME,
                       O.LAST_NAME
                FROM HOUSE H
                JOIN OWNER O
                    ON H.OWNER_ID = O.OWNER_ID
                WHERE H.HOUSE_ID = :house_id
            """, {"house_id": house_id})

            record = cursor.fetchone()

            if record is None:
                abort(404)

            house = {
                "house_no": record[0],
                "street_number": record[1],
                "block_name": record[2],
                "owner_name": f"{record[3]} {record[4]}"
            }

            cursor.execute("""
                SELECT
                    (SELECT COUNT(*)
                     FROM LEASE
                     WHERE HOUSE_ID = :house_id),

                    (SELECT COUNT(*)
                     FROM RESIDENT
                     WHERE HOUSE_ID = :house_id),

                    (SELECT COUNT(*)
                     FROM VISITOR
                     WHERE HOUSE_ID = :house_id),

                    (SELECT COUNT(*)
                     FROM MAINTENANCE_BILL
                     WHERE HOUSE_ID = :house_id),

                    (SELECT COUNT(*)
                     FROM COMPLAINT
                     WHERE HOUSE_ID = :house_id),

                    (SELECT COUNT(*)
                     FROM BOOKING
                     WHERE HOUSE_ID = :house_id)
                FROM DUAL
            """, {"house_id": house_id})

            counts = cursor.fetchone()

    dependencies = dict(zip(
        (
            "Leases",
            "Residents",
            "Visitors",
            "Maintenance Bills",
            "Complaints",
            "Bookings"
        ),
        counts
    ))

    total_dependencies = sum(dependencies.values())
    has_dependencies = total_dependencies > 0

    # GET displays the confirmation page.
    # POST performs the deletion.
    if request.method == "POST":

        submitted_token = request.form.get("_csrf_token", "")

        if not hmac.compare_digest(
            session["house_csrf_token"],
            submitted_token
        ):
            abort(400, "Invalid form security token.")

        if has_dependencies:
            flash(
                "Cannot delete this house because related "
                "records exist.",
                "warning"
            )
            return redirect(url_for("houses_page"))

        try:
            with get_connection() as connection:
                with connection.cursor() as cursor:

                    cursor.execute("""
                        DELETE FROM HOUSE
                        WHERE HOUSE_ID = :house_id
                    """, {"house_id": house_id})

                    deleted_rows = cursor.rowcount

                    if deleted_rows == 1:
                        connection.commit()

            if deleted_rows == 0:
                abort(404)

            flash("House deleted successfully!", "success")
            return redirect(url_for("houses_page"))

        except oracledb.IntegrityError as exc:

            error_code = getattr(exc.args[0], "code", None)

            if error_code == 2292:
                flash(
                    "Deletion blocked: the house has "
                    "related database records.",
                    "warning"
                )
            else:
                app.logger.exception("House deletion failed")
                flash(
                    "Could not delete the house.",
                    "danger"
                )

            return redirect(url_for("houses_page"))

        except oracledb.DatabaseError:
            app.logger.exception("House deletion failed")

            flash(
                "Database error. House was not deleted.",
                "danger"
            )

            return redirect(url_for("houses_page"))

    return render_template(
        "house_delete.html",
        house_id=house_id,
        house=house,
        dependencies=dependencies,
        has_dependencies=has_dependencies,
        csrf_token=session["house_csrf_token"]
    )


# =========================================
# RESIDENT MANAGEMENT - READ
# =========================================

def fetch_residents():

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT
                    R.RESIDENT_ID,
                    R.FULL_NAME,
                    R.RELATION_TYPE,
                    R.CONTACT_NUMBER,
                    H.HOUSE_NO,
                    H.STREET_NUMBER,
                    H.BLOCK_NAME,

                    CASE
                        WHEN R.RELATION_TYPE = 'OWNER'
                        THEN O.FIRST_NAME || ' ' || O.LAST_NAME

                        WHEN R.RELATION_TYPE = 'TENANT'
                        THEN T.FULL_NAME

                        ELSE NULL
                    END AS LINKED_PERSON,

                    TO_CHAR(R.MOVE_IN_DATE, 'YYYY-MM-DD'),
                    TO_CHAR(R.MOVE_OUT_DATE, 'YYYY-MM-DD')

                FROM RESIDENT R

                JOIN HOUSE H
                    ON R.HOUSE_ID = H.HOUSE_ID

                LEFT JOIN OWNER O
                    ON R.OWNER_ID = O.OWNER_ID

                LEFT JOIN TENANT T
                    ON R.TENANT_ID = T.TENANT_ID

                ORDER BY R.RESIDENT_ID
            """)

            records = cursor.fetchall()

    residents = []

    for record in records:

        residents.append({
            "resident_id": record[0],
            "full_name": record[1],
            "relation_type": record[2],
            "contact_number": record[3],
            "house_no": record[4],
            "street_number": record[5],
            "block_name": record[6],
            "linked_person": record[7],
            "move_in_date": record[8],
            "move_out_date": record[9]
        })

    return residents


@app.route("/residents")
@require_access('residents', 'view')
def residents_page():

    residents = fetch_residents()

    return render_template(
        "residents.html",
        residents=residents
    )



# =========================================
# RESIDENT MANAGEMENT - CREATE
# =========================================

def fetch_resident_form_options():

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT h.HOUSE_ID,
                       h.HOUSE_NO,
                       h.STREET_NUMBER,
                       h.BLOCK_NAME,
                       TRIM(o.FIRST_NAME || ' ' || o.LAST_NAME),
                       o.CNIC_NUMBER,
                       o.MOBILE_NUMBER,
                       h.CONSTRUCTION_STATUS,
                       h.OCCUPANCY_STATUS,
                       CASE
                           WHEN EXISTS (
                               SELECT 1
                               FROM RESIDENT r
                               WHERE r.HOUSE_ID = h.HOUSE_ID
                                 AND r.MOVE_OUT_DATE IS NULL
                                 AND r.RELATION_TYPE IN ('OWNER', 'TENANT')
                           )
                           THEN 1
                           ELSE 0
                       END AS HAS_PRIMARY_RESIDENT,
                       (
                           SELECT MAX(l.TENANT_ID)
                           FROM LEASE l
                           WHERE l.HOUSE_ID = h.HOUSE_ID
                             AND l.LEASE_STATUS = 'ACTIVE'
                             AND TRUNC(SYSDATE) BETWEEN
                                 TRUNC(l.LEASE_START_DATE)
                                 AND TRUNC(l.LEASE_END_DATE)
                       ) AS ACTIVE_LEASE_TENANT_ID
                FROM HOUSE h
                LEFT JOIN OWNER o ON h.OWNER_ID = o.OWNER_ID
                ORDER BY h.BLOCK_NAME, h.STREET_NUMBER, h.HOUSE_NO
            """)

            houses = [
                {
                    "id": row[0],
                    "label": f"{row[1]}, Street {row[2]}, {row[3]}",
                    "owner_name": row[4] or "",
                    "owner_cnic": row[5] or "",
                    "owner_contact": row[6] or "",
                    "construction_status": row[7],
                    "occupancy_status": row[8],
                    "has_primary_resident": bool(row[9]),
                    "active_lease_tenant_id": row[10],
                }
                for row in cursor.fetchall()
            ]

            cursor.execute("""
                SELECT TENANT_ID, FULL_NAME, CNIC_NUMBER, CONTACT_NUMBER
                FROM TENANT
                ORDER BY FULL_NAME
            """)

            tenants = [
    {
        "id": row[0],
        "name": row[1] or "",
        "cnic": row[2] or "",
        "contact": row[3] or "",
    }
    for row in cursor.fetchall()
]
    return houses, tenants


@app.route("/residents/new", methods=["GET", "POST"])
@require_access('residents', 'full')
def register_resident():

    houses, tenants = fetch_resident_form_options()

    if "resident_csrf_token" not in session:
        session["resident_csrf_token"] = secrets.token_urlsafe(32)

    fields = (
        "full_name",
        "cnic_number",
        "contact_number",
        "relation_type",
        "house_id",
        "tenant_id",
        "move_in_date"
    )

    values = {
        field: request.form.get(field, "").strip()
        for field in fields
    }

    if request.method == "GET":
        values["move_in_date"] = date.today().isoformat()

    error = None

    if request.method == "POST":

        submitted_token = request.form.get("_csrf_token", "")

        if not hmac.compare_digest(
            session["resident_csrf_token"],
            submitted_token
        ):
            abort(400, "Invalid form security token.")

        cnic = values["cnic_number"].replace("-", "") or None
        role = values["relation_type"]

        house_ids = {
            str(house["id"]) for house in houses
        }

        tenant_ids = {
            str(tenant["id"]) for tenant in tenants
        }

        # Validate submitted information.
        if not _is_valid_name(values["full_name"], 100):
            error = "Full name may contain letters, spaces, hyphens and apostrophes only (maximum 100 characters)."

        elif cnic and not re.fullmatch(r"[0-9]{13}", cnic):
            error = "CNIC must contain 13 digits (hyphens are optional)."

        elif (values["contact_number"]
                and not _is_digits(values["contact_number"], 10, 15)):
            error = "Contact number must contain digits only (10 to 15 digits)."

        elif role not in {"OWNER", "TENANT", "FAMILY_MEMBER", "OTHER"}:
            error = "Choose a valid relationship type."

        elif values["house_id"] not in house_ids:
            error = "Choose a registered house."

        elif role == "TENANT" and values["tenant_id"] not in tenant_ids:
            error = "Choose a registered tenant."

        else:
            try:
                if not re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
                    values["move_in_date"]
                ):
                    raise ValueError

                move_date = date.fromisoformat(values["move_in_date"])

                if move_date > date.today():
                    error = "Move-in date cannot be in the future."

            except ValueError:
                error = "Enter a valid move-in date in YYYY-MM-DD format."

        if error is None:

            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:

                        house_id = int(values["house_id"])

                        # Lock the selected house while registering.
                        cursor.execute("""
                            SELECT OWNER_ID, CONSTRUCTION_STATUS
                            FROM HOUSE
                            WHERE HOUSE_ID = :id
                            FOR UPDATE
                        """, {"id": house_id})

                        house_row = cursor.fetchone()

                        if house_row is None:
                            error = "Selected house no longer exists."

                        elif house_row[1] != "HOUSE":
                            error = "The selected house must be fully constructed."

                        else:
                            house_owner_id = house_row[0]

                            cursor.execute("""
                                SELECT COUNT(*)
                                FROM RESIDENT
                                WHERE HOUSE_ID = :id
                                  AND MOVE_OUT_DATE IS NULL
                                  AND RELATION_TYPE IN ('OWNER', 'TENANT')
                            """, {"id": house_id})

                            primary_count = cursor.fetchone()[0]

                            owner_id = None
                            tenant_id = None

                            # NEW: the same person cannot be an active
                            # resident of two houses at the same time.
                            active_elsewhere = None

                            if cnic:
                                cursor.execute("""
                                    SELECT H.HOUSE_NO, H.STREET_NUMBER,
                                           H.BLOCK_NAME
                                    FROM RESIDENT R
                                    JOIN HOUSE H
                                        ON H.HOUSE_ID = R.HOUSE_ID
                                    WHERE REPLACE(R.CNIC_NUMBER, '-', '') = :cnic
                                      AND R.MOVE_OUT_DATE IS NULL
                                """, {"cnic": cnic})

                                active_elsewhere = cursor.fetchone()

                            if active_elsewhere:
                                error = (
                                    "This person is already an active "
                                    "resident of house %s, street %s, %s. "
                                    "Record their move-out first."
                                    % tuple(active_elsewhere)
                                )

                            elif role in {"OWNER", "TENANT"} and primary_count:
                                error = (
                                    "This house already has an active "
                                    "primary resident."
                                )

                            elif role not in {"OWNER","TENANT"}:
                                error = "Relation Type must br OWNER or TENANT"

                            elif role == "OWNER":

                                # Owner is determined by the selected house.
                                owner_id = house_owner_id

                                cursor.execute("""
                                    SELECT FIRST_NAME || ' ' || LAST_NAME,
                                           CNIC_NUMBER
                                    FROM OWNER
                                    WHERE OWNER_ID = :id
                                """, {"id": owner_id})

                                person = cursor.fetchone()

                                # An owner must not move in during
                                # an active lease term.
                                cursor.execute("""
                                    SELECT COUNT(*)
                                    FROM LEASE
                                    WHERE HOUSE_ID = :id
                                      AND LEASE_STATUS = 'ACTIVE'
                                      AND TRUNC(SYSDATE) BETWEEN
                                          TRUNC(LEASE_START_DATE)
                                          AND TRUNC(LEASE_END_DATE)
                                """, {"id": house_id})

                                active_lease = cursor.fetchone()[0]

                                if active_lease:
                                    error = (
                                        "An active lease currently "
                                        "exists for this house."
                                    )

                                elif (
                                    person is None
                                    or not cnic
                                    or " ".join(
                                        values["full_name"].upper().split()
                                    ) != " ".join(
                                        person[0].upper().split()
                                    )
                                    or cnic != person[1].replace("-", "")
                                ):
                                    error = (
                                        "Name and CNIC must match "
                                        "the house's registered owner."
                                    )

                            elif role == "TENANT":

                                tenant_id = int(values["tenant_id"])

                                cursor.execute("""
                                    SELECT FULL_NAME, CNIC_NUMBER
                                    FROM TENANT
                                    WHERE TENANT_ID = :id
                                """, {"id": tenant_id})

                                person = cursor.fetchone()

                                cursor.execute("""
                                    SELECT COUNT(*)
                                    FROM LEASE
                                    WHERE HOUSE_ID = :house_id
                                      AND TENANT_ID = :tenant_id
                                      AND LEASE_STATUS = 'ACTIVE'
                                      AND TRUNC(SYSDATE) BETWEEN
                                          TRUNC(LEASE_START_DATE)
                                          AND TRUNC(LEASE_END_DATE)
                                """, {
                                    "house_id": house_id,
                                    "tenant_id": tenant_id
                                })

                                active_lease = cursor.fetchone()[0]

                                if not active_lease:
                                    error = (
                                        "The tenant must have a current "
                                        "ACTIVE lease for this house."
                                    )

                                elif (
                                    person is None
                                    or not cnic
                                    or " ".join(
                                        values["full_name"].upper().split()
                                    ) != " ".join(
                                        person[0].upper().split()
                                    )
                                    or cnic != person[1].replace("-", "")
                                ):
                                    error = (
                                        "Name and CNIC must match "
                                        "the selected registered tenant."
                                    )

                            if error is None:

                                cursor.execute("""
                                    INSERT INTO RESIDENT (
                                        RESIDENT_ID,
                                        FULL_NAME,
                                        CNIC_NUMBER,
                                        CONTACT_NUMBER,
                                        RELATION_TYPE,
                                        MOVE_IN_DATE,
                                        HOUSE_ID,
                                        OWNER_ID,
                                        TENANT_ID
                                    )
                                    VALUES (
                                        SEQ_RESIDENT_ID.NEXTVAL,
                                        :name,
                                        :cnic,
                                        :phone,
                                        :role,
                                        TO_DATE(:move_date, 'YYYY-MM-DD'),
                                        :house_id,
                                        :owner_id,
                                        :tenant_id
                                    )
                                """, {
                                    "name": values["full_name"],
                                    "cnic": cnic,
                                    "phone": values["contact_number"] or None,
                                    "role": role,
                                    "move_date": values["move_in_date"],
                                    "house_id": house_id,
                                    "owner_id": owner_id,
                                    "tenant_id": tenant_id
                                })

                                # Synchronize occupancy for primary residents.
                                if role in {"OWNER", "TENANT"}:

                                    status = (
                                        "OWNER-OCCUPIED"
                                        if role == "OWNER"
                                        else "TENANT-OCCUPIED"
                                    )

                                    cursor.execute("""
                                        UPDATE HOUSE
                                        SET OCCUPANCY_STATUS = :status
                                        WHERE HOUSE_ID = :house_id
                                    """, {
                                        "status": status,
                                        "house_id": house_id
                                    })

                                connection.commit()

                if error is None:
                    flash("Resident registered successfully!", "success")
                    return redirect(url_for("residents_page"))

            except oracledb.IntegrityError as exc:

                code = getattr(exc.args[0], "code", None)

                if code == 1:
                    # NEW: tell the two unique rules apart.
                    if "UQ_RESIDENT_ACTIVE_CNIC" in str(exc):
                        error = (
                            "This CNIC already belongs to another "
                            "active resident."
                        )
                    else:
                        error = (
                            "Duplicate resident ID. "
                            "Check the existing records and sequence."
                        )

                elif code == 2291:
                    error = (
                        "A linked house, owner, or tenant "
                        "no longer exists."
                    )

                else:
                    app.logger.exception("Resident registration failed")
                    error = "Could not register the resident."

            except oracledb.DatabaseError:
                app.logger.exception("Resident registration failed")
                error = "Database error. Resident was not registered."

    return render_template(
        "resident_form.html",
        values=values,
        houses=houses,
        tenants=tenants,
        error=error,
        csrf_token=session["resident_csrf_token"]
    )

# =========================================
# RESIDENT MANAGEMENT - UPDATE
# =========================================

def fetch_resident_for_edit(resident_id):
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT R.FULL_NAME,
                       R.CNIC_NUMBER,
                       R.CONTACT_NUMBER,
                       R.RELATION_TYPE,
                       R.HOUSE_ID,
                       TO_CHAR(R.MOVE_IN_DATE, 'YYYY-MM-DD'),
                       TO_CHAR(R.MOVE_OUT_DATE, 'YYYY-MM-DD'),
                       H.HOUSE_NO,
                       H.STREET_NUMBER,
                       H.BLOCK_NAME
                FROM RESIDENT R
                JOIN HOUSE H ON R.HOUSE_ID = H.HOUSE_ID
                WHERE R.RESIDENT_ID = :resident_id
            """, {"resident_id": resident_id})

            row = cursor.fetchone()

    if row is None:
        return None

    return {
        "full_name": row[0],
        "cnic_number": row[1],
        "contact_number": row[2],
        "relation_type": row[3],
        "house_id": row[4],
        "move_in_date": row[5],
        "move_out_date": row[6],
        "house_label": f"House {row[7]}, Street {row[8]}, {row[9]}"
    }


@app.route("/residents/<int:resident_id>/edit", methods=["GET", "POST"])
@require_access('residents', 'full')
def edit_resident(resident_id):

    resident = fetch_resident_for_edit(resident_id)

    if resident is None:
        abort(404)

    if "resident_csrf_token" not in session:
        session["resident_csrf_token"] = secrets.token_urlsafe(32)

    editable_identity = resident["relation_type"] in {
        "FAMILY_MEMBER", "OTHER"
    }

    values = {
        "full_name": resident["full_name"],
        "cnic_number": resident["cnic_number"] or "",
        "contact_number": resident["contact_number"] or "",
        "move_out_date": resident["move_out_date"] or ""
    }

    error = None

    if request.method == "POST":

        submitted_token = request.form.get("_csrf_token", "")

        if not hmac.compare_digest(
            session["resident_csrf_token"],
            submitted_token
        ):
            abort(400, "Invalid form security token.")

        values["contact_number"] = request.form.get(
            "contact_number", ""
        ).strip()

        values["move_out_date"] = request.form.get(
            "move_out_date", ""
        ).strip()

        if editable_identity:
            values["full_name"] = request.form.get(
                "full_name", ""
            ).strip()

            values["cnic_number"] = request.form.get(
                "cnic_number", ""
            ).strip()

        cnic = values["cnic_number"].replace("-", "") or None
        move_out = values["move_out_date"]

        # Validate editable fields.
        if editable_identity and not _is_valid_name(values["full_name"], 100):
            error = "Full name may contain letters, spaces, hyphens and apostrophes only (maximum 100 characters)."

        elif editable_identity and values["cnic_number"] and not re.fullmatch(
            r"(?:[0-9]{13}|[0-9]{5}-[0-9]{7}-[0-9])",
            values["cnic_number"]
        ):
            error = "CNIC must have 13 digits (optional standard hyphens)."

        elif (values["contact_number"]
                and not _is_digits(values["contact_number"], 10, 15)):
            error = "Contact number must contain digits only (10 to 15 digits)."

        elif (
            resident["move_out_date"]
            and move_out != resident["move_out_date"]
        ):
            error = "A recorded move-out date cannot be changed or cleared."

        elif move_out:
            try:
                if not re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
                    move_out
                ):
                    raise ValueError("Invalid date format")

                parsed_date = date.fromisoformat(move_out)
                move_in_date = date.fromisoformat(
                    resident["move_in_date"]
                )

                if (
                    parsed_date < move_in_date
                    or parsed_date > date.today()
                ):
                    error = "Move-out must be between move-in and today."

            except ValueError:
                error = "Move-out date must be a valid YYYY-MM-DD date."

        if error is None:
            try:
                with get_connection() as connection:
                    with connection.cursor() as cursor:

                        # Use the same house lock as registration.
                        cursor.execute("""
                            SELECT HOUSE_ID
                            FROM HOUSE
                            WHERE HOUSE_ID = :house_id
                            FOR UPDATE
                        """, {"house_id": resident["house_id"]})

                        if cursor.fetchone() is None:
                            error = "The assigned house no longer exists."

                        else:
                            cursor.execute("""
                                SELECT RELATION_TYPE,
                                       HOUSE_ID,
                                       TO_CHAR(
                                           MOVE_OUT_DATE,
                                           'YYYY-MM-DD'
                                       )
                                FROM RESIDENT
                                WHERE RESIDENT_ID = :resident_id
                                FOR UPDATE
                            """, {"resident_id": resident_id})

                            current = cursor.fetchone()

                            if current is None or (
                                current[0] != resident["relation_type"]
                                or current[1] != resident["house_id"]
                                or current[2] != resident["move_out_date"]
                            ):
                                error = (
                                    "Resident details changed. "
                                    "Reload and try again."
                                )

                            new_move_out = bool(
                                move_out
                                and not resident["move_out_date"]
                            )

                            primary = resident["relation_type"] in {
                                "OWNER", "TENANT"
                            }

                            # A primary resident cannot leave active
                            # family members or others behind.
                            if error is None and new_move_out and primary:

                                cursor.execute("""
                                    SELECT COUNT(*)
                                    FROM RESIDENT
                                    WHERE HOUSE_ID = :house_id
                                      AND RESIDENT_ID <> :resident_id
                                      AND MOVE_OUT_DATE IS NULL
                                """, {
                                    "house_id": resident["house_id"],
                                    "resident_id": resident_id
                                })

                                if cursor.fetchone()[0] > 0:
                                    error = (
                                        "Move out the other active residents "
                                        "of this house first."
                                    )

                            if error is None:

                                cursor.execute("""
                                    UPDATE RESIDENT
                                    SET FULL_NAME = :full_name,
                                        CNIC_NUMBER = :cnic,
                                        CONTACT_NUMBER = :contact,
                                        MOVE_OUT_DATE = TO_DATE(
                                            :move_out, 'YYYY-MM-DD'
                                        )
                                    WHERE RESIDENT_ID = :resident_id
                                """, {
                                    "full_name": values["full_name"],
                                    "cnic": cnic,
                                    "contact":
                                        values["contact_number"] or None,
                                    "move_out": move_out or None,
                                    "resident_id": resident_id
                                })

                                # The last primary resident has moved out.
                                if primary and new_move_out:
                                    cursor.execute("""
                                        UPDATE HOUSE
                                        SET OCCUPANCY_STATUS = 'VACANT'
                                        WHERE HOUSE_ID = :house_id
                                    """, {
                                        "house_id": resident["house_id"]
                                    })

                                connection.commit()

                if error is None:
                    flash("Resident updated successfully!", "success")
                    return redirect(url_for("residents_page"))

            except oracledb.IntegrityError as exc:
                code = getattr(exc.args[0], "code", None)

                if code == 1:
                    error = "This CNIC is already used by another resident."
                else:
                    app.logger.exception("Resident update failed")
                    error = "Could not update the resident."

            except oracledb.DatabaseError:
                app.logger.exception("Resident update failed")
                error = "Database error. Resident was not updated."

    return render_template(
        "resident_edit.html",
        resident_id=resident_id,
        resident=resident,
        values=values,
        editable_identity=editable_identity,
        today=date.today().isoformat(),
        error=error,
        csrf_token=session["resident_csrf_token"]
    )


# =========================================
# RESIDENT MANAGEMENT - DELETE
# =========================================

def fetch_resident_for_delete(resident_id):

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT
                    R.FULL_NAME,
                    R.RELATION_TYPE,
                    R.HOUSE_ID,
                    H.HOUSE_NO,
                    H.STREET_NUMBER,
                    H.BLOCK_NAME,
                    TO_CHAR(R.MOVE_OUT_DATE, 'YYYY-MM-DD'),
                    (
                        SELECT COUNT(*)
                        FROM VEHICLE V
                        WHERE V.RESIDENT_ID = R.RESIDENT_ID
                    ) AS VEHICLE_COUNT

                FROM RESIDENT R
                JOIN HOUSE H
                    ON R.HOUSE_ID = H.HOUSE_ID

                WHERE R.RESIDENT_ID = :resident_id
            """, {
                "resident_id": resident_id
            })

            row = cursor.fetchone()

    if row is None:
        return None

    return {
        "full_name": row[0],
        "relation_type": row[1],
        "house_id": row[2],
        "house_no": row[3],
        "street_number": row[4],
        "block_name": row[5],
        "move_out_date": row[6],
        "vehicle_count": row[7]
    }


@app.route(
    "/residents/<int:resident_id>/delete",
    methods=["GET", "POST"]
)
@require_access('residents', 'full')
def delete_resident(resident_id):

    resident = fetch_resident_for_delete(resident_id)

    if resident is None:
        abort(404)

    if "resident_csrf_token" not in session:
        session["resident_csrf_token"] = secrets.token_urlsafe(32)

    # GET: Display the confirmation page.
    if request.method == "GET":

        can_delete = (
            resident["move_out_date"] is not None
            and resident["vehicle_count"] == 0
        )

        return render_template(
            "resident_delete.html",
            resident_id=resident_id,
            resident=resident,
            can_delete=can_delete,
            csrf_token=session["resident_csrf_token"]
        )

    # POST: Validate the form security token.
    submitted_token = request.form.get("_csrf_token", "")

    if not hmac.compare_digest(
        session["resident_csrf_token"],
        submitted_token
    ):
        abort(400, "Invalid form security token.")

    error = None
    deleted_rows = 0

    try:
        with get_connection() as connection:
            with connection.cursor() as cursor:

                # First, identify the resident's house.
                cursor.execute("""
                    SELECT HOUSE_ID
                    FROM RESIDENT
                    WHERE RESIDENT_ID = :resident_id
                """, {
                    "resident_id": resident_id
                })

                house_row = cursor.fetchone()

                if house_row is None:
                    abort(404)

                house_id = house_row[0]

                # Lock the house first, consistent with
                # our Resident CREATE and UPDATE routes.
                cursor.execute("""
                    SELECT HOUSE_ID
                    FROM HOUSE
                    WHERE HOUSE_ID = :house_id
                    FOR UPDATE
                """, {
                    "house_id": house_id
                })

                if cursor.fetchone() is None:
                    abort(404)

                # Lock the resident and recheck move-out.
                cursor.execute("""
                    SELECT MOVE_OUT_DATE
                    FROM RESIDENT
                    WHERE RESIDENT_ID = :resident_id
                    FOR UPDATE
                """, {
                    "resident_id": resident_id
                })

                current = cursor.fetchone()

                if current is None:
                    abort(404)

                # Repeat the dependency check at POST time.
                cursor.execute("""
                    SELECT COUNT(*)
                    FROM VEHICLE
                    WHERE RESIDENT_ID = :resident_id
                """, {
                    "resident_id": resident_id
                })

                vehicle_count = cursor.fetchone()[0]

                if current[0] is None:
                    error = (
                        "This resident is still active. "
                        "Record a move-out date before deletion."
                    )

                elif vehicle_count > 0:
                    error = (
                        "Cannot delete this resident because "
                        "registered vehicles are linked to them."
                    )

                else:
                    cursor.execute("""
                        DELETE FROM RESIDENT
                        WHERE RESIDENT_ID = :resident_id
                          AND MOVE_OUT_DATE IS NOT NULL
                    """, {
                        "resident_id": resident_id
                    })

                    deleted_rows = cursor.rowcount

                    if deleted_rows == 1:
                        connection.commit()

    except oracledb.IntegrityError as exc:

        error_code = getattr(exc.args[0], "code", None)

        if error_code == 2292:
            error = (
                "Deletion blocked because another database "
                "record references this resident."
            )
        else:
            app.logger.exception("Resident deletion failed")
            error = "Could not delete the resident."

    except oracledb.DatabaseError:

        app.logger.exception("Resident deletion failed")
        error = "Database error. Resident was not deleted."

    if error is not None:
        flash(error, "warning")
        return redirect(url_for("residents_page"))

    if deleted_rows == 0:
        abort(404)

    flash("Resident deleted successfully!", "success")
    return redirect(url_for("residents_page"))


# =========================================
# TENANT MANAGEMENT - READ
# =========================================

def fetch_tenants():

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT
                    T.TENANT_ID,
                    T.FULL_NAME,
                    T.CONTACT_NUMBER,
                    NVL(T.FAMILY_MEMBERS_COUNT, 0),
                    TO_CHAR(
                        T.REGISTRATION_DATE,
                        'YYYY-MM-DD'
                    ),

                    (
                        SELECT COUNT(*)
                        FROM LEASE L
                        WHERE L.TENANT_ID = T.TENANT_ID
                    ) AS LEASE_COUNT

                FROM TENANT T

                ORDER BY T.TENANT_ID
            """)

            records = cursor.fetchall()

    tenants = []

    for record in records:

        tenants.append({
            "tenant_id": record[0],
            "full_name": record[1],
            "contact_number": record[2],
            "family_members_count": record[3],
            "registration_date": record[4],
            "lease_count": record[5]
        })

    return tenants


@app.route("/tenants")
@require_access('tenants', 'view')
def tenants_page():

    tenants = fetch_tenants()

    return render_template(
        "tenants.html",
        tenants=tenants
    )


# =========================================
# TENANT MANAGEMENT - CREATE
# =========================================

@app.route("/tenants/new", methods=["GET", "POST"])
@require_access('tenants', 'full')
def register_tenant():

    # Generate a security token for this form.
    if "tenant_csrf_token" not in session:
        session["tenant_csrf_token"] = secrets.token_urlsafe(32)

    fields = (
        "full_name",
        "cnic_number",
        "contact_number",
        "family_members_count"
    )

    values = {
        field: request.form.get(field, "").strip()
        for field in fields
    }

    if request.method == "GET":
        values["family_members_count"] = "0"

    error = None

    if request.method == "POST":

        # ---------------------------------
        # CSRF VALIDATION
        # ---------------------------------

        submitted_token = request.form.get("_csrf_token", "")

        if not hmac.compare_digest(
            session["tenant_csrf_token"],
            submitted_token
        ):
            abort(400, "Invalid form security token.")

        # Normalize CNIC before storing.
        cnic = values["cnic_number"].replace("-", "")

        # ---------------------------------
        # INPUT VALIDATION
        # ---------------------------------

        if not _is_valid_name(values["full_name"], 100):
            error = ("Full name may contain letters, spaces, "
                     "hyphens and apostrophes only "
                     "(maximum 100 characters).")

        elif not re.fullmatch(
            r"(?:[0-9]{13}|[0-9]{5}-[0-9]{7}-[0-9])",
            values["cnic_number"]
        ):
            error = (
                "Enter a valid 13-digit CNIC, "
                "with or without standard hyphens."
            )

        elif values["contact_number"] and not _is_digits(values["contact_number"], 10, 15):
            error = "Contact number must contain digits only (10 to 15 digits)."

        elif not re.fullmatch(
            r"[0-9]{1,3}",
            values["family_members_count"]
        ):
            error = (
                "Family members count must be "
                "a whole number from 0 to 999."
            )

        # ---------------------------------
        # DATABASE INSERT
        # ---------------------------------

        if error is None:

            try:

                with get_connection() as connection:
                    with connection.cursor() as cursor:

                        # Check existing CNIC values,
                        # including previously stored
                        # hyphenated CNIC numbers.
                        cursor.execute("""
                            SELECT COUNT(*)
                            FROM TENANT
                            WHERE REPLACE(
                                CNIC_NUMBER, '-', ''
                            ) = :cnic
                        """, {
                            "cnic": cnic
                        })

                        existing_count = cursor.fetchone()[0]

                        if existing_count > 0:
                            error = (
                                "A tenant with this CNIC "
                                "is already registered."
                            )

                        else:

                            cursor.execute("""
                                INSERT INTO TENANT (
                                    TENANT_ID,
                                    FULL_NAME,
                                    CNIC_NUMBER,
                                    CONTACT_NUMBER,
                                    FAMILY_MEMBERS_COUNT
                                )
                                VALUES (
                                    SEQ_TENANT_ID.NEXTVAL,
                                    :full_name,
                                    :cnic_number,
                                    :contact_number,
                                    :family_count
                                )
                            """, {
                                "full_name": values["full_name"],
                                "cnic_number": cnic,
                                "contact_number":
                                    values["contact_number"] or None,
                                "family_count":
                                    int(values["family_members_count"])
                            })

                            connection.commit()

                if error is None:

                    flash(
                        "Tenant registered successfully!",
                        "success"
                    )

                    return redirect(url_for("tenants_page"))

            except oracledb.IntegrityError as exc:

                error_code = getattr(exc.args[0], "code", None)

                if error_code == 1:
                    error = (
                        "Duplicate CNIC or tenant ID. "
                        "Check existing records and the sequence."
                    )

                else:
                    app.logger.exception(
                        "Tenant registration failed"
                    )
                    error = "Could not register the tenant."

            except oracledb.DatabaseError:

                app.logger.exception(
                    "Tenant registration failed"
                )

                error = (
                    "Database error. "
                    "Tenant was not registered."
                )

    return render_template(
        "tenant_form.html",
        values=values,
        error=error,
        csrf_token=session["tenant_csrf_token"]
    )


# =========================================
# TENANT MANAGEMENT - UPDATE
# =========================================

def fetch_tenant_for_edit(tenant_id):

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT
                    T.FULL_NAME,
                    T.CNIC_NUMBER,
                    T.CONTACT_NUMBER,
                    NVL(T.FAMILY_MEMBERS_COUNT, 0),
                    TO_CHAR(
                        T.REGISTRATION_DATE,
                        'YYYY-MM-DD'
                    ),
                    (
                        SELECT COUNT(*)
                        FROM RESIDENT R
                        WHERE R.TENANT_ID = T.TENANT_ID
                    ) AS RESIDENT_COUNT,
                    (
                        SELECT COUNT(*)
                        FROM LEASE L
                        WHERE L.TENANT_ID = T.TENANT_ID
                    ) AS LEASE_COUNT

                FROM TENANT T
                WHERE T.TENANT_ID = :tenant_id
            """, {"tenant_id": tenant_id})

            row = cursor.fetchone()

    if row is None:
        return None

    return {
        "full_name": row[0],
        "cnic_number": row[1],
        "contact_number": row[2],
        "family_members_count": row[3],
        "registration_date": row[4],
        "resident_count": row[5],
        "lease_count": row[6]
    }


@app.route("/tenants/<int:tenant_id>/edit", methods=["GET", "POST"])
@require_access('tenants', 'full')
def edit_tenant(tenant_id):

    tenant = fetch_tenant_for_edit(tenant_id)

    if tenant is None:
        abort(404)

    if "tenant_csrf_token" not in session:
        session["tenant_csrf_token"] = secrets.token_urlsafe(32)

    values = {
        "full_name": tenant["full_name"],
        "cnic_number": tenant["cnic_number"],
        "contact_number": tenant["contact_number"] or "",
        "family_members_count":
            str(tenant["family_members_count"])
    }

    error = None

    if request.method == "POST":

        submitted_token = request.form.get("_csrf_token", "")

        if not hmac.compare_digest(
            session["tenant_csrf_token"],
            submitted_token
        ):
            abort(400, "Invalid form security token.")

        fields = (
            "full_name",
            "cnic_number",
            "contact_number",
            "family_members_count"
        )

        values = {
            field: request.form.get(field, "").strip()
            for field in fields
        }

        cnic = values["cnic_number"].replace("-", "")

        # ---------------------------------
        # INPUT VALIDATION
        # ---------------------------------

        if not _is_valid_name(values["full_name"], 100):
            error = ("Full name may contain letters, spaces, "
                     "hyphens and apostrophes only "
                     "(maximum 100 characters).")

        elif not re.fullmatch(
            r"(?:[0-9]{13}|[0-9]{5}-[0-9]{7}-[0-9])",
            values["cnic_number"]
        ):
            error = (
                "CNIC must contain 13 digits "
                "with optional standard hyphens."
            )

        elif values["contact_number"] and not _is_digits(values["contact_number"], 10, 15):
            error = "Contact number must contain digits only (10 to 15 digits)."

        elif not re.fullmatch(
            r"[0-9]{1,3}",
            values["family_members_count"]
        ):
            error = (
                "Family members count must be "
                "between 0 and 999."
            )

        # ---------------------------------
        # DATABASE UPDATE
        # ---------------------------------

        if error is None:

            try:
                updated_rows = 0

                with get_connection() as connection:
                    with connection.cursor() as cursor:

                        # Lock the tenant while updating.
                        cursor.execute("""
                            SELECT FULL_NAME, CNIC_NUMBER
                            FROM TENANT
                            WHERE TENANT_ID = :tenant_id
                            FOR UPDATE
                        """, {"tenant_id": tenant_id})

                        current = cursor.fetchone()

                        if current is None:
                            abort(404)

                        # Recheck linked residents.
                        cursor.execute("""
                            SELECT COUNT(*)
                            FROM RESIDENT
                            WHERE TENANT_ID = :tenant_id
                        """, {"tenant_id": tenant_id})

                        resident_count = cursor.fetchone()[0]

                        original_name = current[0]
                        original_cnic = current[1]
                        original_normalized_cnic = (
                            original_cnic.replace("-", "")
                        )

                        # Linked resident identities are protected.
                        if resident_count > 0:

                            if (
                                values["full_name"] != original_name
                                or cnic != original_normalized_cnic
                            ):
                                error = (
                                    "Cannot change name or CNIC "
                                    "while resident records are linked."
                                )

                            new_name = original_name
                            new_cnic = original_cnic

                        else:
                            new_name = values["full_name"]
                            new_cnic = cnic

                        # Check for duplicate normalized CNIC
                        # when the tenant's CNIC is changing.
                        if (
                            error is None
                            and new_cnic.replace("-", "")
                                != original_normalized_cnic
                        ):

                            cursor.execute("""
                                SELECT COUNT(*)
                                FROM TENANT
                                WHERE TENANT_ID <> :tenant_id
                                  AND REPLACE(
                                      CNIC_NUMBER, '-', ''
                                  ) = :cnic
                            """, {
                                "tenant_id": tenant_id,
                                "cnic": new_cnic
                            })

                            if cursor.fetchone()[0] > 0:
                                error = (
                                    "Another tenant already uses "
                                    "this CNIC."
                                )

                        if error is None:

                            cursor.execute("""
                                UPDATE TENANT
                                SET FULL_NAME = :full_name,
                                    CNIC_NUMBER = :cnic_number,
                                    CONTACT_NUMBER = :contact_number,
                                    FAMILY_MEMBERS_COUNT = :family_count
                                WHERE TENANT_ID = :tenant_id
                            """, {
                                "full_name": new_name,
                                "cnic_number": new_cnic,
                                "contact_number":
                                    values["contact_number"] or None,
                                "family_count":
                                    int(values["family_members_count"]),
                                "tenant_id": tenant_id
                            })

                            updated_rows = cursor.rowcount

                            if updated_rows == 1:
                                connection.commit()

                if error is None:

                    if updated_rows == 0:
                        abort(404)

                    flash(
                        "Tenant updated successfully!",
                        "success"
                    )

                    return redirect(url_for("tenants_page"))

            except oracledb.IntegrityError as exc:

                error_code = getattr(exc.args[0], "code", None)

                if error_code == 1:
                    error = (
                        "This CNIC is already used "
                        "by another tenant."
                    )

                else:
                    app.logger.exception("Tenant update failed")
                    error = "Could not update the tenant."

            except oracledb.DatabaseError:

                app.logger.exception("Tenant update failed")
                error = "Database error. Tenant was not updated."

    return render_template(
        "tenant_edit.html",
        tenant_id=tenant_id,
        tenant=tenant,
        values=values,
        error=error,
        csrf_token=session["tenant_csrf_token"]
    )


# =========================================
# TENANT MANAGEMENT - DELETE
# =========================================

def fetch_tenant_for_delete(tenant_id):

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT
                    T.FULL_NAME,
                    T.CONTACT_NUMBER,

                    (SELECT COUNT(*)
                     FROM LEASE L
                     WHERE L.TENANT_ID = T.TENANT_ID),

                    (SELECT COUNT(*)
                     FROM RESIDENT R
                     WHERE R.TENANT_ID = T.TENANT_ID)

                FROM TENANT T
                WHERE T.TENANT_ID = :tenant_id
            """, {
                "tenant_id": tenant_id
            })

            row = cursor.fetchone()

    if row is None:
        return None

    return {
        "full_name": row[0],
        "contact_number": row[1],
        "lease_count": row[2],
        "resident_count": row[3]
    }


@app.route(
    "/tenants/<int:tenant_id>/delete",
    methods=["GET", "POST"]
)
@require_access('tenants', 'full')
def delete_tenant(tenant_id):

    tenant = fetch_tenant_for_delete(tenant_id)

    if tenant is None:
        abort(404)

    # Create a CSRF token if one does not exist.
    if "tenant_csrf_token" not in session:
        session["tenant_csrf_token"] = secrets.token_urlsafe(32)

    has_dependencies = (
        tenant["lease_count"] > 0
        or tenant["resident_count"] > 0
    )

    # GET: Show the confirmation page.
    if request.method == "GET":

        return render_template(
            "tenant_delete.html",
            tenant_id=tenant_id,
            tenant=tenant,
            has_dependencies=has_dependencies,
            csrf_token=session["tenant_csrf_token"]
        )

    # POST: Validate the security token.
    submitted_token = request.form.get(
        "_csrf_token", ""
    )

    if not hmac.compare_digest(
        session["tenant_csrf_token"],
        submitted_token
    ):
        abort(400, "Invalid form security token.")

    deleted_rows = 0
    error = None

    try:

        with get_connection() as connection:
            with connection.cursor() as cursor:

                # Lock the tenant before deleting.
                cursor.execute("""
                    SELECT TENANT_ID
                    FROM TENANT
                    WHERE TENANT_ID = :tenant_id
                    FOR UPDATE
                """, {
                    "tenant_id": tenant_id
                })

                if cursor.fetchone() is None:
                    abort(404)

                # Recheck dependencies during POST.
                cursor.execute("""
                    SELECT

                        (SELECT COUNT(*)
                         FROM LEASE
                         WHERE TENANT_ID = :tenant_id),

                        (SELECT COUNT(*)
                         FROM RESIDENT
                         WHERE TENANT_ID = :tenant_id)

                    FROM DUAL
                """, {
                    "tenant_id": tenant_id
                })

                lease_count, resident_count = (
                    cursor.fetchone()
                )

                if lease_count > 0 or resident_count > 0:

                    error = (
                        "Cannot delete this tenant because "
                        "lease or resident records exist."
                    )

                else:

                    cursor.execute("""
                        DELETE FROM TENANT
                        WHERE TENANT_ID = :tenant_id
                    """, {
                        "tenant_id": tenant_id
                    })

                    deleted_rows = cursor.rowcount

                    if deleted_rows == 1:
                        connection.commit()

    except oracledb.IntegrityError as exc:

        error_code = getattr(
            exc.args[0], "code", None
        )

        if error_code == 2292:

            error = (
                "Deletion blocked because another "
                "database record references this tenant."
            )

        else:

            app.logger.exception(
                "Tenant deletion failed"
            )

            error = "Could not delete the tenant."

    except oracledb.DatabaseError:

        app.logger.exception(
            "Tenant deletion failed"
        )

        error = (
            "Database error. "
            "Tenant was not deleted."
        )

    if error is not None:

        flash(error, "warning")
        return redirect(url_for("tenants_page"))

    if deleted_rows == 0:
        abort(404)

    flash(
        "Tenant deleted successfully!",
        "success"
    )

    return redirect(url_for("tenants_page"))


# =========================================
# LEASE MANAGEMENT - READ
# =========================================

def fetch_leases():

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT
                    L.LEASE_ID,

                    H.HOUSE_NO,
                    H.STREET_NUMBER,
                    H.BLOCK_NAME,

                    T.FULL_NAME,

                    TO_CHAR(
                        L.LEASE_START_DATE,
                        'YYYY-MM-DD'
                    ),

                    TO_CHAR(
                        L.LEASE_END_DATE,
                        'YYYY-MM-DD'
                    ),

                    L.RENT_AMOUNT,
                    L.POLICE_VERIFICATION_STATUS,
                    L.LEASE_STATUS

                FROM LEASE L

                JOIN HOUSE H
                    ON L.HOUSE_ID = H.HOUSE_ID

                JOIN TENANT T
                    ON L.TENANT_ID = T.TENANT_ID

                ORDER BY L.LEASE_ID
            """)

            records = cursor.fetchall()

    leases = []

    for record in records:

        leases.append({
            "lease_id": record[0],
            "house_no": record[1],
            "street_number": record[2],
            "block_name": record[3],
            "tenant_name": record[4],
            "start_date": record[5],
            "end_date": record[6],
            "rent_amount": record[7],
            "police_status": record[8],
            "lease_status": record[9]
        })

    return leases


@app.route("/leases")
@require_access('leases', 'view')
def leases_page():

    leases = fetch_leases()

    return render_template(
        "leases.html",
        leases=leases
    )


# =========================================
# LEASE MANAGEMENT - CREATE
# =========================================

def fetch_lease_form_options():

    with get_connection() as connection:
        with connection.cursor() as cursor:

            # Fetch eligible houses for a new lease.
            cursor.execute("""
                SELECT
                    H.HOUSE_ID,
                    H.HOUSE_NO,
                    H.STREET_NUMBER,
                    H.BLOCK_NAME,
                    H.OCCUPANCY_STATUS
                FROM HOUSE H
                WHERE H.CONSTRUCTION_STATUS = 'HOUSE'
                  AND H.OCCUPANCY_STATUS = 'VACANT'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM LEASE L
                      WHERE L.HOUSE_ID = H.HOUSE_ID
                        AND L.LEASE_STATUS = 'ACTIVE'
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM RESIDENT R
                      WHERE R.HOUSE_ID = H.HOUSE_ID
                        AND R.MOVE_OUT_DATE IS NULL
                  )
                ORDER BY H.BLOCK_NAME,
                         H.STREET_NUMBER,
                         H.HOUSE_NO
            """)

            house_records = cursor.fetchall()

            # Fetch registered tenants.
            cursor.execute("""
                SELECT TENANT_ID, FULL_NAME
                FROM TENANT
                ORDER BY FULL_NAME, TENANT_ID
            """)

            tenant_records = cursor.fetchall()

    houses = [
        {
            "house_id": row[0],
            "house_no": row[1],
            "street_number": row[2],
            "block_name": row[3],
            "occupancy_status": row[4]
        }
        for row in house_records
    ]

    tenants = [
        {
            "tenant_id": row[0],
            "full_name": row[1]
        }
        for row in tenant_records
    ]

    return houses, tenants


@app.route("/leases/new", methods=["GET", "POST"])
@require_access('leases', 'full')
def register_lease():

    if "lease_csrf_token" not in session:
        session["lease_csrf_token"] = secrets.token_urlsafe(32)

    houses, tenants = fetch_lease_form_options()

    fields = (
        "house_id",
        "tenant_id",
        "start_date",
        "end_date",
        "rent_amount"
    )

    values = {
        field: request.form.get(field, "").strip()
        for field in fields
    }

    error = None

    # Default start date for a fresh form.
    if request.method == "GET":
        values["start_date"] = date.today().isoformat()

    if request.method == "POST":

        # ---------------------------------
        # CSRF VALIDATION
        # ---------------------------------

        submitted_token = request.form.get(
            "_csrf_token", ""
        )

        if not hmac.compare_digest(
            session["lease_csrf_token"],
            submitted_token
        ):
            abort(400, "Invalid form security token.")

        # ---------------------------------
        # VALIDATE HOUSE AND TENANT IDs
        # ---------------------------------

        if not re.fullmatch(
            r"[0-9]{1,18}", values["house_id"]
        ):
            error = "Select a valid house."

        elif not re.fullmatch(
            r"[0-9]{1,18}", values["tenant_id"]
        ):
            error = "Select a valid tenant."

        # ---------------------------------
        # VALIDATE DATES
        # ---------------------------------

        start_date = None
        end_date = None

        if error is None:

            try:
                if not (
                    re.fullmatch(
                        r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
                        values["start_date"]
                    )
                    and re.fullmatch(
                        r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
                        values["end_date"]
                    )
                ):
                    raise ValueError("Invalid date format")

                start_date = date.fromisoformat(
                    values["start_date"]
                )

                end_date = date.fromisoformat(
                    values["end_date"]
                )

                if end_date <= start_date:
                    error = (
                        "Lease end date must be "
                        "later than start date."
                    )

            except ValueError:
                error = "Enter valid lease dates."

        # ---------------------------------
        # VALIDATE RENT AMOUNT
        # ---------------------------------

        rent_amount = None

        if error is None:

            if not re.fullmatch(
                r"[0-9]{1,8}(\.[0-9]{1,2})?",
                values["rent_amount"]
            ):
                error = (
                    "Rent must be a positive amount "
                    "with at most two decimal places."
                )

            else:
                try:
                    rent_amount = Decimal(
                        values["rent_amount"]
                    )

                    if rent_amount <= 0:
                        error = (
                            "Rent amount must be "
                            "greater than zero."
                        )

                except InvalidOperation:
                    error = "Invalid rent amount."

        # ---------------------------------
        # DATABASE INSERT
        # ---------------------------------

        if error is None:

            house_id = int(values["house_id"])
            tenant_id = int(values["tenant_id"])

            try:

                with get_connection() as connection:
                    with connection.cursor() as cursor:

                        # Lock the selected house to
                        # serialize registrations through
                        # this application workflow.
                        cursor.execute("""
                            SELECT
                                CONSTRUCTION_STATUS,
                                OCCUPANCY_STATUS
                            FROM HOUSE
                            WHERE HOUSE_ID = :house_id
                            FOR UPDATE
                        """, {
                            "house_id": house_id
                        })

                        house_row = cursor.fetchone()

                        if house_row is None:
                            error = (
                                "The selected house "
                                "does not exist."
                            )

                        else:
                            construction_status, occupancy_status = house_row

                            if construction_status != "HOUSE":
                                error = (
                                    "The selected house must be "
                                    "fully constructed."
                                )

                            elif occupancy_status != "VACANT":
                                error = (
                                    "The selected house must be "
                                    "vacant to register a lease."
                                )

                        # Ensure the house has no active lease.
                        if error is None:

                            cursor.execute("""
                                SELECT COUNT(*)
                                FROM LEASE
                                WHERE HOUSE_ID = :house_id
                                  AND LEASE_STATUS = 'ACTIVE'
                            """, {
                                "house_id": house_id
                            })

                            if cursor.fetchone()[0] > 0:
                                error = (
                                    "This house already has "
                                    "an active lease."
                                )

                        # Ensure the house has no active residents.
                        if error is None:

                            cursor.execute("""
                                SELECT COUNT(*)
                                FROM RESIDENT
                                WHERE HOUSE_ID = :house_id
                                  AND MOVE_OUT_DATE IS NULL
                            """, {
                                "house_id": house_id
                            })

                            if cursor.fetchone()[0] > 0:
                                error = (
                                    "This house has active residents "
                                    "and cannot be leased."
                                )

                        # Validate the selected tenant.
                        if error is None:

                            cursor.execute("""
                                SELECT TENANT_ID
                                FROM TENANT
                                WHERE TENANT_ID = :tenant_id
                            """, {
                                "tenant_id": tenant_id
                            })

                            if cursor.fetchone() is None:
                                error = (
                                    "The selected tenant "
                                    "does not exist."
                                )

                        # Prevent overlapping open leases
                        # for the SAME house and tenant.
                        if error is None:

                            cursor.execute("""
                                SELECT COUNT(*)
                                FROM LEASE
                                WHERE HOUSE_ID = :house_id
                                  AND TENANT_ID = :tenant_id

                                  AND LEASE_STATUS IN (
                                      'PENDING', 'ACTIVE'
                                  )

                                  AND LEASE_START_DATE <=
                                      TO_DATE(
                                          :end_date,
                                          'YYYY-MM-DD'
                                      )

                                  AND LEASE_END_DATE >=
                                      TO_DATE(
                                          :start_date,
                                          'YYYY-MM-DD'
                                      )
                            """, {
                                "house_id": house_id,
                                "tenant_id": tenant_id,
                                "start_date": values["start_date"],
                                "end_date": values["end_date"]
                            })

                            if cursor.fetchone()[0] > 0:
                                error = (
                                    "An overlapping pending "
                                    "or active lease already "
                                    "exists for this house "
                                    "and tenant."
                                )

                        # Create a PENDING lease.
                        if error is None:

                            cursor.execute("""
                                INSERT INTO LEASE (
                                    LEASE_ID,
                                    HOUSE_ID,
                                    TENANT_ID,
                                    LEASE_START_DATE,
                                    LEASE_END_DATE,
                                    RENT_AMOUNT,
                                    POLICE_VERIFICATION_STATUS,
                                    LEASE_STATUS
                                )
                                VALUES (
                                    SEQ_LEASE_ID.NEXTVAL,
                                    :house_id,
                                    :tenant_id,
                                    TO_DATE(
                                        :start_date,
                                        'YYYY-MM-DD'
                                    ),
                                    TO_DATE(
                                        :end_date,
                                        'YYYY-MM-DD'
                                    ),
                                    :rent_amount,
                                    'PENDING',
                                    'PENDING'
                                )
                            """, {
                                "house_id": house_id,
                                "tenant_id": tenant_id,
                                "start_date": values["start_date"],
                                "end_date": values["end_date"],
                                "rent_amount": rent_amount
                            })

                            connection.commit()

                if error is None:

                    flash(
                        "Lease registered successfully!",
                        "success"
                    )

                    return redirect(
                        url_for("leases_page")
                    )

            except oracledb.IntegrityError as exc:

                error_code = getattr(
                    exc.args[0], "code", None
                )

                if error_code == 1:
                    error = (
                        "Duplicate lease ID or "
                        "database uniqueness conflict."
                    )

                elif error_code == 2291:
                    error = (
                        "The selected house or tenant "
                        "does not exist."
                    )

                elif error_code == 2290:
                    error = (
                        "Lease data violates a "
                        "database validation rule."
                    )

                else:
                    app.logger.exception(
                        "Lease registration failed"
                    )
                    error = "Could not register the lease."

            except oracledb.DatabaseError as exc:

                error_code = getattr(
                    exc.args[0], "code", None
                )

                app.logger.exception(
                    "Lease registration failed"
                )

                if error_code == 2289:
                    error = (
                        "SEQ_LEASE_ID does not exist. "
                        "Create the lease sequence first."
                    )
                else:
                    error = (
                        "Database error. "
                        "Lease was not registered."
                    )

    return render_template(
        "lease_form.html",
        houses=houses,
        tenants=tenants,
        values=values,
        error=error,
        csrf_token=session["lease_csrf_token"]
    )


# =========================================
# LEASE MANAGEMENT - UPDATE
# =========================================

def fetch_lease_for_edit(lease_id):

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT
                    L.HOUSE_ID,
                    L.TENANT_ID,
                    H.HOUSE_NO,
                    H.STREET_NUMBER,
                    H.BLOCK_NAME,
                    H.CONSTRUCTION_STATUS,
                    H.OCCUPANCY_STATUS,
                    T.FULL_NAME,
                    TO_CHAR(L.LEASE_START_DATE, 'YYYY-MM-DD'),
                    TO_CHAR(L.LEASE_END_DATE, 'YYYY-MM-DD'),
                    L.RENT_AMOUNT,
                    L.POLICE_VERIFICATION_STATUS,
                    L.LEASE_STATUS

                FROM LEASE L

                JOIN HOUSE H
                    ON H.HOUSE_ID = L.HOUSE_ID

                JOIN TENANT T
                    ON T.TENANT_ID = L.TENANT_ID

                WHERE L.LEASE_ID = :lease_id
            """, {"lease_id": lease_id})

            row = cursor.fetchone()

    if row is None:
        return None

    return {
        "house_id": row[0],
        "tenant_id": row[1],
        "house_no": row[2],
        "street_number": row[3],
        "block_name": row[4],
        "construction_status": row[5],
        "occupancy_status": row[6],
        "tenant_name": row[7],
        "start_date": row[8],
        "end_date": row[9],
        "rent_amount": str(row[10]),
        "police_status": row[11],
        "lease_status": row[12]
    }


@app.route(
    "/leases/<int:lease_id>/edit",
    methods=["GET", "POST"]
)
@require_access('leases', 'full')
def edit_lease(lease_id):

    lease = fetch_lease_for_edit(lease_id)

    if lease is None:
        abort(404)

    if "lease_csrf_token" not in session:
        session["lease_csrf_token"] = secrets.token_urlsafe(32)

    today = date.today()

    # Start with the values currently stored in Oracle.
    values = {
        "start_date": lease["start_date"],
        "end_date": lease["end_date"],
        "rent_amount": lease["rent_amount"],
        "police_status": lease["police_status"],
        "lease_status": lease["lease_status"]
    }

    error = None

    if request.method == "POST":

        submitted_token = request.form.get(
            "_csrf_token", ""
        )

        if not hmac.compare_digest(
            session["lease_csrf_token"],
            submitted_token
        ):
            abort(400, "Invalid form security token.")

        for field in values:
            values[field] = request.form.get(
                field, ""
            ).strip()

        # ---------------------------------
        # VALIDATE DATES
        # ---------------------------------

        start_date = None
        end_date = None

        try:

            if not (
                re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
                    values["start_date"]
                )
                and re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
                    values["end_date"]
                )
            ):
                raise ValueError("Invalid format")

            start_date = date.fromisoformat(
                values["start_date"]
            )

            end_date = date.fromisoformat(
                values["end_date"]
            )

            if end_date <= start_date:
                error = (
                    "Lease end date must be "
                    "later than start date."
                )

        except ValueError:
            error = "Enter valid lease dates."

        # ---------------------------------
        # VALIDATE RENT
        # ---------------------------------

        rent_amount = None

        if error is None:

            if not re.fullmatch(
                r"[0-9]{1,8}(\.[0-9]{1,2})?",
                values["rent_amount"]
            ):
                error = (
                    "Rent must be a positive amount "
                    "with at most two decimal places."
                )

            else:

                try:
                    rent_amount = Decimal(
                        values["rent_amount"]
                    )

                    if rent_amount <= 0:
                        error = "Rent must be greater than zero."

                except InvalidOperation:
                    error = "Invalid rent amount."

        # ---------------------------------
        # VALIDATE STATUSES
        # ---------------------------------

        if error is None:

            if values["police_status"] not in (
                "PENDING",
                "VERIFIED",
                "REJECTED"
            ):
                error = "Invalid police verification status."

            elif values["lease_status"] not in (
                "PENDING",
                "ACTIVE",
                "EXPIRED",
                "TERMINATED"
            ):
                error = "Invalid lease status."

        # ---------------------------------
        # DATABASE UPDATE
        # ---------------------------------

        if error is None:

            try:

                with get_connection() as connection:
                    with connection.cursor() as cursor:

                        house_id = lease["house_id"]

                        # Lock HOUSE first, consistent
                        # with Lease CREATE and Resident
                        # Management operations.
                        cursor.execute("""
                            SELECT
                                CONSTRUCTION_STATUS,
                                OCCUPANCY_STATUS
                            FROM HOUSE
                            WHERE HOUSE_ID = :house_id
                            FOR UPDATE
                        """, {
                            "house_id": house_id
                        })

                        house_row = cursor.fetchone()

                        if house_row is None:
                            abort(404)

                        construction_status = house_row[0]
                        occupancy_status = house_row[1]

                        # Lock and reread the lease.
                        cursor.execute("""
                            SELECT
                                TO_CHAR(
                                    LEASE_START_DATE,
                                    'YYYY-MM-DD'
                                ),
                                TO_CHAR(
                                    LEASE_END_DATE,
                                    'YYYY-MM-DD'
                                ),
                                RENT_AMOUNT,
                                POLICE_VERIFICATION_STATUS,
                                LEASE_STATUS

                            FROM LEASE

                            WHERE LEASE_ID = :lease_id
                              AND HOUSE_ID = :house_id

                            FOR UPDATE
                        """, {
                            "lease_id": lease_id,
                            "house_id": house_id
                        })

                        current = cursor.fetchone()

                        if current is None:
                            abort(404)

                        old_start = current[0]
                        old_end = current[1]
                        old_rent = Decimal(str(current[2]))
                        old_police = current[3]
                        old_status = current[4]

                        new_status = values["lease_status"]
                        new_police = values["police_status"]

                        # ---------------------------------
                        # TERMINAL STATUS PROTECTION
                        # ---------------------------------

                        if old_status in (
                            "EXPIRED",
                            "TERMINATED"
                        ):
                            error = (
                                "This agreement is closed "
                                "and cannot be edited."
                            )

                        # ---------------------------------
                        # ALLOWED STATUS TRANSITIONS
                        # ---------------------------------

                        allowed_transitions = {
                            "PENDING": (
                                "PENDING",
                                "ACTIVE",
                                "TERMINATED"
                            ),
                            "ACTIVE": (
                                "ACTIVE",
                                "EXPIRED",
                                "TERMINATED"
                            )
                        }

                        if (
                            error is None
                            and new_status not in
                            allowed_transitions.get(
                                old_status, ()
                            )
                        ):
                            error = (
                                "This lease status "
                                "transition is not allowed."
                            )

                        # ---------------------------------
                        # POLICE VERIFICATION PROTECTION
                        # ---------------------------------

                        if (
                            error is None
                            and old_police != "PENDING"
                            and new_police != old_police
                        ):
                            error = (
                                "Completed police verification "
                                "cannot be changed."
                            )

                        # ---------------------------------
                        # ACTIVE LEASE FIELD PROTECTION
                        # ---------------------------------

                        if (
                            error is None
                            and old_status == "ACTIVE"
                        ):

                            if (
                                values["start_date"] != old_start
                                or values["end_date"] != old_end
                                or rent_amount != old_rent
                                or new_police != old_police
                            ):
                                error = (
                                    "Dates, rent and verification "
                                    "cannot be edited after "
                                    "lease activation."
                                )

                        # ---------------------------------
                        # CHECK ACTIVE RESIDENTS
                        # ---------------------------------

                        if error is None:

                            cursor.execute("""
                                SELECT COUNT(*)
                                FROM RESIDENT
                                WHERE HOUSE_ID = :house_id
                                  AND MOVE_OUT_DATE IS NULL
                            """, {
                                "house_id": house_id
                            })

                            active_residents = (
                                cursor.fetchone()[0]
                            )

                        # ---------------------------------
                        # ACTIVATE PENDING LEASE
                        # ---------------------------------

                        if (
                            error is None
                            and old_status == "PENDING"
                            and new_status == "ACTIVE"
                        ):

                            if new_police != "VERIFIED":
                                error = (
                                    "Save police verification "
                                    "as VERIFIED before "
                                    "activating the lease."
                                )

                            elif not (
                                start_date <= today <= end_date
                            ):
                                error = (
                                    "A lease can only become "
                                    "ACTIVE during its "
                                    "valid date range."
                                )

                            elif construction_status != "HOUSE":
                                error = (
                                    "The house must be "
                                    "fully constructed."
                                )

                            elif (
                                occupancy_status != "VACANT"
                                or active_residents > 0
                            ):
                                error = (
                                    "The house must be vacant "
                                    "with no active residents "
                                    "before lease activation."
                                )

                            else:

                                cursor.execute("""
                                    SELECT COUNT(*)
                                    FROM LEASE
                                    WHERE HOUSE_ID = :house_id
                                      AND LEASE_ID <> :lease_id
                                      AND LEASE_STATUS = 'ACTIVE'
                                """, {
                                    "house_id": house_id,
                                    "lease_id": lease_id
                                })

                                if cursor.fetchone()[0] > 0:
                                    error = (
                                        "Another ACTIVE lease "
                                        "already exists for "
                                        "this house."
                                    )

                        # ---------------------------------
                        # CLOSE ACTIVE LEASE
                        # ---------------------------------

                        if (
                            error is None
                            and old_status == "ACTIVE"
                            and new_status in (
                                "EXPIRED",
                                "TERMINATED"
                            )
                        ):

                            if active_residents > 0:
                                error = (
                                    "Move out all active "
                                    "residents before "
                                    "closing the lease."
                                )

                            elif occupancy_status != "VACANT":
                                error = (
                                    "House occupancy must "
                                    "be VACANT before "
                                    "closing the lease."
                                )

                            elif (
                                new_status == "EXPIRED"
                                and today <= end_date
                            ):
                                error = (
                                    "The lease end date "
                                    "has not passed. Use "
                                    "TERMINATED for an "
                                    "early closure."
                                )

                        # ---------------------------------
                        # PREVENT OVERLAPPING AGREEMENTS
                        # ---------------------------------

                        if (
                            error is None
                            and old_status == "PENDING"
                            and new_status in (
                                "PENDING",
                                "ACTIVE"
                            )
                        ):

                            cursor.execute("""
                                SELECT COUNT(*)
                                FROM LEASE

                                WHERE HOUSE_ID = :house_id
                                  AND TENANT_ID = :tenant_id
                                  AND LEASE_ID <> :lease_id

                                  AND LEASE_STATUS IN (
                                      'PENDING', 'ACTIVE'
                                  )

                                  AND LEASE_START_DATE <=
                                      TO_DATE(
                                          :end_date,
                                          'YYYY-MM-DD'
                                      )

                                  AND LEASE_END_DATE >=
                                      TO_DATE(
                                          :start_date,
                                          'YYYY-MM-DD'
                                      )
                            """, {
                                "house_id": house_id,
                                "tenant_id": lease["tenant_id"],
                                "lease_id": lease_id,
                                "start_date": values["start_date"],
                                "end_date": values["end_date"]
                            })

                            if cursor.fetchone()[0] > 0:
                                error = (
                                    "Another overlapping "
                                    "agreement exists for "
                                    "this house and tenant."
                                )

                        # ---------------------------------
                        # EXECUTE UPDATE
                        # ---------------------------------

                        if error is None:

                            cursor.execute("""
                                UPDATE LEASE

                                SET LEASE_START_DATE =
                                    TO_DATE(
                                        :start_date,
                                        'YYYY-MM-DD'
                                    ),

                                    LEASE_END_DATE =
                                    TO_DATE(
                                        :end_date,
                                        'YYYY-MM-DD'
                                    ),

                                    RENT_AMOUNT = :rent_amount,

                                    POLICE_VERIFICATION_STATUS =
                                        :police_status,

                                    LEASE_STATUS =
                                        :lease_status

                                WHERE LEASE_ID = :lease_id
                            """, {
                                "start_date": values["start_date"],
                                "end_date": values["end_date"],
                                "rent_amount": rent_amount,
                                "police_status": new_police,
                                "lease_status": new_status,
                                "lease_id": lease_id
                            })

                            connection.commit()

                if error is None:

                    flash(
                        "Lease updated successfully!",
                        "success"
                    )

                    return redirect(url_for("leases_page"))

            except oracledb.IntegrityError as exc:

                error_code = getattr(
                    exc.args[0], "code", None
                )

                if error_code == 1:
                    error = (
                        "Another ACTIVE lease already "
                        "exists for this house."
                    )

                elif error_code == 2290:
                    error = (
                        "The change violates a "
                        "database validation rule."
                    )

                else:
                    app.logger.exception(
                        "Lease update failed"
                    )
                    error = "Could not update the lease."

            except oracledb.DatabaseError:

                app.logger.exception(
                    "Lease update failed"
                )

                error = "Database error. Lease was not updated."

    # Options for the dropdowns.
    status_options = []

    if lease["lease_status"] == "PENDING":

        status_options = ["PENDING", "TERMINATED"]

        if lease["police_status"] == "VERIFIED":
            status_options.insert(1, "ACTIVE")

    elif lease["lease_status"] == "ACTIVE":

        status_options = ["ACTIVE", "TERMINATED"]

        if today > date.fromisoformat(lease["end_date"]):
            status_options.insert(1, "EXPIRED")

    return render_template(
        "lease_edit.html",
        lease_id=lease_id,
        lease=lease,
        values=values,
        status_options=status_options,
        error=error,
        csrf_token=session["lease_csrf_token"]
    )


# =========================================
# LEASE MANAGEMENT - DELETE
# =========================================

def fetch_lease_for_delete(lease_id):

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT
                    L.HOUSE_ID,
                    L.TENANT_ID,
                    H.HOUSE_NO,
                    H.STREET_NUMBER,
                    H.BLOCK_NAME,
                    T.FULL_NAME,
                    TO_CHAR(
                        L.LEASE_START_DATE,
                        'YYYY-MM-DD'
                    ),
                    TO_CHAR(
                        L.LEASE_END_DATE,
                        'YYYY-MM-DD'
                    ),
                    L.RENT_AMOUNT,
                    L.POLICE_VERIFICATION_STATUS,
                    L.LEASE_STATUS,
                    (
                        SELECT COUNT(*)
                        FROM RESIDENT R
                        WHERE R.HOUSE_ID = L.HOUSE_ID
                          AND R.TENANT_ID = L.TENANT_ID
                    ) AS RELATED_RESIDENT_COUNT

                FROM LEASE L

                JOIN HOUSE H
                    ON H.HOUSE_ID = L.HOUSE_ID

                JOIN TENANT T
                    ON T.TENANT_ID = L.TENANT_ID

                WHERE L.LEASE_ID = :lease_id
            """, {
                "lease_id": lease_id
            })

            row = cursor.fetchone()

    if row is None:
        return None

    return {
        "house_id": row[0],
        "tenant_id": row[1],
        "house_no": row[2],
        "street_number": row[3],
        "block_name": row[4],
        "tenant_name": row[5],
        "start_date": row[6],
        "end_date": row[7],
        "rent_amount": row[8],
        "police_status": row[9],
        "lease_status": row[10],
        "related_resident_count": row[11]
    }


@app.route(
    "/leases/<int:lease_id>/delete",
    methods=["GET", "POST"]
)
@require_access('leases', 'full')
def delete_lease(lease_id):

    lease = fetch_lease_for_delete(lease_id)

    if lease is None:
        abort(404)

    # Reuse the CSRF token from Lease Management.
    if "lease_csrf_token" not in session:
        session["lease_csrf_token"] = secrets.token_urlsafe(32)

    can_delete = (
        lease["lease_status"] != "ACTIVE"
    )

    # -----------------------------------------
    # GET - SHOW DELETE CONFIRMATION
    # -----------------------------------------

    if request.method == "GET":

        return render_template(
            "lease_delete.html",
            lease_id=lease_id,
            lease=lease,
            can_delete=can_delete,
            csrf_token=session["lease_csrf_token"]
        )

    # -----------------------------------------
    # POST - VALIDATE CSRF
    # -----------------------------------------

    submitted_token = request.form.get(
        "_csrf_token", ""
    )

    if not hmac.compare_digest(
        session["lease_csrf_token"],
        submitted_token
    ):
        abort(400, "Invalid form security token.")

    error = None
    deleted_rows = 0

    try:

        with get_connection() as connection:
            with connection.cursor() as cursor:

                # Identify the house before locking.
                cursor.execute("""
                    SELECT HOUSE_ID
                    FROM LEASE
                    WHERE LEASE_ID = :lease_id
                """, {
                    "lease_id": lease_id
                })

                house_row = cursor.fetchone()

                if house_row is None:
                    abort(404)

                house_id = house_row[0]

                # Lock HOUSE first, consistent with
                # our existing Lease workflows.
                cursor.execute("""
                    SELECT HOUSE_ID
                    FROM HOUSE
                    WHERE HOUSE_ID = :house_id
                    FOR UPDATE
                """, {
                    "house_id": house_id
                })

                if cursor.fetchone() is None:
                    abort(404)

                # Lock and reread the lease.
                cursor.execute("""
                    SELECT
                        HOUSE_ID,
                        TENANT_ID,
                        LEASE_STATUS,
                        POLICE_VERIFICATION_STATUS

                    FROM LEASE

                    WHERE LEASE_ID = :lease_id

                    FOR UPDATE
                """, {
                    "lease_id": lease_id
                })

                current = cursor.fetchone()

                if current is None:
                    abort(404)

                current_house_id = current[0]
                tenant_id = current[1]
                lease_status = current[2]
                police_status = current[3]

                if current_house_id != house_id:

                    error = (
                        "Lease information changed. "
                        "Reload the page and try again."
                    )

                # ---------------------------------
                # CHECK LEASE STATUS
                # ---------------------------------

                elif lease_status == "ACTIVE":

                    error = (
                        "Active leases can not "
                        "be permanently deleted."
                    )




                # ---------------------------------
                # CHECK RELATED RESIDENT HISTORY
                # ---------------------------------

                else:

                    cursor.execute("""
                        SELECT COUNT(*)
                        FROM RESIDENT
                        WHERE HOUSE_ID = :house_id
                          AND TENANT_ID = :tenant_id
                    """, {
                        "house_id": house_id,
                        "tenant_id": tenant_id
                    })

                    related_residents = (
                        cursor.fetchone()[0]
                    )

                    if related_residents > 0:

                        error = (
                            "Cannot delete this agreement "
                            "because resident history exists "
                            "for the selected house and tenant."
                        )

                # ---------------------------------
                # EXECUTE DELETE
                # ---------------------------------

                if error is None:

                    cursor.execute("""
                        DELETE FROM LEASE

                        WHERE LEASE_ID = :lease_id
                          AND LEASE_STATUS != 'ACTIVE'
                    """, {
                        "lease_id": lease_id
                    })

                    deleted_rows = cursor.rowcount

                    if deleted_rows == 1:
                        connection.commit()
                    else:
                        error = (
                            "Lease could not be deleted. "
                            "Please refresh and try again."
                        )

    except oracledb.IntegrityError as exc:

        error_code = getattr(
            exc.args[0], "code", None
        )

        if error_code == 2292:

            error = (
                "Deletion blocked because another "
                "database record references this lease."
            )

        else:

            app.logger.exception(
                "Lease deletion failed"
            )

            error = "Could not delete the lease."

    except oracledb.DatabaseError:

        app.logger.exception(
            "Lease deletion failed"
        )

        error = (
            "Database error. "
            "Lease was not deleted."
        )

    if error is not None:

        flash(error, "warning")

        return redirect(
            url_for("leases_page")
        )

    if deleted_rows != 1:
        abort(404)

    flash(
        "Lease deleted successfully!",
        "success"
    )

    return redirect(
        url_for("leases_page")
    )


# =========================================
# VEHICLE MANAGEMENT - READ
# =========================================

def fetch_vehicles():

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT
                    V.VEHICLE_ID,
                    V.LICENSE_PLATE_NO,
                    V.VEHICLE_MAKE,
                    V.VEHICLE_MODEL,
                    V.VEHICLE_COLOR,

                    R.RESIDENT_ID,
                    R.FULL_NAME,

                    CASE
                        WHEN R.MOVE_OUT_DATE IS NULL
                            THEN 'CURRENT'
                        ELSE 'MOVED OUT'
                    END AS RESIDENT_STATUS,

                    H.HOUSE_NO,
                    H.STREET_NUMBER,
                    H.BLOCK_NAME

                FROM VEHICLE V

                JOIN RESIDENT R
                    ON V.RESIDENT_ID = R.RESIDENT_ID

                JOIN HOUSE H
                    ON R.HOUSE_ID = H.HOUSE_ID

                ORDER BY V.VEHICLE_ID
            """)

            records = cursor.fetchall()

    vehicles = []

    for record in records:

        vehicles.append({
            "vehicle_id": record[0],
            "license_plate_no": record[1],
            "vehicle_make": record[2],
            "vehicle_model": record[3],
            "vehicle_color": record[4],
            "resident_id": record[5],
            "resident_name": record[6],
            "resident_status": record[7],
            "house_no": record[8],
            "street_number": record[9],
            "block_name": record[10]
        })

    return vehicles


@app.route("/vehicles")
@require_access('vehicles', 'view')
def vehicles_page():

    vehicles = fetch_vehicles()

    return render_template(
        "vehicles.html",
        vehicles=vehicles
    )

# =========================================
# VEHICLE MANAGEMENT - CREATE
# =========================================

def fetch_vehicle_resident_options():

    with get_connection() as connection:
        with connection.cursor() as cursor:

            cursor.execute("""
                SELECT
                    R.RESIDENT_ID,
                    R.FULL_NAME,
                    R.RELATION_TYPE,
                    H.HOUSE_NO,
                    H.STREET_NUMBER,
                    H.BLOCK_NAME

                FROM RESIDENT R

                JOIN HOUSE H
                    ON R.HOUSE_ID = H.HOUSE_ID

                WHERE R.MOVE_OUT_DATE IS NULL

                ORDER BY R.FULL_NAME
            """)

            residents = [
                {
                    "id": row[0],
                    "name": row[1],
                    "relation_type": row[2],
                    "house_no": row[3],
                    "street_number": row[4],
                    "block_name": row[5]
                }
                for row in cursor.fetchall()
            ]

    return residents


@app.route("/vehicles/new", methods=["GET", "POST"])
@require_access('vehicles', 'full')
def register_vehicle():

    residents = fetch_vehicle_resident_options()

    # Generate CSRF token.
    if "vehicle_csrf_token" not in session:
        session["vehicle_csrf_token"] = secrets.token_urlsafe(32)

    fields = (
        "license_plate_no",
        "vehicle_make",
        "vehicle_model",
        "vehicle_color",
        "resident_id"
    )

    values = {
        field: request.form.get(field, "").strip()
        for field in fields
    }

    error = None

    if request.method == "POST":

        # ---------------------------------
        # CSRF VALIDATION
        # ---------------------------------

        submitted_token = request.form.get("_csrf_token", "")

        if not hmac.compare_digest(
            session["vehicle_csrf_token"],
            submitted_token
        ):
            abort(400, "Invalid form security token.")

        # ---------------------------------
        # NORMALIZE INPUT
        # ---------------------------------

        values["license_plate_no"] = (
            values["license_plate_no"].upper()
        )

        values["vehicle_make"] = (
            values["vehicle_make"].upper()
        )

        values["vehicle_model"] = (
            values["vehicle_model"].upper()
        )

        values["vehicle_color"] = (
            values["vehicle_color"].upper()
        )

        # ---------------------------------
        # INPUT VALIDATION
        # ---------------------------------

        if not values["license_plate_no"]:

            error = "License plate number is required."

        elif len(values["license_plate_no"]) > 20:

            error = "License plate cannot exceed 20 characters."

        elif not values["vehicle_make"]:

            error = "Vehicle make is required."

        elif len(values["vehicle_make"]) > 50:

            error = "Vehicle make cannot exceed 50 characters."

        elif len(values["vehicle_model"]) > 50:

            error = "Vehicle model cannot exceed 50 characters."

        elif len(values["vehicle_color"]) > 30:

            error = "Vehicle color cannot exceed 30 characters."

        elif not _is_valid_name(values["vehicle_make"], 50):

            error = ("Vehicle make may contain letters, spaces, "
                     "hyphens and apostrophes only.")

        elif (values["vehicle_model"]
                and not _is_valid_name(values["vehicle_model"], 50)):

            error = ("Vehicle model may contain letters, spaces, "
                     "hyphens and apostrophes only.")

        elif (values["vehicle_color"]
                and not _is_valid_name(values["vehicle_color"], 30)):

            error = ("Vehicle colour may contain letters, spaces, "
                     "hyphens and apostrophes only.")

        elif not values["resident_id"].isdigit():

            error = "Please select a valid resident."

        elif values["resident_id"] not in {
            str(resident["id"]) for resident in residents
        }:

            error = "Please select a current registered resident."

        # ---------------------------------
        # DATABASE INSERT
        # ---------------------------------

        if error is None:

            try:

                with get_connection() as connection:
                    with connection.cursor() as cursor:

                        resident_id = int(
                            values["resident_id"]
                        )

                        # Lock and recheck the resident.
                        # This prevents registration against
                        # a resident who moved out after the
                        # dropdown was loaded.

                        cursor.execute("""
                            SELECT RESIDENT_ID
                            FROM RESIDENT
                            WHERE RESIDENT_ID = :resident_id
                              AND MOVE_OUT_DATE IS NULL
                            FOR UPDATE
                        """, {
                            "resident_id": resident_id
                        })

                        resident = cursor.fetchone()

                        if resident is None:

                            error = (
                                "Selected resident is no longer "
                                "eligible for vehicle registration."
                            )

                        else:

                            # Check duplicate license plate.
                            cursor.execute("""
                                SELECT COUNT(*)
                                FROM VEHICLE
                                WHERE UPPER(LICENSE_PLATE_NO) = :plate
                            """, {
                                "plate": values["license_plate_no"]
                            })

                            plate_count = cursor.fetchone()[0]

                            if plate_count:

                                error = (
                                    "This license plate is already "
                                    "registered."
                                )

                            if error is None:

                                cursor.execute("""
                                    INSERT INTO VEHICLE (
                                        VEHICLE_ID,
                                        LICENSE_PLATE_NO,
                                        VEHICLE_MAKE,
                                        VEHICLE_MODEL,
                                        VEHICLE_COLOR,
                                        RESIDENT_ID
                                    )
                                    VALUES (
                                        SEQ_VEHICLE_ID.NEXTVAL,
                                        :license_plate,
                                        :vehicle_make,
                                        :vehicle_model,
                                        :vehicle_color,
                                        :resident_id
                                    )
                                """, {
                                    "license_plate":
                                        values["license_plate_no"],

                                    "vehicle_make":
                                        values["vehicle_make"],

                                    "vehicle_model":
                                        values["vehicle_model"] or None,

                                    "vehicle_color":
                                        values["vehicle_color"] or None,

                                    "resident_id":
                                        resident_id
                                })

                                connection.commit()

                if error is None:

                    flash(
                        "Vehicle registered successfully!",
                        "success"
                    )

                    return redirect(
                        url_for("vehicles_page")
                    )

            except oracledb.IntegrityError as exc:

                error_code = getattr(
                    exc.args[0], "code", None
                )

                if error_code == 1:

                    error = (
                        "Duplicate license plate or vehicle ID. "
                        "Check the existing records "
                        "and vehicle sequence."
                    )

                elif error_code == 2291:

                    error = (
                        "The selected resident does not exist."
                    )

                else:

                    app.logger.exception(
                        "Vehicle registration failed"
                    )

                    error = "Could not register the vehicle."

            except oracledb.DatabaseError:

                app.logger.exception(
                    "Vehicle registration failed"
                )

                error = (
                    "Database error. Vehicle was not registered."
                )

    return render_template(
        "vehicle_form.html",
        residents=residents,
        values=values,
        error=error,
        csrf_token=session["vehicle_csrf_token"],
        today=date.today().isoformat()
        )


@app.errorhandler(404)
def not_found(e):
    return render_template("404.html"), 404


@app.errorhandler(500)
def server_error(e):
    return render_template("500.html"), 500

    

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
