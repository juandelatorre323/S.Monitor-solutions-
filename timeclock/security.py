"""Security controls: individual accounts, sign-in protections, session limits and the audit log.

- Admin accounts: one per person, so every action is attributable. The ADMIN_PASSWORD setting is
  only a one-time setup key for creating the first admin account.
- Sign-in: a system-use notice that must be accepted, account lockout after repeated failures,
  a password policy, and a forced password change after an admin sets someone's password.
- Sessions: signed out after a period of inactivity and after a maximum length.
- Audit log: append-only, hash-chained record of sign-ins, changes and exports.
- Security headers on every response, and no caching of signed-in pages.
"""
import csv
import hashlib
import hmac
import io
import json
import secrets
import sqlite3
import time
from datetime import timedelta
from functools import wraps

from flask import (Response, abort, flash, g, redirect, render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from . import audit_view, sites
from .native import client_label
from .db import AUDIT_FIELDS, audit_hash, fmt, get_db, now
from .sites import current_staff, staff_allowed

# Werkzeug hashes with scrypt by default, but Pythons built against LibreSSL (such as the one in
# Apple's Command Line Tools) have no hashlib.scrypt. Fall back to PBKDF2 there. Either kind of
# stored hash is still checked by check_password_hash.
_HASH_METHOD = "scrypt" if hasattr(hashlib, "scrypt") else "pbkdf2:sha256"


def hash_password(password):
    return generate_password_hash(password, method=_HASH_METHOD)


DEFAULT_BANNER = (
    "NOTICE: This system holds sensitive information about individuals under federal custody or "
    "supervision, including information protected by the Privacy Act of 1974. It is for authorized "
    "users and official purposes only. All activity is logged and may be monitored, recorded and "
    "audited. Unauthorized access or misuse may result in disciplinary action and civil or criminal "
    "penalties. By signing in you acknowledge and consent to these conditions."
)

# A short list of passwords that are always refused, on top of the length rule.
COMMON_PASSWORDS = {
    "password", "password1", "password12", "password123", "password1234", "passw0rd", "123456789012",
    "1234567890", "qwertyuiop", "qwerty123456", "letmein12345", "welcome12345", "admin1234567",
    "administrator", "changeme1234", "iloveyou1234", "monkey123456", "football1234", "baseball1234",
    "abc123456789", "111111111111", "000000000000", "trustno1trustno1", "correcthorsebatterystaple",
}

ACTIONS = {
    "bed_assigned": "Bed assigned", "bed_released": "Bed released", "room_changed": "Room or bed changed",
    "isolation_started": "Isolation / quarantine started", "isolation_ended": "Isolation / quarantine ended",
    "isolation_viewed": "Isolation / quarantine viewed", "roster_printed": "Roster opened to print",
    "visitor_in": "Visitor signed in", "visitor_out": "Visitor signed out", "visitor_voided": "Visitor entry voided",
    "tests_viewed": "BA/UA results viewed",
    "login": "Signed in", "login_failed": "Failed sign-in", "account_locked": "Account locked",
    "account_unlocked": "Account unlocked", "logout": "Signed out", "session_timeout": "Session timed out",
    "password_changed": "Password changed", "password_set": "Password set by admin",
    "admin_created": "Admin account created", "admin_updated": "Admin account updated",
    "staff_login_set": "Staff login set", "staff_login_removed": "Staff login removed",
    "employee_created": "Person added", "employee_updated": "Person updated", "employee_deleted": "Person deleted",
    "tag_dismissed": "Unknown tag dismissed", "punch_added": "Manual scan added", "punch_voided": "Scan voided",
    "tests_recorded": "BA/UA recorded", "ua_verified": "UA verified by second staff",
    "contraband_stored": "Contraband storage recorded", "secondary_added": "Secondary Log entry", "secondary_result": "Secondary result",
    "secondary_voided": "Secondary entry voided", "plan_created": "Movement plan created",
    "plan_updated": "Movement plan updated", "eta_verified": "ETA verified", "eta_extended": "ETA extended",
    "eta_plan_matched": "ETA matched to movement plan",
    "photo_added": "Resident photo added", "photo_replaced": "Resident photo replaced",
    "photo_removed": "Resident photo removed",
    "hd_call_added": "Home Detention call / check-in", "hd_call_voided": "Home Detention entry voided",
    "logbook_added": "Log Book entry", "logbook_result": "Log Book result", "logbook_voided": "Log Book entry voided",
    "incident_filed": "Incident filed", "incident_addendum": "Incident addendum", "incident_reviewed": "Incident reviewed",
    "site_created": "Site created", "site_updated": "Site updated", "site_deleted": "Site deleted",
    "kiosk_approved": "Kiosk approved", "kiosk_removed": "Kiosk removed",
    "export": "Data exported", "audit_verified": "Audit log verified",
    "count_completed": "Headcount completed", "case_opened": "Unaccounted case opened",
    "case_step": "Unaccounted case step recorded", "case_escape": "Escape reported",
    "case_closed": "Unaccounted case closed", "report_viewed": "Report viewed",
    "med_added": "Medication added", "med_changed": "Medication changed",
    "med_discontinued": "Medication discontinued", "med_profile_changed": "Allergies / medication notes changed",
    "med_viewed": "Medication record viewed",
    "mar_recorded": "Medication dose recorded", "mar_voided": "Medication dose voided",
    "med_count_recorded": "Controlled substance count",
    "travel_logged": "Travel log entry", "travel_voided": "Travel log entry voided",
    "hd_created": "Home detention plan added", "hd_updated": "Home detention plan changed",
    "hd_change_approved": "Home detention plan change approved by phone",
    "itinerary_created": "Movement plan request added", "itinerary_updated": "Movement plan request changed",
    "itinerary_call": "Resident call-in recorded",
    "religious_created": "Religious service request added",
    "religious_updated": "Religious service request changed",
    "religious_verified": "Religious service verified",
    "vf_added": "Residence / employer added", "vf_changed": "Residence / employer changed",
    "vf_status": "Verification status set", "vf_notice": "Verification notice recorded",
    "vf_checked": "Verification recorded", "vf_check_voided": "Verification voided",
}


# ------------------------------------------------------------------ who is acting

def current_admin():
    if "admin_user" not in g:
        g.admin_user = None
        aid = session.get("admin_id")
        if aid:
            row = get_db().execute("SELECT * FROM admins WHERE id = ?", (aid,)).fetchone()
            if row and row["active"]:
                g.admin_user = row
    return g.admin_user


def actor():
    """(type, id, name) of whoever is making this request. Staff first, matching how records
    are signed elsewhere in the app."""
    staff = current_staff()
    if staff:
        return ("staff", staff["id"], staff["name"])
    admin = current_admin()
    if admin:
        return ("admin", admin["id"], admin["name"])
    return ("anonymous", None, "Anonymous")


def actor_name():
    return actor()[2]


# ------------------------------------------------------------------ audit log

def audit(action, entity="", entity_id="", details="", site_id=None, who=None):
    """Append one audit record and commit. `who` overrides the actor (type, id, name)."""
    a_type, a_id, a_name = who or actor()
    if isinstance(details, (dict, list)):
        details = json.dumps(details, sort_keys=True, default=str)
    if site_id is None:
        site_id = sites.current_site_id()
    row = (fmt(now()), a_type, a_id, a_name, action, entity, "" if entity_id is None else str(entity_id),
           site_id, (details or "")[:4000], " · ".join(x for x in (request.remote_addr or "", client_label()) if x))
    marks = ", ".join("?" * len(AUDIT_FIELDS))
    db = get_db()
    # One statement, so the previous hash can't change between reading and writing it.
    db.execute(f"""INSERT INTO audit_log ({", ".join(AUDIT_FIELDS)}, prev_hash, hash)
                   SELECT {marks}, p.h, audit_hash(p.h, {marks})
                   FROM (SELECT COALESCE((SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1), '') AS h) p""",
               row + row)
    db.commit()


def audit_seen(action, entity="", entity_id="", details=None, site_id=None):
    """Record that someone looked at health information. Open pages redraw themselves, so the same
    person seeing the same thing again within 10 minutes isn't recorded twice."""
    _, a_id, a_name = actor()
    text = json.dumps(details or {}, sort_keys=True, default=str)[:4000]
    if get_db().execute(
            """SELECT 1 FROM audit_log WHERE at >= ? AND action = ? AND entity = ? AND entity_id = ? AND details = ?
               AND actor_id IS ? AND actor_name = ? LIMIT 1""",
            (fmt(now() - timedelta(minutes=10)), action, entity, str(entity_id), text, a_id, a_name)).fetchone() is None:
        audit(action, entity, entity_id, text, site_id=site_id)


def verify_chain():
    """Recompute every hash. Returns (ok, rows checked, id of the first bad row or None)."""
    prev, count = "", 0
    for r in get_db().execute("SELECT * FROM audit_log ORDER BY id"):
        count += 1
        if r["prev_hash"] != prev or r["hash"] != audit_hash(prev, *(r[f] for f in AUDIT_FIELDS)):
            return False, count, r["id"]
        prev = r["hash"]
    return True, count, None


# ------------------------------------------------------------------ passwords and lockout

def password_problem(password, username="", name="", min_length=12):
    """Why a new password is refused, or None if it's acceptable."""
    if len(password) < min_length:
        return f"Use at least {min_length} characters. A short phrase of several words works well."
    low = password.lower()
    if low in COMMON_PASSWORDS or len(set(low)) <= 2:
        return "That password is too common or too easy to guess."
    for part in [username] + (name or "").split():
        if part and len(part) >= 3 and part.lower() in low:
            return "Don't include your name or username in your password."
    return None


def _locked(row):
    return bool(row["locked_until"]) and row["locked_until"] > fmt(now())


def _record_failure(table, row, cfg):
    db = get_db()
    attempts = row["failed_attempts"] + 1
    who = ("staff" if table == "employees" else "admin", row["id"], row["name"])
    if attempts >= cfg["LOCKOUT_ATTEMPTS"]:
        until = fmt(now() + timedelta(minutes=cfg["LOCKOUT_MINUTES"]))
        db.execute(f"UPDATE {table} SET failed_attempts = 0, locked_until = ? WHERE id = ?", (until, row["id"]))
        audit("login_failed", table, row["id"], {"username": row["username"]}, who=who)
        audit("account_locked", table, row["id"], {"until": until, "after_attempts": attempts}, who=who)
    else:
        db.execute(f"UPDATE {table} SET failed_attempts = ? WHERE id = ?", (attempts, row["id"]))
        audit("login_failed", table, row["id"], {"username": row["username"], "attempt": attempts}, who=who)


def _record_success(table, row):
    get_db().execute(f"UPDATE {table} SET failed_attempts = 0, locked_until = NULL, last_login_at = ? WHERE id = ?",
                     (fmt(now()), row["id"]))
    get_db().commit()


# Each sign-in gets a random token, kept in the session cookie and (hashed) here. Signing out, timing out
# or a password change ends the token, so a copy of the cookie stops working too.
SESSIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash   TEXT PRIMARY KEY,
    account_type TEXT NOT NULL,              -- 'admins' or 'employees'
    account_id   INTEGER NOT NULL,
    started_at   TEXT NOT NULL,
    ended_at     TEXT
);
CREATE INDEX IF NOT EXISTS auth_sessions_account ON auth_sessions (account_type, account_id);
"""


def _token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _session_account():
    """('admins' or 'employees', id) of the account this session claims, or None."""
    if session.get("admin_id"):
        return "admins", session["admin_id"]
    if session.get("staff_id"):
        return "employees", session["staff_id"]
    return None


def _start_session(table, account_id):
    _end_token()
    t = time.time()
    session["auth_at"] = t
    session["last_seen"] = t
    token = secrets.token_urlsafe(32)
    session["sid"] = token
    db = get_db()
    # Sessions can't outlast SESSION_MAX_HOURS, so older rows are no longer needed.
    db.execute("DELETE FROM auth_sessions WHERE started_at < ?", (fmt(now() - timedelta(days=2)),))
    db.execute("INSERT INTO auth_sessions (token_hash, account_type, account_id, started_at) VALUES (?, ?, ?, ?)",
               (_token_hash(token), table, account_id, fmt(now())))
    db.commit()


def _session_live():
    """Is this browser's sign-in still current (not signed out, timed out or ended by a password change)?"""
    token, account = session.get("sid"), _session_account()
    if not token or account is None:
        return False
    return get_db().execute(
        "SELECT 1 FROM auth_sessions WHERE token_hash = ? AND account_type = ? AND account_id = ? AND ended_at IS NULL",
        (_token_hash(token), *account)).fetchone() is not None


