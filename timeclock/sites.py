"""Sites (locations): several facilities sharing one app.

Every person belongs to one site, and their records (scans, BA/UA results, Secondary Log,
movement plans, ETA Log) belong to that site with them. Log Book entries and incident
reports carry their own site. Each scan also records the site whose kiosk took it, which
is what "Onsite now" is based on.

Who sees what:
- Staff (Administrative, Case Managers, Security Monitors) see only their own site.
- The admin sees every site, or one site picked with the site switcher in the top bar.
- Each kiosk is opened at its own link, /kiosk/<code>.
"""
import re
import sqlite3

from flask import abort, current_app, flash, g, redirect, render_template, request, session, url_for

from .db import STAFF_CATEGORIES, fmt, get_db, now

_CODE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


# ------------------------------------------------------------------ who is signed in

def staff_allowed(emp):
    return bool(emp["active"]) and emp["category"] in STAFF_CATEGORIES


def current_staff():
    """The signed-in staff member, or None. Rechecked on every request, so deactivating
    someone or moving them out of a staff category ends their access straight away."""
    if "staff_user" not in g:
        g.staff_user = None
        sid = session.get("staff_id")
        if sid:
            emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (sid,)).fetchone()
            if emp and emp["password_hash"] and staff_allowed(emp):
                g.staff_user = emp
            else:
                session.pop("staff_id", None)
    return g.staff_user


# ------------------------------------------------------------------ site lookups

def all_sites(active_only=False):
    sql = "SELECT * FROM locations" + (" WHERE active = 1" if active_only else "") + " ORDER BY name COLLATE NOCASE"
    return get_db().execute(sql).fetchall()


def get_site(site_id):
    return get_db().execute("SELECT * FROM locations WHERE id = ?", (site_id,)).fetchone() if site_id else None


def site_by_code(code):
    return get_db().execute("SELECT * FROM locations WHERE code = ?", ((code or "").lower(),)).fetchone()


def default_site_id():
    return get_db().execute("SELECT MIN(id) FROM locations").fetchone()[0]


def names():
    """{site id: name}, for labelling rows."""
    return {r["id"]: r["name"] for r in get_db().execute("SELECT id, name FROM locations")}


# ------------------------------------------------------------------ the current scope

def current_site_id():
    """The site this request is limited to, or None for every site (admin only).

    The admin chooses with the site switcher; staff are always held to their own site."""
    if session.get("admin"):
        sid = session.get("site")
        if sid and get_site(sid) is None:
            session.pop("site", None)
            return None
        return sid
    staff = current_staff()
    if staff:
        return staff["location_id"]
    return None


def scope(column):
    """SQL fragment limiting `column` (e.g. "e.location_id") to the current site."""
    sid = current_site_id()
    return (f" AND {column} = ?", [sid]) if sid else ("", [])


def in_scope(location_id):
    sid = current_site_id()
    return sid is None or location_id == sid


RESIDENT_EDITORS = ("administrative", "case_manager")


def resident_editor():
    """May the person signed in edit residents' records (Edit page, photo, medications)? The admin, and
    Administrative staff and Case Managers (at their own site)."""
    if session.get("admin"):
        return True
    staff = current_staff()
    return bool(staff and staff["category"] in RESIDENT_EDITORS)


EMPLOYEE_ADDERS = ("administrative",)


def employee_adder():
    """May the person signed in add new people (staff and residents)? The admin, at any site, and
    Administrative staff, at their own site only. Giving someone a Staff Log login stays with the admin."""
    if session.get("admin"):
        return True
    staff = current_staff()
    return bool(staff and staff["category"] in EMPLOYEE_ADDERS)


def require(location_id):
    """404 for records belonging to another site, so their existence isn't revealed."""
    if not in_scope(location_id):
        abort(404)


def site_for_new_record(form_site=None, person=None):
    """Site to stamp on a new Log Book entry or incident report: the current site, else the
    site picked on the form (admin viewing all sites), else the person's, else the first."""
    sid = current_site_id()
    if sid:
        return sid
    if form_site and get_site(form_site):
        return form_site
    if person is not None:
        return person["location_id"]
    return default_site_id()


def employee_site(emp_id):
    row = get_db().execute("SELECT location_id FROM employees WHERE id = ?", (emp_id,)).fetchone()
    return row["location_id"] if row else None


# ------------------------------------------------------------------ routes

def parse_times(text):
    from .accountability import parse_times as parse   # imported here: accountability imports this module
    return parse(text)


def _audit(*a, **kw):
    from .security import audit   # imported here: security imports this module
    audit(*a, **kw)


