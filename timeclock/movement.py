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

Movement plan requests (itineraries): the paper "Movement Plan - Request and Approval" form.
Leave the facility, a list of stops (arrive, depart, purpose code, name and address, phone,
comments), then arrive back. The resident acknowledges the conditions statement and a Case
Manager / APD / PD approves. Work followed by community time in the same trip needs a program
director exception. Each itinerary creates its own movement plan for the ETA Log. Calls from
the resident while out are logged (append-only).

Home Detention Accountability Movement Plans: the paper form for Home Detention Residents.
Leave home, up to 12 stops (arrive, depart, location and address, phone), back home, with
every mode of transportation that applies. The resident signs and a Case Manager approves,
and it must be approved before the resident leaves. After approval the plan is only changed
when the resident calls the RRC for approval before the location change: any staff member on
duty records the call, the reason and the new plan, and each change is kept (append-only)
with the plan before and after. Stops already made can't be changed.
"""
import json
import re
from datetime import datetime, timedelta

from flask import abort, flash, redirect, render_template, request, session, url_for

from . import sites
from .security import actor_name, audit
from .db import RESIDENT_CATEGORIES, check_reg, fmt, get_db, now

PURPOSES = ["Employment", "Job search", "Medical", "Treatment / counseling", "Court / legal",
            "Probation / parole office", "Education", "Religious services", "Family / personal",
            "Shopping / errands", "Volunteering", "Community time", "Programming", "Other"]
STATUSES = {"PENDING": "Pending", "APPROVED": "Approved", "DENIED": "Denied", "CANCELLED": "Cancelled"}
EDITOR_CATEGORIES = ("case_manager",)
FIELDS = ("employee_id", "plan_date", "depart_time", "return_time", "destination", "address",
          "purpose", "transport", "contact_phone", "notes", "status")
TRANSPORT_MODES = ["POV", "T/P", "Bus", "Walk", "Taxi", "Bike", "Uber/Lyft"]
TRANSPORT_HELP = {"POV": "Privately owned vehicle", "T/P": "Third-party ride"}
RELIGIOUS = "Religious services"
STOP_PURPOSES = {"JS": ("Job Search", "Job search"), "W": ("Work", "Employment"), "S": ("School", "Education"),
                 "V": ("Volunteering", "Volunteering"), "CT": ("Community Time", "Community time"),
                 "M": ("Medical", "Medical"), "P": ("Programming", "Programming")}
MAX_STOPS = 6
STOP_FIELDS = ("arrive", "depart", "purpose", "name", "address", "phone", "comments")
CONDITIONS = [
    "I will not deviate from the itinerary as indicated above.",
    "I will call the facility by telephone and notify staff of all location changes prior to all movement in "
    "the community and prior to returning to the facility.",
    "I will not associate with any other RRC resident, ex-residents, or known convicted felon while in the "
    "community, unless authorized by the Program Director.",
    "I will not possess or consume any product containing alcohol.",
    "I will not possess or use any narcotic, marijuana, illegal or non-prescribed drugs.",
    "I understand that I am subject to other applicable center rules and regulations and Bureau of Prisons "
    "prohibited acts while I am in the community.",
]
RETURN_RULE = ("Residents are required to return to the facility after work, prior to checking out for any "
               "community or social time. The Program Director is the approving authority for any exceptions "
               "allowing residents to not return to the facility prior to any community or social time.")
HD_MAX_STOPS = 12
HD_RULES = ["The resident MUST have an approved itinerary prior to date or movement.",
            "The resident MUST call the RRC for approval of any changes to this approved Accountability "
            "Movement Plan PRIOR to location change."]
HD_CATEGORY = "home_detention_resident"
IT_FIELDS = ("reg_no", "transport", "resident_ack", "pd_exception", "pd_name", "pd_reason")
RR_FIELDS = ("reg_no", "church", "phone", "address", "city_state_zip", "transport", "with_whom", "service_start",
             "resident_signed", "notes")
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def plans_for(emp_id, days_back=14, limit=50):
    """A resident's movement plans from `days_back` days ago onwards, soonest first, for their Edit page.
    `source` says which request a plan belongs to (religious, itinerary, home detention), since those
    plans are changed on the request itself."""
    since = (now() - timedelta(days=days_back)).strftime("%Y-%m-%d")
    return get_db().execute(
        """SELECT m.*,
                  (SELECT id FROM religious_requests WHERE plan_id = m.id) AS religious_id,
                  (SELECT id FROM itineraries WHERE plan_id = m.id) AS itinerary_id,
                  (SELECT id FROM hd_plans WHERE plan_id = m.id) AS hd_id
           FROM movement_plans m WHERE m.employee_id = ? AND m.plan_date >= ?
           ORDER BY m.plan_date, m.depart_time LIMIT ?""", (emp_id, since, limit)).fetchall()


def register(app, staff_required, current_staff):
    """Add the movement plan routes. staff_required/current_staff come from the app factory."""

    def can_edit():
        staff = current_staff()
        return bool(session.get("admin")) or bool(staff and staff["category"] in EDITOR_CATEGORIES)

    who = actor_name

    @app.context_processor
    def _movement_ctx():
        # What movement/_fields.html needs, for the movement plans on a resident's Edit page.
        return {"movement_editor": can_edit(),
                "movement_form": {"purposes": PURPOSES, "statuses": STATUSES}}

    def done(plan_id, v):
        """Where to go after saving: back to the resident's Edit page if the plan was saved there."""
        if request.form.get("back") == "edit":
            return redirect(url_for("edit_employee", emp_id=v["employee_id"]) + "#movement")
        return redirect(url_for("movement_edit", plan_id=plan_id))

    def reg_for(v, errors):
        """Check the form's register number against the resident's record. Blank uses the record's;
        a resident without one gets the number entered here (saved by assign_reg after the save)."""
        emp = get_db().execute("SELECT reg_no FROM employees WHERE id = ?", (v["employee_id"],)).fetchone() \
            if v.get("employee_id") else None
        if emp is None:
            return
        if emp["reg_no"]:
            reg, err = check_reg(v["reg_no"], v["employee_id"]) if v["reg_no"] else (emp["reg_no"], None)
            if not err and reg != emp["reg_no"]:
                err = f"That register number doesn't match the resident's record ({emp['reg_no']})."
            if err:
                errors.append(err)
            v["reg_no"] = emp["reg_no"]
            return
        reg, err = check_reg(v["reg_no"], v["employee_id"])
        if err:
            errors.append(err)
        elif not reg:
            errors.append("Enter the resident's register number. It will be saved to their record.")
        else:
            v["reg_no"] = reg

    def assign_reg(emp_id, reg):
        """Save the register number to a resident who doesn't have one yet."""
        row = get_db().execute("SELECT reg_no, location_id FROM employees WHERE id = ?", (emp_id,)).fetchone()
        if row and not row["reg_no"] and reg:
            get_db().execute("UPDATE employees SET reg_no = ? WHERE id = ?", (reg, emp_id))
            audit("employee_updated", "employees", emp_id, {"reg_no": [None, reg]}, site_id=row["location_id"])

    def resident_reg(emp_id):
        """The register number to pre-fill: the resident's record, else their last request."""
        if not emp_id:
            return ""
        row = get_db().execute("SELECT reg_no FROM employees WHERE id = ?", (emp_id,)).fetchone()
        if row and row["reg_no"]:
            return row["reg_no"]
        last = get_db().execute(
            """SELECT reg_no FROM (SELECT reg_no, created_at FROM itineraries WHERE employee_id = :e
               UNION ALL SELECT reg_no, created_at FROM religious_requests WHERE employee_id = :e)
               ORDER BY created_at DESC LIMIT 1""", {"e": emp_id}).fetchone()
        return last["reg_no"] if last else ""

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
            purposes=PURPOSES, statuses=STATUSES, editable=can_edit(),
            back="edit" if request.form.get("back") == "edit" else "")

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
            return done(cur.lastrowid, v)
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
        linked = get_db().execute("SELECT id FROM itineraries WHERE plan_id = ?", (plan_id,)).fetchone()
        if linked:                       # kept in step with its itinerary
            return redirect(url_for("itinerary_view", iid=linked["id"]))
        linked = get_db().execute("SELECT id FROM hd_plans WHERE plan_id = ?", (plan_id,)).fetchone()
        if linked:                       # kept in step with its home detention plan
            return redirect(url_for("hd_view", hid=linked["id"]))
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
            return done(plan_id, v)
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
        else:
            reg_for(v, errors)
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
            assign_reg(v["employee_id"], v["reg_no"])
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
        elif emp_id:
            v["reg_no"] = resident_reg(emp_id)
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
        assign_reg(v["employee_id"], v["reg_no"])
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

    # ---------------------------------------------------------------- movement plan requests (itineraries)

    def get_itinerary(iid):
        it = get_db().execute(
            """SELECT i.*, m.plan_date, m.depart_time, m.return_time, m.status, e.name, e.category, e.location_id
               FROM itineraries i JOIN movement_plans m ON m.id = i.plan_id
               JOIN employees e ON e.id = i.employee_id WHERE i.id = ?""", (iid,)).fetchone()
        if it is None:
            abort(404)
        sites.require(it["location_id"])
        return it

    def stops_of(iid):
        return [dict(r) for r in get_db().execute(
            "SELECT * FROM itinerary_stops WHERE itinerary_id = ? ORDER BY seq", (iid,))]

    def read_itinerary():
        f = request.form
        v = {k: f.get(k, "").strip() for k in ("employee_id", "plan_date", "depart_time", "return_time", "status",
                                                 "reg_no", "transport", "pd_name", "pd_reason")}
        v["resident_ack"] = 1 if f.get("resident_ack") else 0
        v["pd_exception"] = 1 if f.get("pd_exception") else 0
        errors = []
        try:
            v["employee_id"] = int(v["employee_id"])
        except ValueError:
            v["employee_id"] = None
        emp = get_db().execute("SELECT category, location_id FROM employees WHERE id = ?",
                               (v["employee_id"],)).fetchone() if v["employee_id"] else None
        if emp is None or emp["category"] not in RESIDENT_CATEGORIES or not sites.in_scope(emp["location_id"]):
            errors.append("Pick an In House or Home Detention Resident.")
        else:
            reg_for(v, errors)
        if v["transport"] not in TRANSPORT_MODES:
            errors.append("Pick the mode of transportation.")
        try:
            datetime.strptime(v["plan_date"], "%Y-%m-%d")
        except ValueError:
            errors.append("Pick the date.")
        for key, label in (("depart_time", "Depart the facility"), ("return_time", "Arrive back")):
            if not _HHMM.match(v[key]):
                errors.append(f"{label} time must be 24-hour HH:MM.")
        if v["status"] not in STATUSES:
            errors.append("Pick a status.")
        stops = []
        for i in range(1, MAX_STOPS + 1):
            row = {k: f.get(f"s{i}_{k}", "").strip() for k in STOP_FIELDS}
            if not any(row.values()):
                continue
            n = len(stops) + 1
            for key, limit in (("name", 120), ("address", 200), ("phone", 40), ("comments", 300)):
                row[key] = row[key][:limit]
            if not (_HHMM.match(row["arrive"]) and _HHMM.match(row["depart"])):
                errors.append(f"Stop {n}: arrive and depart must be 24-hour HH:MM.")
            elif row["depart"] < row["arrive"]:
                errors.append(f"Stop {n}: departs before it arrives.")
            if row["purpose"] not in STOP_PURPOSES:
                errors.append(f"Stop {n}: pick a purpose.")
            if not row["name"] or not row["address"]:
                errors.append(f"Stop {n}: enter the name and the address, including city and ZIP.")
            if not row["phone"]:
                errors.append(f"Stop {n}: enter the area code and phone number.")
            stops.append(row)
        if not stops:
            errors.append("Add at least one stop.")
        times_ok = not errors or all(_HHMM.match(x) for x in (v["depart_time"], v["return_time"],
                                                              *[t for st in stops for t in (st["arrive"], st["depart"])]))
        if stops and times_ok:
            seq = [v["depart_time"]] + [t for st in stops for t in (st["arrive"], st["depart"])] + [v["return_time"]]
            if any(b < a for a, b in zip(seq, seq[1:])) or v["return_time"] <= v["depart_time"]:
                errors.append("The times must run in order: depart the facility, each stop in turn, then arrive back.")
        codes = [st["purpose"] for st in stops]
        if "W" in codes and "CT" in codes[codes.index("W") + 1:]:
            if not v["pd_exception"] or not v["pd_name"] or not v["pd_reason"]:
                errors.append("Residents must return to the facility after work before any community time. Remove "
                              "the community time, or record the Program Director's exception with their name and "
                              "the reason.")
        else:
            v.update(pd_exception=0, pd_name="", pd_reason="")
        if v["status"] == "APPROVED" and not v["resident_ack"]:
            errors.append("The resident must acknowledge the conditions statement before it's approved.")
        v["reg_no"] = v["reg_no"][:20]
        v["pd_name"], v["pd_reason"] = v["pd_name"][:120], v["pd_reason"][:500]
        return v, stops, errors

    def itinerary_plan(v, stops):
        first = stops[0]
        more = len(stops) - 1
        lines = [f"{st['arrive']}-{st['depart']} {STOP_PURPOSES[st['purpose']][0]}: {st['name']}, {st['address']}"
                 for st in stops]
        return {"employee_id": v["employee_id"], "plan_date": v["plan_date"], "depart_time": v["depart_time"],
                "return_time": v["return_time"],
                "destination": first["name"] + (f" + {more} more stop{'s' if more > 1 else ''}" if more else ""),
                "address": first["address"], "purpose": STOP_PURPOSES[first["purpose"]][1],
                "transport": v["transport"], "contact_phone": first["phone"],
                "notes": "Itinerary: " + "; ".join(lines), "status": v["status"]}

    def save_stops(iid, stops):
        db = get_db()
        db.execute("DELETE FROM itinerary_stops WHERE itinerary_id = ?", (iid,))
        for n, st in enumerate(stops, 1):
            db.execute(f"""INSERT INTO itinerary_stops (itinerary_id, seq, {", ".join(STOP_FIELDS)})
                           VALUES (?, ?, {", ".join("?" * len(STOP_FIELDS))})""",
                       (iid, n, *(st[k] for k in STOP_FIELDS)))

    def facility_for(emp_id):
        loc = sites.employee_site(emp_id) if emp_id else None
        return sites.get_site(loc) if loc else None

    def it_over(it):
        return f"{it['plan_date']} {it['return_time']}" <= now().strftime("%Y-%m-%d %H:%M")

    def render_itinerary(it=None, v=None, stops=None):
        v = v or {}
        rows = list(stops or []) + [{} for _ in range(MAX_STOPS - len(stops or []))]
        calls = get_db().execute("SELECT * FROM itinerary_calls WHERE itinerary_id = ? ORDER BY called_at DESC",
                                 (it["id"],)).fetchall() if it else []
        return render_template(
            "movement/itinerary_form.html", it=it, v=v, rows=rows, calls=calls,
            residents=residents(include_id=v.get("employee_id")), statuses=STATUSES, modes=TRANSPORT_MODES,
            mode_help=TRANSPORT_HELP, purposes=STOP_PURPOSES, conditions=CONDITIONS, return_rule=RETURN_RULE,
            facility=facility_for(v.get("employee_id") or (it["employee_id"] if it else None)),
            editable=can_edit() and not (it and it_over(it)), over=bool(it) and it_over(it), can_copy=can_edit())

    @app.get("/movement/itineraries")
    @staff_required
    def itinerary_log():
        emp_id = request.args.get("employee", type=int)
        start = request.args.get("start", "")
        end = request.args.get("end", "")
        if not any(k in request.args for k in ("employee", "start", "end")):
            start = (now() - timedelta(days=7)).strftime("%Y-%m-%d")
            end = (now() + timedelta(days=14)).strftime("%Y-%m-%d")
        where, args = sites.scope("e.location_id")
        sql = ["""SELECT i.*, m.plan_date, m.depart_time, m.return_time, m.status, e.name, e.location_id,
                         (SELECT COUNT(*) FROM itinerary_stops s WHERE s.itinerary_id = i.id) AS stops,
                         (SELECT name FROM itinerary_stops s WHERE s.itinerary_id = i.id ORDER BY seq LIMIT 1) AS first_stop,
                         (SELECT group_concat(purpose, ', ') FROM (SELECT purpose FROM itinerary_stops s
                            WHERE s.itinerary_id = i.id ORDER BY seq)) AS codes,
                         (SELECT COUNT(*) FROM itinerary_calls c WHERE c.itinerary_id = i.id) AS calls
                  FROM itineraries i JOIN movement_plans m ON m.id = i.plan_id
                  JOIN employees e ON e.id = i.employee_id WHERE 1=1""" + where]
        params = list(args)
        for cond, val in (("i.employee_id = ?", emp_id), ("m.plan_date >= ?", start), ("m.plan_date <= ?", end)):
            if val:
                sql.append("AND " + cond)
                params.append(val)
        sql.append("ORDER BY m.plan_date DESC, m.depart_time DESC LIMIT 2000")
        rows = get_db().execute(" ".join(sql), params).fetchall()
        return render_template("movement/itinerary_log.html", rows=rows, residents=residents(), statuses=STATUSES,
                               editable=can_edit(), f={"employee": emp_id, "start": start, "end": end})

    @app.route("/movement/itineraries/new", methods=["GET", "POST"])
    @staff_required
    def itinerary_new():
        if not can_edit():
            abort(403)
        if request.method == "POST":
            v, stops, errors = read_itinerary()
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_itinerary(v=v, stops=stops)
            db, at, by = get_db(), fmt(now()), who()
            pv = itinerary_plan(v, stops)
            plan_id = db.execute(
                f"""INSERT INTO movement_plans ({", ".join(FIELDS)}, created_by, created_at)
                    VALUES ({", ".join("?" * len(FIELDS))}, ?, ?)""", (*(pv[k] for k in FIELDS), by, at)).lastrowid
            ack = (by, at) if v["resident_ack"] else (None, None)
            approved = (by, at) if v["status"] == "APPROVED" else (None, None)
            iid = db.execute(
                f"""INSERT INTO itineraries (plan_id, employee_id, {", ".join(IT_FIELDS)}, ack_recorded_by, ack_at,
                    approved_by, approved_at, created_by, created_at)
                    VALUES (?, ?, {", ".join("?" * len(IT_FIELDS))}, ?, ?, ?, ?, ?, ?)""",
                (plan_id, v["employee_id"], *(v[k] for k in IT_FIELDS), *ack, *approved, by, at)).lastrowid
            save_stops(iid, stops)
            assign_reg(v["employee_id"], v["reg_no"])
            db.commit()
            audit("itinerary_created", "itineraries", iid, {**v, "stops": stops, "plan_id": plan_id},
                  site_id=sites.employee_site(v["employee_id"]))
            flash("Movement plan request added. It also shows in Movement Plans and the ETA Log.", "ok")
            return redirect(url_for("itinerary_view", iid=iid))
        emp_id = request.args.get("resident", type=int)
        v = {"employee_id": emp_id, "plan_date": now().strftime("%Y-%m-%d"), "status": "PENDING"}
        stops = []
        copy_id = request.args.get("copy", type=int)
        if copy_id:                      # the same itinerary on another day
            src = get_itinerary(copy_id)
            v = {k: src[k] for k in ("employee_id", "depart_time", "return_time", "reg_no", "transport")}
            v.update(plan_date=(now() + timedelta(days=1)).strftime("%Y-%m-%d"), status="PENDING")
            stops = stops_of(copy_id)
        elif emp_id:
            v["reg_no"] = resident_reg(emp_id)
        return render_itinerary(v=v, stops=stops)

    @app.route("/movement/itineraries/<int:iid>", methods=["GET", "POST"])
    @staff_required
    def itinerary_view(iid):
        it = get_itinerary(iid)
        old_stops = stops_of(iid)
        if request.method == "GET":
            return render_itinerary(it=it, v=dict(it), stops=old_stops)
        if not can_edit():
            abort(403)
        if it_over(it):
            flash("This trip is over, so the request can't be changed.", "error")
            return redirect(url_for("itinerary_view", iid=iid))
        v, stops, errors = read_itinerary()
        if errors:
            for e in errors:
                flash(e, "error")
            return render_itinerary(it=it, v=v, stops=stops)
        keys = ("employee_id", "plan_date", "depart_time", "return_time", "reg_no", "transport", "pd_exception",
                "pd_name", "pd_reason")
        trimmed = [{k: st[k] for k in STOP_FIELDS} for st in old_stops]
        changed_content = trimmed != stops or any(it[k] != v[k] for k in keys)
        if it["status"] == "APPROVED" and changed_content:
            # The resident agreed to, and the case manager approved, the old itinerary.
            v.update(status="PENDING", resident_ack=0)
            flash("The itinerary changed, so it needs the resident's acknowledgement and approval again.", "error")
        db, at, by = get_db(), fmt(now()), who()
        pv = itinerary_plan(v, stops)
        db.execute(f"""UPDATE movement_plans SET {", ".join(k + " = ?" for k in FIELDS)}, updated_by = ?,
                       updated_at = ? WHERE id = ?""", (*(pv[k] for k in FIELDS), by, at, it["plan_id"]))
        ack = ((it["ack_recorded_by"], it["ack_at"]) if it["resident_ack"] else (by, at)) if v["resident_ack"] \
            else (None, None)
        approved = ((it["approved_by"], it["approved_at"]) if it["status"] == "APPROVED" else (by, at)) \
            if v["status"] == "APPROVED" else (None, None)
        db.execute(f"""UPDATE itineraries SET {", ".join(k + " = ?" for k in IT_FIELDS)}, ack_recorded_by = ?,
                       ack_at = ?, approved_by = ?, approved_at = ?, updated_by = ?, updated_at = ? WHERE id = ?""",
                   (*(v[k] for k in IT_FIELDS), *ack, *approved, by, at, iid))
        save_stops(iid, stops)
        assign_reg(v["employee_id"], v["reg_no"])
        db.commit()
        changes = {k: [it[k], v[k]] for k in (*keys, "status", "resident_ack") if it[k] != v[k]}
        if trimmed != stops:
            changes["stops"] = [trimmed, stops]
        if changes:
            audit("itinerary_updated", "itineraries", iid, changes, site_id=it["location_id"])
        flash("Request saved.", "ok")
        return redirect(url_for("itinerary_view", iid=iid))

    @app.post("/movement/itineraries/<int:iid>/call")
    @staff_required
    def itinerary_call(iid):
        it = get_itinerary(iid)
        location = request.form.get("location", "").strip()[:200]
        on_plan = request.form.get("on_plan", "")
        note = request.form.get("note", "").strip()[:500]
        if not location:
            flash("Enter where the resident said they are, or are going.", "error")
        elif on_plan not in ("1", "0"):
            flash("Say whether that's on the approved itinerary.", "error")
        elif on_plan == "0" and not note:
            flash("Not on the itinerary: add a note saying what was done.", "error")
        else:
            at, by = fmt(now()), who()
            cid = get_db().execute("""INSERT INTO itinerary_calls (itinerary_id, called_at, location, on_plan, note,
                                      by_name, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                                   (iid, at, location, int(on_plan), note, by, at)).lastrowid
            get_db().commit()
            audit("itinerary_call", "itinerary_calls", cid, {"resident": it["name"], "location": location,
                                                             "on_plan": on_plan == "1", "note": note},
                  site_id=it["location_id"])
            flash("Call recorded." if on_plan == "1" else "Call recorded as off the itinerary.",
                  "ok" if on_plan == "1" else "error")
        return redirect(url_for("itinerary_view", iid=iid) + "#calls")

    @app.get("/movement/itineraries/<int:iid>/print")
    @staff_required
    def itinerary_print(iid):
        it = get_itinerary(iid)
        stops = stops_of(iid)
        return render_template("movement/itinerary_print.html", it=it, stops=stops,
                               blanks=max(0, MAX_STOPS - len(stops)), modes=TRANSPORT_MODES, purposes=STOP_PURPOSES,
                               conditions=CONDITIONS, return_rule=RETURN_RULE, facility=sites.get_site(it["location_id"]))

    # ---------------------------------------------------------------- home detention movement plans

    def hd_residents(include_id=None):
        where, args = sites.scope("location_id")
        return get_db().execute(
            f"""SELECT id, name, category FROM employees WHERE category = ? AND (active = 1 OR id = ?){where}
                ORDER BY name COLLATE NOCASE""", (HD_CATEGORY, include_id or 0, *args)).fetchall()

    def get_hd(hid):
        hd = get_db().execute(
            """SELECT h.*, m.plan_date, m.depart_time, m.return_time, m.status, e.name, e.category, e.location_id
               FROM hd_plans h JOIN movement_plans m ON m.id = h.plan_id
               JOIN employees e ON e.id = h.employee_id WHERE h.id = ?""", (hid,)).fetchone()
        if hd is None:
            abort(404)
        sites.require(hd["location_id"])
        return hd

    def hd_stops(hid):
        return [{k: r[k] for k in ("arrive", "depart", "location", "address", "phone")} for r in get_db().execute(
            "SELECT * FROM hd_stops WHERE hd_id = ? ORDER BY seq", (hid,))]

    def approved_home(emp_id):
        """The resident's approved residence from Verifications, if there is one."""
        return get_db().execute(
            """SELECT address, phone FROM vf_records WHERE employee_id = ? AND kind = 'home' AND status = 'APPROVED'
               ORDER BY id DESC LIMIT 1""", (emp_id,)).fetchone() if emp_id else None

    def hm_now():
        return now().strftime("%Y-%m-%d %H:%M")

    def hd_started(hd):
        return f"{hd['plan_date']} {hd['depart_time']}" <= hm_now()

    def hd_over(hd):
        return f"{hd['plan_date']} {hd['return_time']}" <= hm_now()

    def read_hd(fixed=None):
        """Validate the form. `fixed` (an approved plan) keeps the resident, date and Reg. # as they are."""
        f = request.form
        v = {k: f.get(k, "").strip() for k in ("employee_id", "plan_date", "depart_time", "return_time", "status",
                                                 "reg_no", "home_address", "home_phone")}
        v["transport"] = ", ".join(m for m in TRANSPORT_MODES if m in f.getlist("transport"))
        v["resident_signed"] = 1 if f.get("resident_signed") else 0
        errors = []
        if fixed:
            v.update({k: fixed[k] for k in ("employee_id", "plan_date", "reg_no", "status", "resident_signed")})
        else:
            try:
                v["employee_id"] = int(v["employee_id"])
            except ValueError:
                v["employee_id"] = None
            emp = get_db().execute("SELECT category, location_id FROM employees WHERE id = ?",
                                   (v["employee_id"],)).fetchone() if v["employee_id"] else None
            if emp is None or emp["category"] != HD_CATEGORY or not sites.in_scope(emp["location_id"]):
                errors.append("Pick a Home Detention Resident.")
            else:
                reg_for(v, errors)
            try:
                datetime.strptime(v["plan_date"], "%Y-%m-%d")
            except ValueError:
                errors.append("Pick the date.")
            if v["status"] not in STATUSES:
                errors.append("Pick a status.")
        if not v["transport"]:
            errors.append("Circle at least one mode of transportation.")
        if not v["home_address"]:
            errors.append("Enter the home address.")
        for key, label in (("depart_time", "Leave home"), ("return_time", "Arrive back home")):
            if not _HHMM.match(v[key]):
                errors.append(f"{label} time must be 24-hour HH:MM.")
        stops = []
        for i in range(1, HD_MAX_STOPS + 1):
            row = {k: f.get(f"s{i}_{k}", "").strip() for k in ("arrive", "depart", "location", "address", "phone")}
            if not any(row.values()):
                continue
            n = len(stops) + 1
            for key, limit in (("location", 120), ("address", 200), ("phone", 40)):
                row[key] = row[key][:limit]
            if not (_HHMM.match(row["arrive"]) and _HHMM.match(row["depart"])):
                errors.append(f"Stop {n}: arrival and departure must be 24-hour HH:MM.")
            if not row["location"] or not row["address"]:
                errors.append(f"Stop {n}: enter the location and its address.")
            if not row["phone"]:
                errors.append(f"Stop {n}: enter the telephone number.")
            stops.append(row)
        if not stops:
            errors.append("Add at least one stop.")
        times = [v["depart_time"]] + [t for st in stops for t in (st["arrive"], st["depart"])] + [v["return_time"]]
        if stops and all(_HHMM.match(t) for t in times) and (
                any(b < a for a, b in zip(times, times[1:])) or v["return_time"] <= v["depart_time"]):
            errors.append("The times must run in order: leave home, each stop in turn, then back home.")
        for key, limit in (("home_address", 200), ("home_phone", 40)):
            v[key] = v[key][:limit]
        return v, stops, errors

    def hd_plan_values(v, stops):
        first, more = stops[0], len(stops) - 1
        return {"employee_id": v["employee_id"], "plan_date": v["plan_date"], "depart_time": v["depart_time"],
                "return_time": v["return_time"],
                "destination": first["location"] + (f" + {more} more stop{'s' if more > 1 else ''}" if more else ""),
                "address": first["address"], "purpose": "Other", "transport": v["transport"][:100],
                "contact_phone": first["phone"],
                "notes": "Home detention plan: " + "; ".join(
                    f"{st['arrive']}-{st['depart']} {st['location']}, {st['address']}" for st in stops),
                "status": v["status"]}

    def save_hd(hid, plan_id, v, stops, by, at):
        db = get_db()
        pv = hd_plan_values(v, stops)
        db.execute(f"""UPDATE movement_plans SET {", ".join(k + " = ?" for k in FIELDS)}, updated_by = ?,
                       updated_at = ? WHERE id = ?""", (*(pv[k] for k in FIELDS), by, at, plan_id))
        db.execute("DELETE FROM hd_stops WHERE hd_id = ?", (hid,))
        for n, st in enumerate(stops, 1):
            db.execute("""INSERT INTO hd_stops (hd_id, seq, arrive, depart, location, address, phone)
                          VALUES (?, ?, ?, ?, ?, ?, ?)""", (hid, n, st["arrive"], st["depart"], st["location"],
                                                            st["address"], st["phone"]))

    def approval_check(v, errors, was_approved=False):
        """Approval needs the resident's signature and must come before the resident leaves."""
        if v["status"] == "APPROVED" and not was_approved:
            if not v["resident_signed"]:
                errors.append("The resident must sign the plan before it's approved.")
            if f"{v['plan_date']} {v['depart_time']}" <= hm_now():
                errors.append("A plan must be approved before the resident leaves. This one's leave time has "
                              "passed, so it can't be approved now.")

    def render_hd(hd=None, v=None, stops=None, **kw):
        v = v or {}
        rows = list(stops or []) + [{} for _ in range(HD_MAX_STOPS - len(stops or []))]
        changes = [(c, json.loads(c["before"]), json.loads(c["after"])) for c in get_db().execute(
            "SELECT * FROM hd_changes WHERE hd_id = ? ORDER BY called_at DESC, id DESC", (hd["id"],))] if hd else []
        approved = bool(hd) and hd["status"] == "APPROVED"
        over = bool(hd) and hd_over(hd)
        return render_template(
            "movement/hd_form.html", hd=hd, v=v, rows=rows, changes=changes, residents=hd_residents(
                v.get("employee_id")), statuses=STATUSES, modes=TRANSPORT_MODES, mode_help=TRANSPORT_HELP,
            rules=HD_RULES, over=over, approved=approved, editor=can_edit(),
            # Before approval only Case Managers edit; once approved, any staff member can record a
            # change the resident called in for, until the plan is over.
            editable=not over and (approved or can_edit()) and (not hd or hd["status"] != "CANCELLED"),
            home=approved_home(v.get("employee_id")), now_hm=now().strftime("%H:%M"),
            today=now().strftime("%Y-%m-%d"), **kw)

    @app.get("/movement/home-detention")
    @staff_required
    def hd_log():
        emp_id = request.args.get("employee", type=int)
        start = request.args.get("start", "")
        end = request.args.get("end", "")
        if not any(k in request.args for k in ("employee", "start", "end")):
            start = (now() - timedelta(days=7)).strftime("%Y-%m-%d")
            end = (now() + timedelta(days=14)).strftime("%Y-%m-%d")
        where, args = sites.scope("e.location_id")
        sql = ["""SELECT h.*, m.plan_date, m.depart_time, m.return_time, m.status, e.name, e.location_id,
                         (SELECT COUNT(*) FROM hd_stops s WHERE s.hd_id = h.id) AS stops,
                         (SELECT location FROM hd_stops s WHERE s.hd_id = h.id ORDER BY seq LIMIT 1) AS first_stop,
                         (SELECT COUNT(*) FROM hd_changes c WHERE c.hd_id = h.id) AS changes
                  FROM hd_plans h JOIN movement_plans m ON m.id = h.plan_id
                  JOIN employees e ON e.id = h.employee_id WHERE 1=1""" + where]
        params = list(args)
        for cond, val in (("h.employee_id = ?", emp_id), ("m.plan_date >= ?", start), ("m.plan_date <= ?", end)):
            if val:
                sql.append("AND " + cond)
                params.append(val)
        sql.append("ORDER BY m.plan_date DESC, m.depart_time DESC LIMIT 2000")
        rows = get_db().execute(" ".join(sql), params).fetchall()
        # Home detention residents going out today without an approved plan.
        today = now().strftime("%Y-%m-%d")
        swhere, sargs = sites.scope("location_id")
        unapproved = get_db().execute(
            f"""SELECT e.id, e.name, m.depart_time, h.id AS hid, m.status FROM hd_plans h
                JOIN movement_plans m ON m.id = h.plan_id JOIN employees e ON e.id = h.employee_id
                WHERE m.plan_date = ? AND m.status = 'PENDING'{where} ORDER BY m.depart_time""",
            [today, *args]).fetchall()
        return render_template("movement/hd_log.html", rows=rows, unapproved=unapproved,
                               residents=hd_residents(), statuses=STATUSES, editable=can_edit(),
                               f={"employee": emp_id, "start": start, "end": end})

    @app.route("/movement/home-detention/new", methods=["GET", "POST"])
    @staff_required
    def hd_new():
        if not can_edit():
            abort(403)
        if request.method == "POST":
            v, stops, errors = read_hd()
            approval_check(v, errors)
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_hd(v=v, stops=stops)
            db, at, by = get_db(), fmt(now()), who()
            pv = hd_plan_values(v, stops)
            plan_id = db.execute(
                f"""INSERT INTO movement_plans ({", ".join(FIELDS)}, created_by, created_at)
                    VALUES ({", ".join("?" * len(FIELDS))}, ?, ?)""", (*(pv[k] for k in FIELDS), by, at)).lastrowid
            signed = (by, at) if v["resident_signed"] else (None, None)
            approved = (by, at) if v["status"] == "APPROVED" else (None, None)
            hid = db.execute(
                """INSERT INTO hd_plans (plan_id, employee_id, reg_no, transport, home_address, home_phone,
                   resident_signed, signed_recorded_by, signed_at, approved_by, approved_at, created_by, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (plan_id, v["employee_id"], v["reg_no"], v["transport"], v["home_address"], v["home_phone"],
                 v["resident_signed"], *signed, *approved, by, at)).lastrowid
            save_hd(hid, plan_id, v, stops, by, at)
            assign_reg(v["employee_id"], v["reg_no"])
            db.commit()
            audit("hd_created", "hd_plans", hid, {**v, "stops": stops, "plan_id": plan_id},
                  site_id=sites.employee_site(v["employee_id"]))
            flash("Home detention plan added. It also shows in Movement Plans.", "ok")
            return redirect(url_for("hd_view", hid=hid))
        emp_id = request.args.get("resident", type=int)
        v = {"employee_id": emp_id, "plan_date": (now() + timedelta(days=1)).strftime("%Y-%m-%d"),
             "status": "PENDING"}
        stops = []
        copy_id = request.args.get("copy", type=int)
        if copy_id:
            src = get_hd(copy_id)
            v.update({k: src[k] for k in ("employee_id", "depart_time", "return_time", "reg_no", "transport",
                                          "home_address", "home_phone")})
            stops = hd_stops(copy_id)
        elif emp_id:
            v["reg_no"] = resident_reg(emp_id)
        home = approved_home(v.get("employee_id"))
        if home and not v.get("home_address"):
            v.update(home_address=home["address"], home_phone=home["phone"])
        return render_hd(v=v, stops=stops)

    @app.route("/movement/home-detention/<int:hid>", methods=["GET", "POST"])
    @staff_required
    def hd_view(hid):
        hd = get_hd(hid)
        old_stops = hd_stops(hid)
        if request.method == "GET":
            return render_hd(hd=hd, v=dict(hd), stops=old_stops)
        if hd_over(hd):
            flash("This plan is over, so it can't be changed.", "error")
            return redirect(url_for("hd_view", hid=hid))
        db, at, by = get_db(), fmt(now()), who()
        if hd["status"] == "APPROVED":
            return hd_change(hd, old_stops, at, by)
        if not can_edit():
            abort(403)
        v, stops, errors = read_hd()
        approval_check(v, errors)
        if errors:
            for e in errors:
                flash(e, "error")
            return render_hd(hd=hd, v=v, stops=stops)
        signed = ((hd["signed_recorded_by"], hd["signed_at"]) if hd["resident_signed"] else (by, at)) \
            if v["resident_signed"] else (None, None)
        approved = (by, at) if v["status"] == "APPROVED" else (None, None)
        db.execute("""UPDATE hd_plans SET employee_id = ?, reg_no = ?, transport = ?, home_address = ?, home_phone = ?,
                      resident_signed = ?, signed_recorded_by = ?, signed_at = ?, approved_by = ?, approved_at = ?,
                      updated_by = ?, updated_at = ? WHERE id = ?""",
                   (v["employee_id"], v["reg_no"], v["transport"], v["home_address"], v["home_phone"],
                    v["resident_signed"], *signed, *approved, by, at, hid))
        save_hd(hid, hd["plan_id"], v, stops, by, at)
        assign_reg(v["employee_id"], v["reg_no"])
        db.commit()
        changes = {k: [hd[k], v[k]] for k in ("employee_id", "plan_date", "depart_time", "return_time", "status",
                                               "reg_no", "transport", "home_address", "home_phone",
                                               "resident_signed") if hd[k] != v[k]}
        if old_stops != stops:
            changes["stops"] = [old_stops, stops]
        if changes:
            audit("hd_updated", "hd_plans", hid, changes, site_id=hd["location_id"])
        flash("Plan approved." if v["status"] == "APPROVED" else "Plan saved.", "ok")
        return redirect(url_for("hd_view", hid=hid))

    def hd_change(hd, old_stops, at, by):
        """A change to an approved plan, called in by the resident before the location change."""
        hid = hd["id"]
        f = request.form
        if f.get("action") == "cancel":                       # Case Managers can still cancel it
            if not can_edit():
                abort(403)
            reason = f.get("change_reason", "").strip()[:300]
            if not reason:
                flash("Give the reason for cancelling.", "error")
                return redirect(url_for("hd_view", hid=hid))
            get_db().execute("UPDATE movement_plans SET status = 'CANCELLED', updated_by = ?, updated_at = ? "
                             "WHERE id = ?", (by, at, hd["plan_id"]))
            get_db().execute("UPDATE hd_plans SET updated_by = ?, updated_at = ? WHERE id = ?", (by, at, hid))
            get_db().commit()
            audit("hd_updated", "hd_plans", hid, {"status": ["APPROVED", "CANCELLED"], "reason": reason},
                  site_id=hd["location_id"])
            flash("Plan cancelled.", "ok")
            return redirect(url_for("hd_view", hid=hid))
        v, stops, errors = read_hd(fixed=hd)
        reason = f.get("change_reason", "").strip()[:300]
        call = f.get("called_at", "").strip()
        if not reason:
            errors.append("Say what the resident asked to change and why.")
        if not _HHMM.match(call):
            errors.append("Enter the time the resident called, 24-hour HH:MM.")
        else:
            called_at = f"{hd['plan_date'] if hd['plan_date'] <= now().strftime('%Y-%m-%d') else now().strftime('%Y-%m-%d')} {call}"
            if called_at > hm_now():
                errors.append("The call time can't be in the future.")
        # Movements already made stay as they were: the call must come before the location change.
        current = hm_now()
        if hd_started(hd) and v["depart_time"] != hd["depart_time"]:
            errors.append("The resident has already left home, so the leave time can't change.")
        for i, st in enumerate(old_stops):
            if f"{hd['plan_date']} {st['arrive']}" <= current and (i >= len(stops) or stops[i] != st):
                errors.append(f"Stop {i + 1} ({st['location']}) has already started, so it can't be changed. "
                              "Changes must be called in before the location change.")
        for i, st in enumerate(stops):
            if (i >= len(old_stops) or old_stops[i] != st) and f"{hd['plan_date']} {st['arrive']}" <= current:
                errors.append(f"Stop {i + 1} ({st['location']}): a new or changed stop must start later than now.")
        before = {"depart_time": hd["depart_time"], "return_time": hd["return_time"], "transport": hd["transport"],
                  "home_address": hd["home_address"], "home_phone": hd["home_phone"], "stops": old_stops}
        after = {k: v[k] for k in ("depart_time", "return_time", "transport", "home_address", "home_phone")}
        after["stops"] = stops
        if not errors and before == after:
            errors.append("Nothing changed.")
        if errors:
            for e in errors:
                flash(e, "error")
            return render_hd(hd=hd, v={**dict(hd), **v}, stops=stops, change_reason=reason, called=call)
        db = get_db()
        db.execute("""UPDATE hd_plans SET transport = ?, home_address = ?, home_phone = ?, updated_by = ?,
                      updated_at = ? WHERE id = ?""", (v["transport"], v["home_address"], v["home_phone"], by, at, hid))
        save_hd(hid, hd["plan_id"], v, stops, by, at)
        cid = db.execute("""INSERT INTO hd_changes (hd_id, called_at, reason, before, after, approved_by, recorded_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?)""",
                         (hid, called_at.replace(" ", "T") + ":00", reason, json.dumps(before), json.dumps(after),
                          by, at)).lastrowid
        db.commit()
        audit("hd_change_approved", "hd_changes", cid, {"plan": hid, "called_at": called_at, "reason": reason,
                                                       "before": before, "after": after}, site_id=hd["location_id"])
        flash("Change approved and recorded. The plan stays approved.", "ok")
        return redirect(url_for("hd_view", hid=hid))

    @app.get("/movement/home-detention/<int:hid>/print")
    @staff_required
    def hd_print(hid):
        hd = get_hd(hid)
        stops = hd_stops(hid)
        return render_template("movement/hd_print.html", hd=hd, stops=stops, blanks=max(0, HD_MAX_STOPS - len(stops)),
                               modes=TRANSPORT_MODES, chosen=hd["transport"].split(", "), rules=HD_RULES)

    # ---------------------------------------------------------------- resident daily travel log

    def travel_day(day_text):
        try:
            return datetime.strptime(day_text or "", "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError:
            return now().strftime("%Y-%m-%d")

    def travel_resident(emp_id):
        emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone() if emp_id else None
        if emp is None or emp["category"] not in RESIDENT_CATEGORIES:
            return None
        sites.require(emp["location_id"])
        return emp

    def approved_windows(emp_id, day):
        """[(depart, return, destination)] of the resident's approved movement plans on a day."""
        return [(r["depart_time"], r["return_time"], r["destination"]) for r in get_db().execute(
            """SELECT depart_time, return_time, destination FROM movement_plans WHERE employee_id = ?
               AND plan_date = ? AND status = 'APPROVED' ORDER BY depart_time""", (emp_id, day))]

    def on_plan(entry, windows_by_day):
        """True when the entry's time falls inside one of that day's approved plans."""
        day, hm = entry["entry_at"][:10], entry["entry_at"][11:16]
        return any(d <= hm <= r for d, r, _ in windows_by_day.get(day, []))

    def travel_sheet(emp, day, **kw):
        db = get_db()
        entries = db.execute("SELECT * FROM travel_log WHERE employee_id = ? AND log_date = ? ORDER BY entry_at, id",
                             (emp["id"], day)).fetchall()
        next_day = (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
        windows = {day: approved_windows(emp["id"], day), next_day: approved_windows(emp["id"], next_day)}
        rows = [(e, on_plan(e, windows)) for e in entries]
        return dict(emp=emp, rows=rows, windows=windows[day], **kw)

    @app.get("/movement/travel")
    @staff_required
    def travel_log():
        day = travel_day(request.args.get("date"))
        emp = travel_resident(request.args.get("employee", type=int))
        # Every resident with entries that day, with a count of entries outside an approved plan.
        where, args = sites.scope("e.location_id")
        summary = []
        for r in get_db().execute(
                f"""SELECT e.id, e.name, e.category, e.reg_no, COUNT(t.id) AS entries,
                           MIN(t.entry_at) AS first_at, MAX(t.entry_at) AS last_at
                    FROM travel_log t JOIN employees e ON e.id = t.employee_id
                    WHERE t.log_date = ? AND t.voided_at IS NULL{where}
                    GROUP BY e.id ORDER BY e.name COLLATE NOCASE""", (day, *args)):
            sheet = travel_sheet(r, day)
            off = sum(1 for e, ok in sheet["rows"] if not ok and not e["voided_at"])
            summary.append({"r": r, "off": off})
        ctx = travel_sheet(emp, day) if emp else {"emp": None}
        current = now()
        return render_template("movement/travel.html", day=day, summary=summary, residents=residents(
            include_id=emp["id"] if emp else None), today=current.strftime("%Y-%m-%d"),
            e={"date": day, "time": current.strftime("%H:%M") if day == current.strftime("%Y-%m-%d") else ""},
            **ctx)

    @app.post("/movement/travel")
    @staff_required
    def travel_add():
        f = request.form
        day = travel_day(f.get("log_date"))
        emp = travel_resident(f.get("employee_id", type=int))
        if emp is None:
            abort(404)
        e = {k: f.get(k, "").strip() for k in ("date", "time", "place", "address", "phone", "note")}
        errors = []
        try:
            entry_at = datetime.strptime(f"{e['date']} {e['time']}", "%Y-%m-%d %H:%M")
            if not (day <= e["date"] <= (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")):
                errors.append("The entry's date must be the log's date or the day after (for trips past midnight).")
            if entry_at > now() + timedelta(minutes=5):
                errors.append("The time can't be in the future.")
        except ValueError:
            errors.append("Enter the date and a 24-hour time, e.g. 14:30.")
        if not e["place"] or not e["address"]:
            errors.append("Enter the location and its address.")
        if not e["phone"]:
            errors.append("Enter the telephone number.")
        if errors:
            for msg in errors:
                flash(msg, "error")
            current = now()
            return render_template("movement/travel.html", day=day, summary=[], residents=residents(emp["id"]),
                                   today=current.strftime("%Y-%m-%d"), e=e, **travel_sheet(emp, day))
        db, at, by = get_db(), fmt(now()), who()
        tid = db.execute(
            """INSERT INTO travel_log (employee_id, location_id, log_date, entry_at, place, address, phone, note, by_name,
               recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (emp["id"], emp["location_id"], day, fmt(entry_at), e["place"][:120], e["address"][:200], e["phone"][:40],
             e["note"][:500], by, at)).lastrowid
        db.commit()
        windows = {e["date"]: approved_windows(emp["id"], e["date"])}
        ok = on_plan({"entry_at": fmt(entry_at)}, windows)
        audit("travel_logged", "travel_log", tid, {"resident": emp["name"], "at": fmt(entry_at), "place": e["place"],
                                                   "address": e["address"], "on_plan": ok}, site_id=emp["location_id"])
        flash("Entry added." if ok else "Entry added. It's outside the resident's approved movement plans for that "
              "time; follow up if needed.", "ok" if ok else "error")
        return redirect(url_for("travel_log", employee=emp["id"], date=day) + "#add")

    @app.post("/movement/travel/<int:tid>/void")
    @staff_required
    def travel_void(tid):
        row = get_db().execute("SELECT * FROM travel_log WHERE id = ?", (tid,)).fetchone()
        if row is None:
            abort(404)
        sites.require(row["location_id"])
        reason = request.form.get("reason", "").strip()[:300]
        if row["voided_at"]:
            flash("Already voided.", "error")
        elif not reason:
            flash("Give the reason for voiding the entry.", "error")
        else:
            get_db().execute("UPDATE travel_log SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
                             (fmt(now()), who(), reason, tid))
            get_db().commit()
            audit("travel_voided", "travel_log", tid, {"reason": reason, "place": row["place"]},
                  site_id=row["location_id"])
            flash("Entry voided. It stays on the log, struck through.", "ok")
        return redirect(url_for("travel_log", employee=row["employee_id"], date=row["log_date"]))

    @app.get("/movement/travel/print")
    @staff_required
    def travel_print():
        day = travel_day(request.args.get("date"))
        emp = travel_resident(request.args.get("employee", type=int))
        if emp is None:
            abort(404)
        ctx = travel_sheet(emp, day)
        live = [e for e, _ in ctx["rows"] if not e["voided_at"]]
        return render_template("movement/travel_print.html", emp=emp, day=day, entries=live,
                               blanks=max(0, 16 - len(live)))
