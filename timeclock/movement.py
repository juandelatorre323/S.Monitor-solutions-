"""Movement plans: where a resident may go, when they leave and when they're due back.

Case Managers (and the admin) create and edit plans for any In House or Home Detention
Resident. Other staff can view them. Only the admin can delete.
"""
import re
from datetime import datetime, timedelta

from flask import abort, flash, redirect, render_template, request, session, url_for

from . import sites
from .security import actor_name, audit
from .db import RESIDENT_CATEGORIES, fmt, get_db, now

PURPOSES = ["Employment", "Job search", "Medical", "Treatment / counseling", "Court / legal",
            "Probation / parole office", "Education", "Religious services", "Family / personal",
            "Shopping / errands", "Other"]
STATUSES = {"PENDING": "Pending", "APPROVED": "Approved", "DENIED": "Denied", "CANCELLED": "Cancelled"}
EDITOR_CATEGORIES = ("case_manager",)
FIELDS = ("employee_id", "plan_date", "depart_time", "return_time", "destination", "address",
          "purpose", "transport", "contact_phone", "notes", "status")
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def register(app, staff_required, current_staff):
    """Add the movement plan routes. staff_required/current_staff come from the app factory."""

    def can_edit():
        staff = current_staff()
        return bool(session.get("admin")) or bool(staff and staff["category"] in EDITOR_CATEGORIES)

    who = actor_name

    def residents(include_id=None):
        """Active residents, plus a specific (possibly deactivated) one being edited."""
        marks = ",".join("?" * len(RESIDENT_CATEGORIES))
        where, args = sites.scope("location_id")
        return get_db().execute(
            f"""SELECT id, name, category FROM employees
                WHERE category IN ({marks}) AND (active = 1 OR id = ?){where}
                ORDER BY name COLLATE NOCASE""", (*RESIDENT_CATEGORIES, include_id or 0, *args)).fetchall()

    def get_plan(plan_id):
        plan = get_db().execute(
            """SELECT m.*, e.name, e.category, e.location_id FROM movement_plans m
               JOIN employees e ON e.id = m.employee_id WHERE m.id = ?""", (plan_id,)).fetchone()
        if plan is None:
            abort(404)
        sites.require(plan["location_id"])
        return plan

    def read_form():
        """Validate the submitted form. Returns (values, errors)."""
        v = {k: request.form.get(k, "").strip() for k in FIELDS}
        errors = []
        try:
            v["employee_id"] = int(v["employee_id"])
        except ValueError:
            v["employee_id"] = None
        emp = get_db().execute("SELECT category, location_id FROM employees WHERE id = ?",
                               (v["employee_id"],)).fetchone() if v["employee_id"] else None
        if emp is None or emp["category"] not in RESIDENT_CATEGORIES or not sites.in_scope(emp["location_id"]):
            errors.append("Pick an In House or Home Detention Resident.")
        try:
            datetime.strptime(v["plan_date"], "%Y-%m-%d")
        except ValueError:
            errors.append("Pick a date.")
        for key, label in (("depart_time", "Leave"), ("return_time", "Return")):
            if not _HHMM.match(v[key]):
                errors.append(f"{label} time must be 24-hour HH:MM, e.g. 07:30 or 17:45.")
        if not errors and v["return_time"] <= v["depart_time"]:
            errors.append("Return time must be after the leave time.")
        if not v["destination"]:
            errors.append("Destination is required.")
        if v["purpose"] not in PURPOSES:
            errors.append("Pick a purpose.")
        if v["status"] not in STATUSES:
            errors.append("Pick a status.")
        for key, limit in (("destination", 200), ("address", 300), ("transport", 100),
                           ("contact_phone", 40), ("notes", 2000)):
            v[key] = v[key][:limit]
        return v, errors

    def render_form(plan=None, values=None, copy_of=None):
        return render_template(
            "movement/form.html", plan=plan, v=values or {}, copy_of=copy_of,
            residents=residents(include_id=(values or {}).get("employee_id")),
            purposes=PURPOSES, statuses=STATUSES, editable=can_edit())

    @app.get("/movement")
    @staff_required
    def movement_list():
        today = now().strftime("%Y-%m-%d")
        emp_id = request.args.get("employee", type=int)
        status = request.args.get("status", "")
        status = status if status in STATUSES else ""
        start = request.args.get("start", "")
        end = request.args.get("end", "")
        if not any(k in request.args for k in ("employee", "status", "start", "end")):
            start, end = today, (now() + timedelta(days=13)).strftime("%Y-%m-%d")
        where, args = sites.scope("e.location_id")
        sql = ["""SELECT m.*, e.name, e.category, e.location_id FROM movement_plans m
                  JOIN employees e ON e.id = m.employee_id WHERE 1=1""" + where]
        for cond, val in (("m.employee_id = ?", emp_id), ("m.status = ?", status),
                          ("m.plan_date >= ?", start), ("m.plan_date <= ?", end)):
            if val:
                sql.append("AND " + cond)
                args.append(val)
        sql.append("ORDER BY m.plan_date, m.depart_time, e.name COLLATE NOCASE LIMIT 2000")
        plans = get_db().execute(" ".join(sql), args).fetchall()

        # Per-resident overview: upcoming approved/pending plans.
        marks = ",".join("?" * len(RESIDENT_CATEGORIES))
        site_where, site_args = sites.scope("e.location_id")
        overview = get_db().execute(
            f"""SELECT e.id, e.name, e.category,
                       SUM(CASE WHEN m.status = 'APPROVED' THEN 1 ELSE 0 END) AS approved,
                       SUM(CASE WHEN m.status = 'PENDING' THEN 1 ELSE 0 END) AS pending,
                       MIN(m.plan_date || ' ' || m.depart_time) AS next_out
                FROM employees e
                LEFT JOIN movement_plans m ON m.employee_id = e.id AND m.plan_date >= ?
                     AND m.status IN ('APPROVED', 'PENDING')
                WHERE e.category IN ({marks}) AND e.active = 1{site_where}
                GROUP BY e.id ORDER BY e.name COLLATE NOCASE""",
            (today, *RESIDENT_CATEGORIES, *site_args)).fetchall()
        return render_template(
            "movement/list.html", plans=plans, overview=overview, residents=residents(),
            statuses=STATUSES, editable=can_edit(), today=today,
            f={"employee": emp_id, "status": status, "start": start, "end": end})

    @app.route("/movement/new", methods=["GET", "POST"])
    @staff_required
    def movement_new():
        if not can_edit():
            abort(403)
        if request.method == "POST":
            v, errors = read_form()
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_form(values=v)
            at, by = fmt(now()), who()
            cur = get_db().execute(
                f"""INSERT INTO movement_plans ({", ".join(FIELDS)}, created_by, created_at)
                    VALUES ({", ".join("?" * len(FIELDS))}, ?, ?)""",
                (*(v[k] for k in FIELDS), by, at))
            get_db().commit()
            audit("plan_created", "movement_plans", cur.lastrowid, {k: v[k] for k in FIELDS if k != "notes"},
                  site_id=sites.employee_site(v["employee_id"]))
            flash("Movement plan added.", "ok")
            return redirect(url_for("movement_edit", plan_id=cur.lastrowid))
        # Blank form, optionally pre-filled from ?resident= or copied from ?copy=<plan id>.
        copy_id = request.args.get("copy", type=int)
        if copy_id:
            src = get_plan(copy_id)
            values = {k: src[k] for k in FIELDS}
            values.update(plan_date=(now() + timedelta(days=1)).strftime("%Y-%m-%d"), status="PENDING")
            return render_form(values=values, copy_of=src)
        values = {"employee_id": request.args.get("resident", type=int),
                  "plan_date": now().strftime("%Y-%m-%d"), "status": "PENDING"}
        return render_form(values=values)

    @app.route("/movement/<int:plan_id>", methods=["GET", "POST"])
    @staff_required
    def movement_edit(plan_id):
        plan = get_plan(plan_id)
        if request.method == "POST":
            if not can_edit():
                abort(403)
            v, errors = read_form()
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_form(plan=plan, values=v)
            get_db().execute(
                f"""UPDATE movement_plans SET {", ".join(k + " = ?" for k in FIELDS)},
                    updated_by = ?, updated_at = ? WHERE id = ?""",
                (*(v[k] for k in FIELDS), who(), fmt(now()), plan_id))
            get_db().commit()
            changes = {k: [plan[k], v[k]] for k in FIELDS if plan[k] != v[k]}
            if changes:
                audit("plan_updated", "movement_plans", plan_id, changes, site_id=sites.employee_site(v["employee_id"]))
            flash("Movement plan saved.", "ok")
            return redirect(url_for("movement_edit", plan_id=plan_id))
        return render_form(plan=plan, values={k: plan[k] for k in FIELDS})

    # Plans are never deleted. A plan that won't happen is set to Cancelled, which keeps the history.