def register(app, admin_required):

    @app.context_processor
    def _site_ctx():
        sid = current_site_id()
        return {"current_site": get_site(sid), "sites_list": all_sites(), "site_names": names(),
                "can_add_employees": employee_adder(), "can_edit_residents": resident_editor(),
                "default_count_times": current_app.config["COUNT_TIMES"]}

    @app.post("/admin/site")
    @admin_required
    def switch_site():
        sid = request.form.get("site_id", type=int)
        if sid and get_site(sid):
            session["site"] = sid
        else:
            session.pop("site", None)
        back = request.form.get("next", "")
        return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("dashboard"))

    def counts():
        return {r["location_id"]: r for r in get_db().execute(
            """SELECT location_id, SUM(active) AS people, COUNT(*) AS "all",
                      SUM(CASE WHEN active = 1 AND category IN ('in_house_resident', 'home_detention_resident')
                          THEN 1 ELSE 0 END) AS residents
               FROM employees GROUP BY location_id""")}

    def read_form():
        v = {k: request.form.get(k, "").strip() for k in ("name", "code", "address", "phone", "count_times")}
        v["code"] = v["code"].lower()
        v["active"] = 1 if request.form.get("active") else 0
        errors = []
        if not v["name"]:
            errors.append("Give the site a name.")
        if not _CODE.match(v["code"]):
            errors.append("The kiosk code can use lower-case letters, numbers and dashes, e.g. downtown or site-2.")
        v["name"], v["address"], v["phone"] = v["name"][:100], v["address"][:200], v["phone"][:40]
        try:
            v["count_times"] = ", ".join(parse_times(v["count_times"]))
        except ValueError as e:
            errors.append(f"Count times must be 24-hour HH:MM separated by commas, e.g. 00:00, 06:00, 12:00 "
                          f"({e} isn't).")
        return v, errors

    @app.route("/admin/locations", methods=["GET", "POST"])
    @admin_required
    def locations():
        if request.method == "POST":
            v, errors = read_form()
            if not errors:
                try:
                    cur = get_db().execute("""INSERT INTO locations (name, code, address, phone, active, created_at,
                                                               count_times)
                                        VALUES (?, ?, ?, ?, 1, ?, ?)""",
                                     (v["name"], v["code"], v["address"], v["phone"], fmt(now()), v["count_times"]))
                    get_db().commit()
                    _audit("site_created", "locations", cur.lastrowid, {"name": v["name"], "code": v["code"]},
                           site_id=cur.lastrowid)
                    flash(f"Added {v['name']}. Its kiosk is at /kiosk/{v['code']}.", "ok")
                    return redirect(url_for("locations"))
                except sqlite3.IntegrityError:
                    errors.append(f"The kiosk code {v['code']!r} is already used by another site.")
            for e in errors:
                flash(e, "error")
            return render_template("admin/locations.html", sites=all_sites(), counts=counts(), v=v)
        return render_template("admin/locations.html", sites=all_sites(), counts=counts(), v={})

    def _back(default, site_id=None):
        """After an inline edit on the Sites list, go back to it (with the site's form open on a mistake)."""
        from .security import safe_back           # security imports this module
        back = safe_back(default)
        return back + f"#site-{site_id}" if site_id and back != default else back

    @app.route("/admin/locations/<int:site_id>", methods=["GET", "POST"])
    @admin_required
    def location_edit(site_id):
        site = get_site(site_id)
        if site is None:
            abort(404)
        db = get_db()
        people = db.execute("SELECT COUNT(*) FROM employees WHERE location_id = ?", (site_id,)).fetchone()[0]
        if request.method == "POST":
            if request.form.get("action") == "delete":
                if people:
                    flash("Move everyone to another site before deleting this one.", "error")
                elif db.execute("SELECT COUNT(*) FROM locations").fetchone()[0] <= 1:
                    flash("You need at least one site.", "error")
                elif db.execute("""SELECT (SELECT COUNT(*) FROM logbook WHERE location_id = :s)
                                        + (SELECT COUNT(*) FROM incidents WHERE location_id = :s)
                                        + (SELECT COUNT(*) FROM rooms WHERE location_id = :s)
                                        + (SELECT COUNT(*) FROM visitor_log WHERE location_id = :s)
                                        + (SELECT COUNT(*) FROM punches WHERE location_id = :s)""",
                                {"s": site_id}).fetchone()[0]:
                    flash("This site has records (scans, rooms, visits, Log Book or incident reports), so it can't be deleted. "
                          "Untick Active instead.", "error")
                else:
                    db.execute("UPDATE unknown_scans SET location_id = NULL WHERE location_id = ?", (site_id,))
                    db.execute("DELETE FROM locations WHERE id = ?", (site_id,))
                    db.commit()
                    _audit("site_deleted", "locations", site_id, {"name": site["name"]}, site_id=None)
                    if session.get("site") == site_id:
                        session.pop("site", None)
                    flash(f"Deleted {site['name']}.", "ok")
                    return redirect(url_for("locations"))
                return redirect(_back(url_for("location_edit", site_id=site_id), site_id))
            v, errors = read_form()
            if not errors:
                try:
                    db.execute("UPDATE locations SET name = ?, code = ?, address = ?, phone = ?, active = ?, "
                               "count_times = ? WHERE id = ?",
                               (v["name"], v["code"], v["address"], v["phone"], v["active"], v["count_times"],
                                site_id))
                    db.commit()
                    changes = {k: [site[k], v[k]] for k in ("name", "code", "address", "phone", "active", "count_times")
                               if site[k] != v[k]}
                    if changes:
                        _audit("site_updated", "locations", site_id, changes, site_id=site_id)
                    flash("Site saved.", "ok")
                    return redirect(_back(url_for("locations")))
                except sqlite3.IntegrityError:
                    errors.append(f"The kiosk code {v['code']!r} is already used by another site.")
            for e in errors:
                flash(e, "error")
            if request.form.get("back"):                # opened inline on the Sites list: show it there again
                return render_template("admin/locations.html", sites=all_sites(), counts=counts(), v={},
                                       edit_id=site_id, edit_v=v)
            return render_template("admin/location_edit.html", site=site, v=v, people=people)
        return render_template("admin/location_edit.html", site=site, v=dict(site), people=people)
