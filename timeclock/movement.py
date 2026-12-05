"""Movement plans: where a resident may go, when they leave and when they're due back.

Case Managers (and the admin) create and edit plans for any In House or Home Detention
Resident. Other staff can view them. Plans are never deleted; a plan that won't happen is
cancelled.

Religious services log: the paper "Request to Attend Religious Services" form, kept online.
Each request records the resident's register number, the church, its phone and address, how
the resident is getting there and with whom, the service date and start time, the leave and
return times, and whether the resident signed the request. A Case Manager or the admin
approves it (the program manager approval on the paper form). Each request creates its own
movement plan, so the ETA Log tracks the trip like any other. On return, staff verify the
service: whether the resident brought back the service bulletin / program, by whom and when.
A verified request can't be changed (a database trigger enforces it).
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
TRANSPORT_MODES = ["POV", "T/P", "Bus", "Walk", "Taxi", "Bike", "Uber/Lyft"]
TRANSPORT_HELP = {"POV": "Privately owned vehicle", "T/P": "Third-party ride"}
RELIGIOUS = "Religious services"
RR_FIELDS = ("reg_no", "church", "phone", "address", "city_state_zip", "transport", "with_whom", "service_start",
             "resident_signed", "notes")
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
        linked = get_db().execute("SELECT id FROM religious_requests WHERE plan_id = ?", (plan_id,)).fetchone()
        if linked:                       # kept in step with its religious service request
            return redirect(url_for("religious_view", rid=linked["id"]))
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

    # ---------------------------------------------------------------- religious services log

    def get_request(rid):
        rr = get_db().execute(
            """SELECT r.*, m.plan_date, m.depart_time, m.return_time, m.status, e.name, e.category, e.location_id
               FROM religious_requests r JOIN movement_plans m ON m.id = r.plan_id
               JOIN employees e ON e.id = r.employee_id WHERE r.id = ?""", (rid,)).fetchone()
        if rr is None:
            abort(404)
        sites.require(rr["location_id"])
        return rr

    def ended(rr):
        """True once the planned return time has passed."""
        return f"{rr['plan_date']} {rr['return_time']}" <= now().strftime("%Y-%m-%d %H:%M")

    def read_religious():
        f = request.form
        v = {k: f.get(k, "").strip() for k in ("employee_id", "plan_date", "depart_time", "return_time", "status",
                                                 *RR_FIELDS)}
        v["resident_signed"] = 1 if f.get("resident_signed") else 0
        errors = []
        try:
            v["employee_id"] = int(v["employee_id"])
        except ValueError:
            v["employee_id"] = None
        emp = get_db().execute("SELECT category, location_id FROM employees WHERE id = ?",
                               (v["employee_id"],)).fetchone() if v["employee_id"] else None
        if emp is None or emp["category"] not in RESIDENT_CATEGORIES or not sites.in_scope(emp["location_id"]):
            errors.append("Pick an In House or Home Detention Resident.")
        if not v["reg_no"]:
            errors.append("Enter the resident's register number.")
        for key, label in (("church", "the name of the church"), ("address", "the church's address"),
                           ("city_state_zip", "the city, state and ZIP"), ("phone", "the church's phone number")):
            if not v[key]:
                errors.append(f"Enter {label}.")
        if v["transport"] not in TRANSPORT_MODES:
            errors.append("Pick the mode of transportation.")
        if not v["with_whom"]:
            errors.append("Enter who the resident is going with, or Alone.")
        try:
            datetime.strptime(v["plan_date"], "%Y-%m-%d")
        except ValueError:
            errors.append("Pick the date of the service.")
        times = {"depart_time": "Depart RRC", "service_start": "Service starts", "return_time": "Return"}
        bad = [label for key, label in times.items() if not _HHMM.match(v[key])]
        for label in bad:
            errors.append(f"{label} time must be 24-hour HH:MM, e.g. 09:30.")
        if not bad and not (v["depart_time"] < v["service_start"] < v["return_time"]):
            errors.append("The times must be in order: depart the RRC, then the service starts, then return.")
        if v["status"] not in STATUSES:
            errors.append("Pick a status.")
        for key, limit in (("reg_no", 20), ("church", 200), ("phone", 40), ("address", 200),
                           ("city_state_zip", 100), ("with_whom", 200), ("notes", 1000)):
            v[key] = v[key][:limit]
        return v, errors

    def plan_values(v):
        note = f"Religious service starts {v['service_start']}. With: {v['with_whom']}."
        return {"employee_id": v["employee_id"], "plan_date": v["plan_date"], "depart_time": v["depart_time"],
                "return_time": v["return_time"], "destination": v["church"],
                "address": ", ".join(x for x in (v["address"], v["city_state_zip"]) if x), "purpose": RELIGIOUS,
                "transport": v["transport"], "contact_phone": v["phone"],
                "notes": note + (" " + v["notes"] if v["notes"] else ""), "status": v["status"]}

    def render_religious(rr=None, v=None):
        return render_template("movement/religious_form.html", rr=rr, v=v or {}, residents=residents(
            include_id=(v or {}).get("employee_id")), statuses=STATUSES, modes=TRANSPORT_MODES,
            mode_help=TRANSPORT_HELP, editable=can_edit() and not (rr and rr["verified_at"]),
            can_verify=bool(rr) and not rr["verified_at"] and rr["status"] == "APPROVED"
            and f"{rr['plan_date']} {rr['depart_time']}" <= now().strftime("%Y-%m-%d %H:%M"),
            today=now().strftime("%Y-%m-%d"))

    @app.get("/movement/religious")
    @staff_required
    def religious_log():
        today = now().strftime("%Y-%m-%d")
        emp_id = request.args.get("employee", type=int)
        start = request.args.get("start", "")
        end = request.args.get("end", "")
        if not any(k in request.args for k in ("employee", "start", "end")):
            start = (now() - timedelta(days=7)).strftime("%Y-%m-%d")
            end = (now() + timedelta(days=14)).strftime("%Y-%m-%d")
        where, args = sites.scope("e.location_id")
        base = """SELECT r.*, m.plan_date, m.depart_time, m.return_time, m.status, e.name, e.category, e.location_id
                  FROM religious_requests r JOIN movement_plans m ON m.id = r.plan_id
                  JOIN employees e ON e.id = r.employee_id WHERE 1=1""" + where
        sql, params = [base], list(args)
        for cond, val in (("r.employee_id = ?", emp_id), ("m.plan_date >= ?", start), ("m.plan_date <= ?", end)):
            if val:
                sql.append("AND " + cond)
                params.append(val)
        sql.append("ORDER BY m.plan_date DESC, m.depart_time DESC LIMIT 2000")
        rows = get_db().execute(" ".join(sql), params).fetchall()
        hm = now().strftime("%Y-%m-%d %H:%M")
        unverified = get_db().execute(
            base + """ AND m.status = 'APPROVED' AND r.verified_at IS NULL
                       AND m.plan_date || ' ' || m.return_time <= ? ORDER BY m.plan_date, m.return_time""",
            [*args, hm]).fetchall()
        return render_template("movement/religious_log.html", rows=rows, unverified=unverified,
                               residents=residents(), statuses=STATUSES, editable=can_edit(), today=today,
                               f={"employee": emp_id, "start": start, "end": end}, ended=ended)

    @app.route("/movement/religious/new", methods=["GET", "POST"])
    @staff_required
    def religious_new():
        if not can_edit():
            abort(403)
        if request.method == "POST":
            v, errors = read_religious()
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_religious(v=v)
            db, at, by = get_db(), fmt(now()), who()
            pv = plan_values(v)
            plan_id = db.execute(
                f"""INSERT INTO movement_plans ({", ".join(FIELDS)}, created_by, created_at)
                    VALUES ({", ".join("?" * len(FIELDS))}, ?, ?)""", (*(pv[k] for k in FIELDS), by, at)).lastrowid
            approved = (by, at) if v["status"] == "APPROVED" else (None, None)
            rid = db.execute(
                f"""INSERT INTO religious_requests (plan_id, employee_id, {", ".join(RR_FIELDS)}, approved_by,
                    approved_at, created_by, created_at) VALUES (?, ?, {", ".join("?" * len(RR_FIELDS))}, ?, ?, ?, ?)""",
                (plan_id, v["employee_id"], *(v[k] for k in RR_FIELDS), *approved, by, at)).lastrowid
            db.commit()
            audit("religious_created", "religious_requests", rid,
                  {k: v[k] for k in v if k != "notes"} | {"plan_id": plan_id},
                  site_id=sites.employee_site(v["employee_id"]))
            flash("Religious service request added. It also shows in Movement Plans and the ETA Log.", "ok")
            return redirect(url_for("religious_view", rid=rid))
        emp_id = request.args.get("resident", type=int)
        v = {"employee_id": emp_id, "plan_date": now().strftime("%Y-%m-%d"), "status": "PENDING"}
        copy_id = request.args.get("copy", type=int)
        if copy_id:                      # same church next week, for example
            src = get_request(copy_id)
            v = {k: src[k] for k in ("employee_id", "depart_time", "return_time", *RR_FIELDS)}
            v.update(plan_date=(datetime.strptime(src["plan_date"], "%Y-%m-%d") + timedelta(days=7)).strftime("%Y-%m-%d"),
                     status="PENDING", resident_signed=0)
        elif emp_id:                     # carry the register number from the resident's last request
            last = get_db().execute("SELECT reg_no FROM religious_requests WHERE employee_id = ? ORDER BY id DESC",
                                    (emp_id,)).fetchone()
            if last:
                v["reg_no"] = last["reg_no"]
        return render_religious(v=v)

    @app.route("/movement/religious/<int:rid>", methods=["GET", "POST"])
    @staff_required
    def religious_view(rid):
        rr = get_request(rid)
        if request.method == "GET":
            return render_religious(rr=rr, v=dict(rr))
        if not can_edit():
            abort(403)
        if rr["verified_at"]:
            flash("This request has been verified and can't be changed.", "error")
            return redirect(url_for("religious_view", rid=rid))
        v, errors = read_religious()
        if errors:
            for e in errors:
                flash(e, "error")
            return render_religious(rr=rr, v=v)
        db, at, by = get_db(), fmt(now()), who()
        pv = plan_values(v)
        db.execute(f"""UPDATE movement_plans SET {", ".join(k + " = ?" for k in FIELDS)}, updated_by = ?,
                       updated_at = ? WHERE id = ?""", (*(pv[k] for k in FIELDS), by, at, rr["plan_id"]))
        if v["status"] == "APPROVED" and rr["status"] != "APPROVED":
            approved = (by, at)
        elif v["status"] == "APPROVED":
            approved = (rr["approved_by"], rr["approved_at"])
        else:
            approved = (None, None)
        db.execute(f"""UPDATE religious_requests SET {", ".join(k + " = ?" for k in RR_FIELDS)}, approved_by = ?,
                       approved_at = ?, updated_by = ?, updated_at = ? WHERE id = ?""",
                   (*(v[k] for k in RR_FIELDS), *approved, by, at, rid))
        db.commit()
        changes = {k: [rr[k], v[k]] for k in ("plan_date", "depart_time", "return_time", "status", *RR_FIELDS)
                   if rr[k] != v[k]}
        if changes:
            audit("religious_updated", "religious_requests", rid, changes, site_id=rr["location_id"])
        flash("Request saved." + (" Approved." if approved[0] == by and rr["status"] != "APPROVED" else ""), "ok")
        return redirect(url_for("religious_view", rid=rid))

    @app.post("/movement/religious/<int:rid>/verify")
    @staff_required
    def religious_verify(rid):
        rr = get_request(rid)
        returned = request.form.get("bulletin_returned", "")
        note = request.form.get("verify_note", "").strip()[:500]
        if rr["verified_at"]:
            flash("Already verified.", "error")
        elif rr["status"] != "APPROVED":
            flash("Only an approved request can be verified.", "error")
        elif f"{rr['plan_date']} {rr['depart_time']}" > now().strftime("%Y-%m-%d %H:%M"):
            flash("The resident hasn't left for this service yet.", "error")
        elif returned not in ("1", "0"):
            flash("Say whether the resident brought back the service bulletin / program.", "error")
        elif returned == "0" and not note:
            flash("No bulletin was brought back: add a note saying what happened.", "error")
        else:
            at, by = fmt(now()), who()
            get_db().execute("""UPDATE religious_requests SET verified_by = ?, verified_at = ?, bulletin_returned = ?,
                                verify_note = ? WHERE id = ?""", (by, at, int(returned), note, rid))
            get_db().commit()
            audit("religious_verified", "religious_requests", rid,
                  {"resident": rr["name"], "bulletin_returned": returned == "1", "note": note},
                  site_id=rr["location_id"])
            flash("Service verified." if returned == "1" else "Recorded: no bulletin brought back.",
                  "ok" if returned == "1" else "error")
        return redirect(url_for("religious_view", rid=rid))

    @app.get("/movement/religious/<int:rid>/print")
    @staff_required
    def religious_print(rid):
        return render_template("movement/religious_print.html", rr=get_request(rid), modes=TRANSPORT_MODES)
