"""Approved kiosks: badge scans are only accepted from devices an admin has approved.

The kiosk page is on the internet, so without this anyone who knows a badge number could send it
from their own phone. An admin signs in on the kiosk once and approves it: the browser gets a long
random token in a cookie that page scripts can't read, and only the token's hash is stored here.
/api/scan then refuses every other device. Readers that don't use the kiosk page (reader_bridge.py)
send SCAN_API_KEY instead.

Scans are limited once the first kiosk is approved or SCAN_API_KEY is set. Removing every kiosk
doesn't lift the limit.
"""
import hashlib
import hmac
import secrets

from flask import abort, current_app, flash, g, make_response, redirect, render_template, request, session, url_for

from . import sites
from .db import fmt, get_db, now
from .security import actor_name, audit

COOKIE = "kiosk_device"
MAX_AGE = 400 * 24 * 3600        # the longest browsers allow; renewed each time the kiosk page opens

SCHEMA = """
CREATE TABLE IF NOT EXISTS kiosk_devices (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    location_id INTEGER NOT NULL,            -- scans from this device are recorded at this site
    token_hash  TEXT NOT NULL UNIQUE,
    approved_by TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    removed_by  TEXT,
    removed_at  TEXT
);
"""


def migrate(db):
    db.executescript(SCHEMA)


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def device():
    """The approved kiosk this request comes from (at an active site), or None."""
    if "kiosk_device" not in g:
        token = request.cookies.get(COOKIE, "")
        g.kiosk_device = get_db().execute(
            """SELECT k.* FROM kiosk_devices k JOIN locations l ON l.id = k.location_id AND l.active = 1
               WHERE k.token_hash = ? AND k.removed_at IS NULL""", (_hash(token),)).fetchone() if token else None
    return g.kiosk_device


def limited():
    """Are scans limited to approved devices yet?"""
    return bool(current_app.config["SCAN_API_KEY"]) or \
        get_db().execute("SELECT 1 FROM kiosk_devices LIMIT 1").fetchone() is not None


def may_scan(site=None):
    """May this device record a scan (at `site`, when one is named)?"""
    key = current_app.config["SCAN_API_KEY"]
    if key and hmac.compare_digest(key.encode(), request.headers.get("X-Scan-Key", "").encode()):
        return True
    d = device()
    if d is not None:
        return site is None or site["id"] == d["location_id"]
    return not limited()


def may_see_names(site):
    """May this device see who is onsite at `site`? Approved kiosks at that site, and anyone signed in
    who can see it. Unlike scans, this never depends on limited()."""
    d = device()
    if d is not None and d["location_id"] == site["id"]:
        return True
    return bool(session.get("admin") or sites.current_staff()) and sites.in_scope(site["id"])


def set_cookie(resp, token):
    resp.set_cookie(COOKIE, token, max_age=MAX_AGE, httponly=True, samesite="Strict",
                    secure=current_app.config["SESSION_COOKIE_SECURE"])


def register(app, admin_required):

    @app.context_processor
    def _kiosk_ctx():
        return {"scans_limited": limited}

    @app.route("/admin/kiosks", methods=["GET", "POST"])
    @admin_required
    def kiosk_devices():
        db = get_db()
        if request.method == "POST":
            name = request.form.get("name", "").strip()[:60]
            site = sites.get_site(request.form.get("location_id", type=int))
            if not name or site is None or not site["active"]:
                flash("Enter a name and pick an active site.", "error")
                return redirect(url_for("kiosk_devices"))
            old = device()
            if old is not None:                 # approved again: the new approval replaces the old one
                db.execute("UPDATE kiosk_devices SET removed_by = ?, removed_at = ? WHERE id = ?",
                           (actor_name(), fmt(now()), old["id"]))
            token = secrets.token_urlsafe(32)
            cur = db.execute("INSERT INTO kiosk_devices (name, location_id, token_hash, approved_by, approved_at) "
                             "VALUES (?, ?, ?, ?, ?)", (name, site["id"], _hash(token), actor_name(), fmt(now())))
            db.commit()
            audit("kiosk_approved", "kiosk_devices", cur.lastrowid, {"name": name}, site_id=site["id"])
            flash(f"This device is now an approved kiosk for {site['name']}. Log out before leaving it.", "ok")
            resp = make_response(redirect(url_for("kiosk_devices")))
            set_cookie(resp, token)
            return resp
        rows = db.execute("""SELECT k.*, l.name AS site, l.active AS site_active FROM kiosk_devices k
                             LEFT JOIN locations l ON l.id = k.location_id
                             ORDER BY k.removed_at IS NOT NULL, k.id DESC""").fetchall()
        return render_template("admin/kiosks.html", rows=rows, this=device(),
                               sites=sites.all_sites(active_only=True))

    @app.post("/admin/kiosks/<int:kiosk_id>/remove")
    @admin_required
    def kiosk_remove(kiosk_id):
        db = get_db()
        row = db.execute("SELECT * FROM kiosk_devices WHERE id = ?", (kiosk_id,)).fetchone()
        if row is None:
            abort(404)
        if not row["removed_at"]:
            db.execute("UPDATE kiosk_devices SET removed_by = ?, removed_at = ? WHERE id = ?",
                       (actor_name(), fmt(now()), kiosk_id))
            db.commit()
            audit("kiosk_removed", "kiosk_devices", kiosk_id, {"name": row["name"]}, site_id=row["location_id"])
            flash(f"{row['name']} can no longer take scans.", "ok")
        return redirect(url_for("kiosk_devices"))
