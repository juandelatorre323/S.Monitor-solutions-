"""Resident photos.

The admin adds or replaces a resident's photo on their record (a file, or the camera on a phone
or tablet). Photos are stored as files beside the database (PHOTO_DIR), never in the public
static folder, and are only served to signed-in staff for residents at their own site.
Replacing or removing a photo keeps the old file, and each change is in the audit log.
"""
import os

from flask import abort, current_app, flash, redirect, request, send_file, url_for

from . import sites
from .db import RESIDENT_CATEGORIES, fmt, get_db, now
from .security import actor_name, audit, safe_back

MAX_BYTES = 5 * 1024 * 1024
# Recognised by their first bytes, not by the file name the browser sends.
TYPES = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


def sniff(data):
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def migrate(db):
    have = {r["name"] for r in db.execute("PRAGMA table_info(employees)")}
    for col in ("photo TEXT", "photo_at TEXT", "photo_by TEXT"):
        if col.split()[0] not in have:
            db.execute(f"ALTER TABLE employees ADD COLUMN {col}")
    db.commit()


def register(app, admin_required, staff_required):
    app.config.setdefault("PHOTO_DIR", os.path.join(os.path.dirname(os.path.abspath(app.config["DATABASE"])),
                                                    "photos"))
    with app.app_context():
        migrate(get_db())

    def resident(emp_id):
        emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone()
        if emp is None or emp["category"] not in RESIDENT_CATEGORIES:
            abort(404)
        sites.require(emp["location_id"])
        return emp

    @app.post("/admin/employees/<int:emp_id>/photo")
    @staff_required
    def resident_photo_upload(emp_id):
        if not sites.resident_editor():
            abort(403)
        emp = resident(emp_id)
        back = redirect(safe_back(url_for("edit_employee", emp_id=emp_id) + "#photo"))
        if request.form.get("action") == "remove":
            if emp["photo"]:
                get_db().execute("UPDATE employees SET photo = NULL, photo_at = ?, photo_by = ? WHERE id = ?",
                                 (fmt(now()), actor_name(), emp_id))
                get_db().commit()
                audit("photo_removed", "employees", emp_id, {"file": emp["photo"]}, site_id=emp["location_id"])
                flash(f"Photo removed from {emp['name']}'s record. The file is kept.", "ok")
            return back
        f = request.files.get("photo")
        data = f.read(MAX_BYTES + 1) if f else b""
        kind = sniff(data)
        if not data:
            flash("Choose a photo, or take one with the camera.", "error")
        elif len(data) > MAX_BYTES:
            flash("That photo is too large. Use one under 5 MB.", "error")
        elif kind is None:
            flash("Use a JPEG, PNG or WebP photo.", "error")
        else:
            os.makedirs(current_app.config["PHOTO_DIR"], exist_ok=True)
            at = now()
            name = f"{emp_id}-{at:%Y%m%d-%H%M%S}.{kind}"
            with open(os.path.join(current_app.config["PHOTO_DIR"], name), "wb") as out:
                out.write(data)
            get_db().execute("UPDATE employees SET photo = ?, photo_at = ?, photo_by = ? WHERE id = ?",
                             (name, fmt(at), actor_name(), emp_id))
            get_db().commit()
            audit("photo_replaced" if emp["photo"] else "photo_added", "employees", emp_id,
                  {"file": name, "bytes": len(data), "before": {"file": emp["photo"]}} if emp["photo"]
                  else {"file": name, "bytes": len(data)}, site_id=emp["location_id"])
            flash(f"Photo saved for {emp['name']}.", "ok")
        return back

    @app.get("/residents/<int:emp_id>/photo")
    @staff_required
    def resident_photo(emp_id):
        emp = resident(emp_id)
        if not emp["photo"]:
            abort(404)
        path = os.path.join(current_app.config["PHOTO_DIR"], os.path.basename(emp["photo"]))
        if not os.path.isfile(path):
            abort(404)
        resp = send_file(path, mimetype=TYPES[emp["photo"].rsplit(".", 1)[-1]], max_age=0)
        resp.headers["Cache-Control"] = "private, no-store"
        return resp