def _end_token():
    token = session.pop("sid", None)
    if token:
        get_db().execute("UPDATE auth_sessions SET ended_at = ? WHERE token_hash = ? AND ended_at IS NULL",
                         (fmt(now()), _token_hash(token)))
        get_db().commit()


def end_sessions(table, account_id, keep_current=False):
    """Sign this account out everywhere (after its password changes or its login is removed). With
    keep_current, this browser stays signed in."""
    keep = _token_hash(session["sid"]) if keep_current and session.get("sid") else ""
    get_db().execute("UPDATE auth_sessions SET ended_at = ? WHERE account_type = ? AND account_id = ? "
                     "AND ended_at IS NULL AND token_hash <> ?", (fmt(now()), table, account_id, keep))
    get_db().commit()


def _end_session():
    _end_token()
    for k in ("admin", "admin_id", "staff_id", "auth_at", "last_seen", "via_badge"):
        session.pop(k, None)
    g.pop("admin_user", None)
    g.pop("staff_user", None)


def username_taken(username, table=None, row_id=None):
    """True if an admin or staff account other than (table, row_id) already uses this username.
    Admins and staff sign in on the same page, so a username must be unique across both."""
    db = get_db()
    for t in ("admins", "employees"):
        row = db.execute(f"SELECT id FROM {t} WHERE username = ? COLLATE NOCASE", (username,)).fetchone()
        if row is not None and not (t == table and row["id"] == row_id):
            return True
    return False


