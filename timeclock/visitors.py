"""Visitor Log (Accountability): visits to In House Residents.

Staff sign a visitor in (who they are, who they're seeing, ID checked) and out. Entries can't be edited
or deleted; the admin can void one with a reason and it stays on record, struck through. Visitors who
haven't signed out are on the fire drill roster. A visit to a resident in isolation or quarantine needs
to be confirmed.
"""
import csv
import io
import re
from datetime import datetime, timedelta

from flask import Response, abort, flash, redirect, render_template, request, url_for

from . import beds, sites
from .db import fmt, get_db, now
from .security import actor_name, audit

TYPES = ["Family", "Friend", "Attorney", "Clergy", "Probation / law enforcement", "Employer", "Social services", "Other"]
ID_TYPES = ["Driver's license", "State ID", "Passport", "Military ID", "Agency badge", "Other photo ID"]
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS visitor_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    location_id  INTEGER NOT NULL REFERENCES locations(id),
    employee_id  INTEGER NOT NULL REFERENCES employees(id),     -- the resident visited
    visitor      TEXT NOT NULL,
    type         TEXT NOT NULL,
    phone        TEXT NOT NULL DEFAULT '',
    id_type      TEXT NOT NULL,              -- the kind of ID checked; its number isn't kept
    approved     INTEGER NOT NULL DEFAULT 0, -- staff checked the approved visitor list
    badge        TEXT NOT NULL DEFAULT '',
    note         TEXT NOT NULL DEFAULT '',
    arrived_at   TEXT NOT NULL,
    left_at      TEXT,
    created_by   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    left_by      TEXT,
    voided_at    TEXT,
    voided_by    TEXT,
    void_reason  TEXT
);
CREATE INDEX IF NOT EXISTS idx_visitor_log_at ON visitor_log(location_id, arrived_at);
"""


def migrate(db):
    db.executescript(SCHEMA)


def here_now(site_id=None):
    return get_db().execute(
        f"""SELECT v.*, e.name FROM visitor_log v JOIN employees e ON e.id = v.employee_id
            WHERE v.left_at IS NULL AND v.voided_at IS NULL {"AND v.location_id = ?" if site_id else ""}
            ORDER BY v.arrived_at""", (site_id,) if site_id else ()).fetchall()


def _when(date, time):
    try:
        return fmt(datetime.strptime(f"{date}T{time}", "%Y-%m-%dT%H:%M")) if _HHMM.match(time or "") else None
    except ValueError:
        return None


def register(app, staff_required, admin_required):

    def residents():
        where, args = sites.scope("e.location_id")
        return get_db().execute(
            f"""SELECT e.*, f.kind AS flag FROM employees e
                LEFT JOIN isolation_flags f ON f.employee_id = e.id AND f.ended_at IS NULL
                WHERE e.active = 1 AND e.category = ?{where} ORDER BY e.name COLLATE NOCASE""", (beds.HOUSED, *args)).fetchall()

    def filters():
        a, today = request.args, now().strftime("%Y-%m-%d")
        date = lambda k: a.get(k) if re.fullmatch(r"\d{4}-\d\d-\d\d", a.get(k, "")) else ""
        f = {"start": date("start"), "end": date("end"), "employee": a.get("employee", type=int),
             "q": a.get("q", "").strip()[:80]}
        if not any(f.values()):
            f["start"], f["end"] = fmt(now() - timedelta(days=6))[:10], today
        return f

    def entries(f):
        where, args = sites.scope("v.location_id")
        for cond, v in (("v.arrived_at >= ?", f["start"]), ("v.arrived_at <= ?", f["end"] and f["end"] + "T23:59:59"),
                        ("v.employee_id = ?", f["employee"]), ("v.visitor LIKE ?", f["q"] and f"%{f['q']}%")):
            if v:
                where += " AND " + cond
                args.append(v)
        return get_db().execute(f"""SELECT v.*, e.name FROM visitor_log v JOIN employees e ON e.id = v.employee_id
                                    WHERE 1=1{where} ORDER BY v.arrived_at DESC, v.id DESC LIMIT 2000""", args).fetchall()

    def page(v=None):
        f = filters()
        current = now()
        return render_template("accountability/visitors.html", here=here_now(sites.current_site_id()), entries=entries(f),
                               f=f, v=v or {}, residents=residents(), types=TYPES, id_types=ID_TYPES,
                               today=current.strftime("%Y-%m-%d"), now_hm=current.strftime("%H:%M"))

    @app.get("/accountability/visitors")
    @staff_required
    def visitor_log():
        return page()

    @app.post("/accountability/visitors")
    @staff_required
    def visitor_add():
        f, db = request.form, get_db()
        text = lambda k, n: f.get(k, "").strip()[:n]
        emp = next((r for r in residents() if r["id"] == f.get("employee_id", type=int)), None)
        visitor, arrived = " ".join(text("visitor", 120).split()), _when(f.get("date"), text("time", 5))
        problem = None
        if emp is None:
            problem = "Choose the In House Resident they're visiting."
        elif not visitor:
            problem = "Enter the visitor's full name."
        elif f.get("type") not in TYPES or f.get("id_type") not in ID_TYPES:
            problem = "Pick the kind of visitor and the ID you checked."
        elif not arrived:
            problem = "Enter a date and a 24-hour time (HH:MM)."
        elif arrived > fmt(now() + timedelta(minutes=5)):
            problem = "That time is in the future."
        elif emp["flag"] and not f.get("isolation_ok"):
            problem = (f"{emp['name']} is in {beds.FLAGS[emp['flag']].lower()}. If the visit has been cleared, tick "
                       "the box to allow it.")
        elif any(x["visitor"].lower() == visitor.lower() and x["employee_id"] == emp["id"]
                 for x in here_now(emp["location_id"])):
            problem = f"{visitor} is already signed in to see {emp['name']}."
        if problem:
            flash(problem, "error")
            return page(f)
        cur = db.execute(
            """INSERT INTO visitor_log (location_id, employee_id, visitor, type, phone, id_type, approved, badge, note,
                                        arrived_at, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (emp["location_id"], emp["id"], visitor, f["type"], text("phone", 40), f["id_type"],
             1 if f.get("approved") else 0, text("badge", 20), text("note", 1000), arrived, actor_name(), fmt(now())))
        db.commit()
        audit("visitor_in", "visitor_log", cur.lastrowid,
              {"resident": emp["name"], "visitor": visitor, "arrived": arrived,
               **({"confirmed": f"Visit allowed during {beds.FLAGS[emp['flag']].lower()}"} if emp["flag"] else {})},
              site_id=emp["location_id"])
        flash(f"{visitor} signed in to see {emp['name']}.", "ok")
        return redirect(url_for("visitor_log"))

    def get_visit(visit_id):
        row = get_db().execute("SELECT * FROM visitor_log WHERE id = ?", (visit_id,)).fetchone()
        if row is None:
            abort(404)
        sites.require(row["location_id"])
        return row

    @app.post("/accountability/visitors/<int:visit_id>/out")
    @staff_required
    def visitor_out(visit_id):
        row, f = get_visit(visit_id), request.form
        left = _when(f.get("date"), f.get("time", "").strip()) if f.get("time") else fmt(now())
        if row["voided_at"] or row["left_at"]:
            flash(f"{row['visitor']} is already signed out.", "error")
        elif not left or left[:16] < row["arrived_at"][:16] or left > fmt(now() + timedelta(minutes=5)):
            flash("Enter a time between when they arrived and now.", "error")
        elif get_db().execute("UPDATE visitor_log SET left_at = ?, left_by = ? WHERE id = ? AND left_at IS NULL",
                              (left, actor_name(), visit_id)).rowcount:
            get_db().commit()
            audit("visitor_out", "visitor_log", visit_id, {"visitor": row["visitor"], "left": left},
                  site_id=row["location_id"])
            flash(f"{row['visitor']} signed out.", "ok")
        return redirect(url_for("visitor_log"))

    @app.post("/accountability/visitors/<int:visit_id>/void")
    @admin_required
    def visitor_void(visit_id):
        row, reason = get_visit(visit_id), request.form.get("reason", "").strip()[:300]
        if row["voided_at"] or not reason:
            flash("Give a reason for voiding the entry." if not reason else "That entry is already voided.", "error")
        else:
            get_db().execute("UPDATE visitor_log SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
                             (fmt(now()), actor_name(), reason, visit_id))
            get_db().commit()
            audit("visitor_voided", "visitor_log", visit_id, {"visitor": row["visitor"], "reason": reason},
                  site_id=row["location_id"])
            flash("Entry voided. It stays in the log, struck through.", "ok")
        return redirect(url_for("visitor_log"))

    @app.get("/admin/visitors.csv")
    @admin_required
    def export_visitors():
        f, names, buf = filters(), sites.names(), io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "site", "resident", "visitor", "type", "phone", "id_checked", "approved_list", "visitor_badge",
                    "arrived", "left", "note", "signed_in_by", "signed_out_by", "voided_at", "voided_by", "void_reason"])
        # A leading = + - @ would run as a formula when the file is opened in a spreadsheet.
        safe = lambda x: "'" + x if isinstance(x, str) and x[:1] in "=+-@" and x else x
        for r in reversed(entries(f)):
            w.writerow([safe(x) for x in (
                r["id"], names.get(r["location_id"], ""), r["name"], r["visitor"], r["type"], r["phone"], r["id_type"],
                "yes" if r["approved"] else "no", r["badge"], r["arrived_at"], r["left_at"] or "", r["note"],
                r["created_by"], r["left_by"] or "", r["voided_at"] or "", r["voided_by"] or "", r["void_reason"] or "")])
        name = f"visitor-log-{f['start'] or 'all'}-to-{f['end'] or 'all'}.csv"
        audit("export", "visitor_log", "", {"file": name, "employee": f["employee"]})
        return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename={name}"})