def _local(path):
    """Is this a path on this site? Tabs and other control characters are refused because they're dropped
    on the way to the browser, which would turn "/<tab>/evil.example" into another website's address."""
    return (path.startswith("/") and not path.startswith("//") and "\\" not in path
            and not any(ord(ch) < 32 or ord(ch) == 127 for ch in path))


def safe_next(default):
    nxt = request.args.get("next", "")
    return nxt if _local(nxt) else default


def safe_path(path, default=None):
    return path if _local(path) else default


def safe_back(default):
    """Where an inline edit form asked to go after saving (its hidden "back" field: the list it was
    opened from), if that's a path on this site; else `default`."""
    back = request.form.get("back", "")
    return back if _local(back) else default


def here(anchor=""):
    """This page's path and query, for an inline form's "back" field, plus an optional #anchor."""
    return request.full_path.rstrip("?") + (f"#{anchor}" if anchor else "")


# ------------------------------------------------------------------ registration

def register(app):
    cfg = app.config
    app.jinja_env.globals["here"] = here
    with app.app_context():
        get_db().executescript(SESSIONS_SCHEMA)
        get_db().commit()

    def banner():
        return cfg.get("LOGIN_BANNER") or DEFAULT_BANNER

    def must_change(row):
        return bool(cfg["FORCE_PASSWORD_CHANGE"] and row["must_change_password"])

    @app.context_processor
    def _security_ctx():
        return {"admin_user": current_admin(), "audit_actions": ACTIONS,
                "password_min": cfg["PASSWORD_MIN_LENGTH"], "login_banner": banner()}

    # -------------------------------------------------------------- per-request checks

    @app.before_request
    def _session_rules():
        if request.endpoint == "static":
            return None
        # Admin flag must belong to a live admin account.
        if session.get("admin") and current_admin() is None:
            _end_session()
        if not (session.get("admin") or session.get("staff_id")):
            return None
        # Signed out elsewhere, ended by a password change, or a copy of an old cookie.
        if not _session_live():
            _end_session()
            if not request.path.startswith("/api/"):
                flash("You were signed out. Please sign in again.", "error")
            return None
        t = time.time()
        last, started = session.get("last_seen", t), session.get("auth_at", t)
        idle_minutes = cfg["BADGE_IDLE_MINUTES"] if session.get("via_badge") else cfg["SESSION_IDLE_MINUTES"]
        idle = t - last > idle_minutes * 60
        if idle or t - started > cfg["SESSION_MAX_HOURS"] * 3600:
            who = actor()
            _end_session()
            audit("session_timeout", details={"reason": "inactivity" if idle else "maximum length"}, who=who)
            if not request.path.startswith("/api/"):
                flash("You were signed out after a period of inactivity. Please sign in again."
                      if idle else "Your session reached its maximum length. Please sign in again.", "error")
            return None
        # Background polling (kiosk banner, onsite list) and live redraws of an open page (app.js
        # sends X-Live-Refresh) don't count as activity, so idle sessions still time out.
        if not request.path.startswith("/api/") and request.headers.get("X-Live-Refresh") != "1":
            session["last_seen"] = t
        # Someone whose password was set by an admin must choose their own before going on.
        row = current_staff() or current_admin()
        if row is not None and must_change(row) and request.endpoint not in (
                "account_password", "logout", "staff_logout", "login", "staff_login", "privacy", "terms"):
            if request.path.startswith("/api/"):
                abort(403)
            return redirect(url_for("account_password"))
        return None

    @app.after_request
    def _headers(resp):
        h = resp.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        h.setdefault("Content-Security-Policy",
                     "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                     "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; form-action 'self'; "
                     "base-uri 'self'; object-src 'none'")
        if cfg.get("SESSION_COOKIE_SECURE"):
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        # Pages with personal information must not be kept in the browser cache of a shared computer.
        if request.endpoint != "static":
            h["Cache-Control"] = "no-store"
            h["Pragma"] = "no-cache"
        return resp

    def admin_required(view):
        @wraps(view)
        def wrapped(*a, **kw):
            if not session.get("admin"):
                return redirect(url_for("login", next=request.path))
            return view(*a, **kw)
        return wrapped

    # -------------------------------------------------------------- admin sign-in and setup

    def admin_count():
        return get_db().execute("SELECT COUNT(*) FROM admins").fetchone()[0]

    @app.route("/login", methods=["GET", "POST"])
    @app.route("/admin/login", methods=["GET", "POST"])
    def login():
        """The one sign-in page, for admins and for staff (Administrative, Case Managers and Security
        Monitors). The username decides which account it is; each lands on their own start page."""
        setup = admin_count() == 0
        if request.method == "POST":
            if request.form.get("badge") is not None and not setup:
                # Tapping a badge accepts the notice shown beside the badge box.
                result = _badge_sign_in(request.form.get("badge", ""))
                if result:
                    return result
            elif not request.form.get("accept"):
                flash("Read the notice and tick the box to continue.", "error")
            elif setup and request.form.get("setup_key") is not None:
                return first_admin()
            else:
                result = _sign_in(request.form.get("username", "").strip(), request.form.get("password", ""))
                if result:
                    return result
        from . import kiosks                            # kiosks imports this module
        kiosk = kiosks.device()
        return render_template("login.html", setup=setup, default_key=cfg["ADMIN_PASSWORD"] == "admin",
                               badge_kiosk=kiosk, signed_in_as=_signed_in_name())

    def _signed_in_name():
        row = current_staff() or current_admin()
        return row["name"] if row else None

    def _badge_sign_in(raw):
        """Quick sign-in by tapping a staff badge. Only on approved kiosks: badge numbers aren't secret
        (they're printed on some cards and readable by any reader), so a badge alone mustn't work from an
        unknown device. Staff only, at their own site, with a Staff Log login already set up."""
        from . import kiosks
        from .db import normalize_uid
        kiosk = kiosks.device()
        uid = normalize_uid(raw)
        if kiosk is None:
            flash("Badge sign-in only works on an approved kiosk. Sign in with your username and password.",
                  "error")
            return None
        emp = get_db().execute("SELECT * FROM employees WHERE tag_uid = ?", (uid,)).fetchone() if uid else None
        reason = None
        if emp is None:
            reason = "unknown badge"
        elif not (emp["username"] and emp["password_hash"]) or not staff_allowed(emp):
            reason = "no staff login"
        elif emp["location_id"] != kiosk["location_id"]:
            reason = "another site's kiosk"
        elif _locked(emp):
            reason = "locked"
        elif must_change(emp):
            reason = "password change due"
        if reason:
            audit("login_failed", "employees", emp["id"] if emp else "",
                  {"badge": True, "reason": reason, "kiosk": kiosk["name"]},
                  who=("anonymous", None, "Anonymous"), site_id=kiosk["location_id"])
            flash({"unknown badge": "That badge isn't registered to anyone.",
                   "no staff login": "This badge can't be used to sign in. Badge sign-in is for Administrative "
                                     "staff, Case Managers and Security Monitors with a Staff Log login.",
                   "another site's kiosk": "This badge belongs to someone at another site. Sign in with your "
                                           "username and password.",
                   "locked": "This account is locked after too many failed attempts. Ask an admin to unlock it.",
                   "password change due": "Sign in with your username and password once to choose a new "
                                          "password. After that your badge works."}[reason], "error")
            return None
        return _signed_in("employees", emp, via_badge=True, how={"badge": True, "kiosk": kiosk["name"]})


    # Old addresses still work, including links and bookmarks to the separate staff page.
    app.add_url_rule("/staff/login", endpoint="staff_login", view_func=login, methods=["GET", "POST"])

    def _sign_in(username, password):
        """Check the username and password against admin and staff accounts. Returns a redirect on
        success, or None after flashing why it failed."""
        db = get_db()
        accounts = []
        if username:
            admin = db.execute("SELECT * FROM admins WHERE username = ? COLLATE NOCASE", (username,)).fetchone()
            if admin is not None:
                accounts.append(("admins", admin))
            emp = db.execute("SELECT * FROM employees WHERE username = ? COLLATE NOCASE", (username,)).fetchone()
            if emp is not None and emp["password_hash"]:
                accounts.append(("employees", emp))
        usable = [(t, r) for t, r in accounts
                  if (r["active"] if t == "admins" else staff_allowed(r))]
        locked = []
        for table, row in usable:
            if _locked(row):
                locked.append((table, row))
            elif check_password_hash(row["password_hash"], password):
                return _signed_in(table, row)
        if locked:
            for table, row in locked:
                audit("login_failed", table, row["id"], {"username": username, "reason": "locked"},
                      who=_who(table, row), site_id=row["location_id"] if table == "employees" else None)
            flash("This account is locked after too many failed attempts. Try again later or ask an admin to "
                  "unlock it.", "error")
            return None
        for table, row in usable:
            _record_failure(table, row, cfg)
        if not usable:
            audit("login_failed", "", "", {"username": username[:80]}, who=("anonymous", None, "Anonymous"))
        flash("Wrong username or password. If you don't have a login yet, ask an admin to set one up.", "error")
        return None

    def _who(table, row):
        return ("admin" if table == "admins" else "staff", row["id"], row["name"])

    def _signed_in(table, row, via_badge=False, how=None):
        """Start a session for this account. Whoever was signed in on this browser before is signed
        out first (and the audit log says so), so a shared screen never carries one person's session
        into another's."""
        _record_success(table, row)
        before_staff, before_admin = current_staff(), current_admin()
        previous = None
        if before_staff and not (table == "employees" and before_staff["id"] == row["id"]):
            previous = ("staff", before_staff["id"], before_staff["name"])
        elif before_admin and not (table == "admins" and before_admin["id"] == row["id"]):
            previous = ("admin", before_admin["id"], before_admin["name"])
        if previous:
            audit("logout", details={"reason": f"{row['name']} signed in on this device"}, who=previous)
            flash(f"{previous[2]} was signed out.", "ok")
        for k in ("admin", "admin_id", "staff_id", "via_badge"):
            session.pop(k, None)
        g.pop("admin_user", None)
        g.pop("staff_user", None)
        if via_badge:
            session["via_badge"] = True
        if table == "admins":
            session["admin"], session["admin_id"] = True, row["id"]
            home = url_for("dashboard")
        else:
            session["staff_id"] = row["id"]
            home = url_for("staff_log")
        _start_session(table, row["id"])
        audit("login", table, row["id"], details=how or "", who=_who(table, row),
              site_id=row["location_id"] if table == "employees" else None)
        if must_change(row):
            return redirect(url_for("account_password"))
        return redirect(safe_next(home))

    def first_admin():
        """Create the first admin account. Needs the ADMIN_PASSWORD setup key."""
        f = request.form
        key = f.get("setup_key", "")
        name, username, password = f.get("name", "").strip(), f.get("username", "").strip(), f.get("password", "")
        problem = None
        keys = [k for k in (cfg["ADMIN_PASSWORD"], cfg.get("ADMIN_PASSWORD_2", "")) if k]
        if not key or not any([hmac.compare_digest(key.encode(), k.encode()) for k in keys]):
            problem = "The setup key is wrong. It's the ADMIN_PASSWORD (or ADMIN_PASSWORD_2) the server was started with."
        elif not name or not username or any(ch.isspace() for ch in username):
            problem = "Enter your full name and a username with no spaces."
        elif username_taken(username):
            problem = f"The username {username!r} is already used by a staff login. Choose another."
        elif password != f.get("confirm", ""):
            problem = "The two passwords don't match."
        else:
            problem = password_problem(password, username, name, cfg["PASSWORD_MIN_LENGTH"])
        if problem:
            audit("login_failed", "admins", "", {"setup": True, "reason": problem[:60]}, who=("anonymous", None, "Anonymous"))
            flash(problem, "error")
            return redirect(url_for("login"))
        db = get_db()
        cur = db.execute("""INSERT INTO admins (username, name, password_hash, created_by, created_at, password_changed_at)
                            VALUES (?, ?, ?, 'setup', ?, ?)""",
                         (username, name, hash_password(password), fmt(now()), fmt(now())))
        db.commit()
        session["admin"], session["admin_id"] = True, cur.lastrowid
        _start_session("admins", cur.lastrowid)
        audit("admin_created", "admins", cur.lastrowid, {"username": username, "first_admin": True},
              who=("admin", cur.lastrowid, name))
        flash(f"Welcome, {name}. Your admin account is ready. The setup key can no longer be used to sign in.", "ok")
        return redirect(url_for("dashboard"))

    @app.post("/admin/logout")
    def logout():
        admin = current_admin()
        if admin:
            audit("logout", who=("admin", admin["id"], admin["name"]))
        _end_session()
        return redirect(url_for("login"))

    # -------------------------------------------------------------- staff sign-in

    @app.post("/staff/logout")
    def staff_logout():
        staff = current_staff()
        if staff:
            audit("logout", who=("staff", staff["id"], staff["name"]))
        if not session.get("admin"):
            _end_session()
        else:
            session.pop("staff_id", None)
        return redirect(url_for("login"))

    # -------------------------------------------------------------- change own password

    @app.route("/account/password", methods=["GET", "POST"])
    def account_password():
        staff, admin = current_staff(), current_admin()
        row, table = (staff, "employees") if staff else (admin, "admins")
        if row is None:
            return redirect(url_for("login", next=request.path))
        if request.method == "POST":
            current, new, confirm = (request.form.get(k, "") for k in ("current", "password", "confirm"))
            if not check_password_hash(row["password_hash"], current):
                flash("Your current password is wrong.", "error")
            elif new != confirm:
                flash("The two new passwords don't match.", "error")
            elif new == current:
                flash("Choose a different password from your current one.", "error")
            else:
                problem = password_problem(new, row["username"], row["name"], cfg["PASSWORD_MIN_LENGTH"])
                if problem:
                    flash(problem, "error")
                else:
                    get_db().execute(f"UPDATE {table} SET password_hash = ?, must_change_password = 0, "
                                     "password_changed_at = ? WHERE id = ?",
                                     (hash_password(new), fmt(now()), row["id"]))
                    get_db().commit()
                    end_sessions(table, row["id"], keep_current=True)     # other devices sign in again
                    audit("password_changed", table, row["id"])
                    flash("Password changed.", "ok")
                    return redirect(url_for("staff_log") if staff else url_for("dashboard"))
        return render_template("account_password.html", forced=must_change(row), who=row)

    # -------------------------------------------------------------- admin accounts

    @app.route("/admin/users", methods=["GET", "POST"])
    @admin_required
    def admin_users():
        if request.method == "POST":
            f = request.form
            name, username, password = f.get("name", "").strip(), f.get("username", "").strip(), f.get("password", "")
            problem = None
            if not name or not username or any(ch.isspace() for ch in username):
                problem = "Enter a full name and a username with no spaces."
            elif username_taken(username):
                problem = f"The username {username!r} is already taken."
            else:
                problem = password_problem(password, username, name, cfg["PASSWORD_MIN_LENGTH"])
            if problem:
                flash(problem, "error")
            else:
                try:
                    cur = get_db().execute(
                        """INSERT INTO admins (username, name, password_hash, must_change_password, created_by,
                                               created_at, password_changed_at) VALUES (?, ?, ?, 1, ?, ?, ?)""",
                        (username, name, hash_password(password), actor_name(), fmt(now()), fmt(now())))
                    get_db().commit()
                    audit("admin_created", "admins", cur.lastrowid, {"username": username, "name": name})
                    flash(f"Admin account created for {name}. They'll be asked to choose a new password "
                          "when they first sign in.", "ok")
                    return redirect(url_for("admin_users"))
                except sqlite3.IntegrityError:
                    flash(f"The username {username!r} is already taken.", "error")
        admins = get_db().execute("SELECT * FROM admins ORDER BY active DESC, name COLLATE NOCASE").fetchall()
        return render_template("admin/users.html", admins=admins, now_ts=fmt(now()))

    @app.post("/admin/users/<int:admin_id>")
    @admin_required
    def admin_user_action(admin_id):
        db = get_db()
        row = db.execute("SELECT * FROM admins WHERE id = ?", (admin_id,)).fetchone()
        if row is None:
            abort(404)
        action = request.form.get("action", "")
        me = current_admin()
        if action in ("deactivate", "activate"):
            active_admins = db.execute("SELECT COUNT(*) FROM admins WHERE active = 1").fetchone()[0]
            if action == "deactivate" and row["id"] == me["id"]:
                flash("You can't deactivate your own account.", "error")
            elif action == "deactivate" and active_admins <= 1:
                flash("There must be at least one active admin.", "error")
            else:
                db.execute("UPDATE admins SET active = ? WHERE id = ?", (1 if action == "activate" else 0, admin_id))
                db.commit()
                if action == "deactivate":
                    end_sessions("admins", admin_id)
                audit("admin_updated", "admins", admin_id, {"active": action == "activate"})
                flash(f"{row['name']} {'reactivated' if action == 'activate' else 'deactivated'}.", "ok")
        elif action == "unlock":
            db.execute("UPDATE admins SET locked_until = NULL, failed_attempts = 0 WHERE id = ?", (admin_id,))
            db.commit()
            audit("account_unlocked", "admins", admin_id)
            flash(f"{row['name']} unlocked.", "ok")
        elif action == "reset_password":
            password = request.form.get("password", "")
            problem = password_problem(password, row["username"], row["name"], cfg["PASSWORD_MIN_LENGTH"])
            if problem:
                flash(problem, "error")
            else:
                db.execute("""UPDATE admins SET password_hash = ?, must_change_password = 1, failed_attempts = 0,
                              locked_until = NULL, password_changed_at = ? WHERE id = ?""",
                           (hash_password(password), fmt(now()), admin_id))
                db.commit()
                end_sessions("admins", admin_id, keep_current=admin_id == me["id"])
                audit("password_set", "admins", admin_id)
                flash(f"Temporary password set for {row['name']}. They must change it at their next sign-in.", "ok")
        else:
            abort(400)
        return redirect(url_for("admin_users"))

    # -------------------------------------------------------------- audit log viewer

    def audit_query():
        a = request.args
        start = a.get("start") or (now() - timedelta(days=6)).strftime("%Y-%m-%d")
        end = a.get("end") or now().strftime("%Y-%m-%d")
        sql, args = ["SELECT * FROM audit_log WHERE at BETWEEN ? AND ?"], [start + "T00:00:00", end + "T23:59:59"]
        if a.get("action") in ACTIONS:
            sql.append("AND action = ?")
            args.append(a["action"])
        if a.get("who"):
            sql.append("AND actor_name LIKE ?")
            args.append(f"%{a['who'][:80]}%")
        if a.get("entity"):
            sql.append("AND entity = ?")
            args.append(a["entity"][:40])
        where, site_args = sites.scope("site_id")
        sql.append(where)
        args += site_args
        return start, end, " ".join(sql), args

    @app.get("/admin/audit")
    @admin_required
    def audit_log():
        start, end, sql, args = audit_query()
        rows = get_db().execute(sql + " ORDER BY id DESC LIMIT 3000", args).fetchall()
        names = {"people": {r["id"]: r["name"] for r in get_db().execute("SELECT id, name FROM employees")},
                 "sites": sites.names()}
        rows = [dict(r, summary=audit_view.describe(r["details"], names)) for r in rows]
        entities = [r[0] for r in get_db().execute("SELECT DISTINCT entity FROM audit_log WHERE entity != '' ORDER BY 1")]
        verified = session.pop("audit_verified", None)
        return render_template("admin/audit.html", rows=rows, entities=entities, verified=verified,
                               f={"start": start, "end": end, "action": request.args.get("action", ""),
                                  "who": request.args.get("who", ""), "entity": request.args.get("entity", "")})

    @app.post("/admin/audit/verify")
    @admin_required
    def audit_verify():
        ok, count, bad = verify_chain()
        audit("audit_verified", details={"ok": ok, "rows": count, "first_bad_id": bad})
        session["audit_verified"] = {"ok": ok, "count": count, "bad": bad, "at": fmt(now())}
        return redirect(url_for("audit_log"))

    @app.get("/admin/audit.csv")
    @admin_required
    def audit_csv():
        start, end, sql, args = audit_query()
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", *AUDIT_FIELDS, "prev_hash", "hash"])
        for r in get_db().execute(sql + " ORDER BY id", args):
            w.writerow([r["id"], *(r[f] for f in AUDIT_FIELDS), r["prev_hash"], r["hash"]])
        audit("export", "audit_log", "", {"start": start, "end": end})
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=audit-log-{start}-to-{end}.csv"})

    return admin_required
