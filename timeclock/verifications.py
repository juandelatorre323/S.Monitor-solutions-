"""Home inspections and employment verifications, with the notices that go with them.

Each resident can have residences (home inspections) and employers (employment verifications)
on file. For each one the module keeps:
- The details: address, phone, the sponsor / householder or supervisor, and for a job the
  position, schedule, pay and start date. Changes need a reason and are written to the audit
  log with before and after values.
- Notices: the sponsor told that the home may be inspected at any time, or the employer told
  that the resident is in federal custody at the facility and that employment will be
  verified. Who was told, when, how, and whether they acknowledged it. Append-only.
- Verifications: every inspection visit or verification contact, with the method, who was
  spoken to, the result and, for a home, a checklist. Never edited or deleted; a wrong entry is
  voided with a reason and stays on file, struck through.
- A status (pending, approved / verified, denied / not verified, ended) set by an editor with
  a reason.

Approved residences and verified jobs fall due again after HOME_INSPECT_DAYS and
EMPLOYMENT_VERIFY_DAYS. Pending ones are always due.

Who can do what: all staff and the admin can view and record verifications and notices. Only
the admin, Administrative staff and Case Managers can add or change residences and employers,
or set their status.
"""
import io
import json
from datetime import datetime, timedelta

from flask import Response, abort, current_app, flash, redirect, render_template, request, session, url_for

from . import sites
from .db import ReadableCSV, CATEGORY_LABELS, RESIDENT_CATEGORIES, fmt, get_db, now, parse
from .security import actor_name, audit, safe_back

EDITOR_CATEGORIES = ("administrative", "case_manager")
KINDS = {"home": "Home inspection", "employment": "Employment verification"}
KIND_NOUNS = {"home": "residence", "employment": "employer"}

# Fields on the form for each kind, in order, with the label people see.
FIELDS = {
    "home": [("name", "Label"), ("address", "Address"), ("phone", "Home phone"),
             ("contact", "Sponsor / householder"), ("contact_role", "Relationship to resident"),
             ("occupants", "Other people living there"), ("purpose", "Purpose")],
    "employment": [("name", "Employer"), ("address", "Work address"), ("phone", "Employer phone"),
                   ("contact", "Supervisor"), ("contact_role", "Supervisor's title"), ("position", "Position"),
                   ("schedule", "Work schedule"), ("pay", "Pay rate"), ("start_date", "Start date")],
}
REQUIRED = {"home": ("address", "contact"), "employment": ("name", "address", "phone", "contact")}
ALL_FIELDS = ["name", "address", "phone", "contact", "contact_role", "occupants", "purpose", "position",
              "schedule", "pay", "start_date"]
LIMITS = {"occupants": 500, "address": 200, "purpose": 200}
PURPOSES = ["Home confinement", "Release residence", "Home pass / furlough", "Other"]

STATUSES = {
    "home": {"PENDING": "Pending inspection", "APPROVED": "Approved", "DENIED": "Denied", "ENDED": "No longer used"},
    "employment": {"PENDING": "Pending verification", "VERIFIED": "Verified", "NOT_VERIFIED": "Not verified",
                   "ENDED": "Job ended"},
}
GOOD = ("APPROVED", "VERIFIED")
CLOSED = ("DENIED", "NOT_VERIFIED", "ENDED")

METHODS = {
    "home": ["Home visit", "Unannounced home visit", "Phone call to the home", "Other"],
    "employment": ["Site visit", "Phone call to employer", "Pay stub reviewed", "Written verification from employer",
                   "Email / fax from employer", "Other"],
}
RESULTS = {"VERIFIED": "Verified", "DISCREPANCY": "Discrepancy found", "UNABLE": "Unable to verify"}
ANSWERS = {"YES": "Yes", "NO": "No", "NA": "N/A"}
CHECKLISTS = {
    "home": [
        ("address", "Address matches the release plan"),
        ("sponsor", "Sponsor / householder present and agrees to the resident living there"),
        ("weapons", "No firearms, ammunition or other weapons in the home"),
        ("substances", "No alcohol or illegal drugs in the home"),
        ("occupants", "Other occupants identified, none in conflict with supervision"),
        ("phone", "Working phone at the home for location monitoring"),
        ("space", "Suitable living space for the resident"),
    ],
    "employment": [
        ("present", "Resident at work / employment confirmed by employer"),
        ("hours", "Hours match the approved schedule"),
        ("position", "Position and pay match what's on file"),
        ("aware", "Employer aware of the resident's status"),
    ],
}
NOTICE_METHODS = ["In person", "Phone", "Letter", "Email", "Fax"]
NOTICE_TEXT = {
    "home": "The sponsor / householder was told that staff may inspect the home at any time, announced or "
            "unannounced, while the resident lives there or is approved to.",
    "employment": "The employer was told that the resident is in federal custody at a Residential Reentry "
                  "Center, and that staff will verify employment by phone and by visits to the work site.",
}


def _shown(value):
    return value if value not in (None, "") else "—"


def due_days(kind):
    return current_app.config["HOME_INSPECT_DAYS" if kind == "home" else "EMPLOYMENT_VERIFY_DAYS"]


def due_info(rec, last_verified):
    """(is_due, due_date or None) for one record, from its last good verification."""
    if rec["status"] in CLOSED:
        return False, None
    if rec["status"] == "PENDING" or not last_verified:
        return True, None
    due = parse(last_verified) + timedelta(days=due_days(rec["kind"]))
    return due <= now(), due


def _record_rows(where="", args=()):
    """Records with resident, last good verification and last notice."""
    return get_db().execute(
        f"""SELECT r.*, e.name AS resident, e.category, e.active AS resident_active,
                   (SELECT MAX(checked_at) FROM vf_checks c WHERE c.record_id = r.id AND c.voided_at IS NULL
                      AND c.result = 'VERIFIED') AS last_verified,
                   (SELECT MAX(checked_at) FROM vf_checks c WHERE c.record_id = r.id AND c.voided_at IS NULL)
                      AS last_check,
                   (SELECT COUNT(*) FROM vf_notices n WHERE n.record_id = r.id) AS notices
            FROM vf_records r JOIN employees e ON e.id = r.employee_id
            WHERE 1=1{where} ORDER BY e.name COLLATE NOCASE, r.kind, r.id""", list(args)).fetchall()


def register(app, staff_required, current_staff):

    def can_edit():
        staff = current_staff()
        return bool(session.get("admin")) or bool(staff and staff["category"] in EDITOR_CATEGORIES)

    @app.template_filter("vf_status")
    def _vf_status(rec):
        return STATUSES[rec["kind"]].get(rec["status"], rec["status"])

    def get_resident(emp_id):
        emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone()
        if emp is None or emp["category"] not in RESIDENT_CATEGORIES:
            abort(404)
        sites.require(emp["location_id"])
        return emp

    def get_record(rec_id):
        rec = get_db().execute("SELECT * FROM vf_records WHERE id = ?", (rec_id,)).fetchone()
        if rec is None:
            abort(404)
        sites.require(rec["location_id"])
        return rec

    def read_form(kind):
        f = request.form
        v = {k: f.get(k, "").strip()[:LIMITS.get(k, 120)] for k in ALL_FIELDS}
        used = {k for k, _ in FIELDS[kind]}
        v = {k: (v[k] if k in used else "") for k in ALL_FIELDS}
        if kind == "home" and not v["name"]:
            v["name"] = "Residence"
        labels = dict(FIELDS[kind])
        errors = [f"Enter the {labels[k].lower()}." for k in REQUIRED[kind] if not v[k]]
        if v["start_date"]:
            try:
                datetime.strptime(v["start_date"], "%Y-%m-%d")
            except ValueError:
                errors.append("The start date isn't a valid date.")
        return v, errors

    def ctx(**kw):
        return dict(kinds=KINDS, fields=FIELDS, statuses=STATUSES, methods=METHODS, results=RESULTS,
                    answers=ANSWERS, checklists=CHECKLISTS, notice_methods=NOTICE_METHODS, notice_text=NOTICE_TEXT,
                    purposes=PURPOSES, editable=can_edit(), nouns=KIND_NOUNS, shown=_shown, closed_statuses=CLOSED, **kw)

    # ---------------------------------------------------------------- overview

    @app.get("/verifications")
    @staff_required
    def verifications():
        kind = request.args.get("kind", "")
        q = request.args.get("q", "").strip()
        where, args = sites.scope("r.location_id")
        if kind in KINDS:
            where += " AND r.kind = ?"
            args.append(kind)
        if q:
            where += " AND (e.name LIKE ? OR r.name LIKE ? OR r.address LIKE ? OR r.contact LIKE ?)"
            args += [f"%{q}%"] * 4
        rows = []
        for r in _record_rows(where, args):
            is_due, due = due_info(r, r["last_verified"])
            rows.append({"r": r, "due": is_due and bool(r["resident_active"]), "due_date": due})
        open_rows = [x for x in rows if x["r"]["status"] not in CLOSED]
        closed_rows = [x for x in rows if x["r"]["status"] in CLOSED]
        marks = ",".join("?" * len(RESIDENT_CATEGORIES))
        rwhere, rargs = sites.scope("location_id")
        residents = get_db().execute(
            f"""SELECT id, name, category FROM employees WHERE active = 1 AND category IN ({marks}){rwhere}
                ORDER BY name COLLATE NOCASE""", [*RESIDENT_CATEGORIES, *rargs]).fetchall()
        return render_template("verifications/index.html", **ctx(
            due=[x for x in open_rows if x["due"]], open_rows=open_rows, closed_rows=closed_rows, kind=kind, q=q,
            residents=residents, home_days=due_days("home"), job_days=due_days("employment")))

    @app.get("/verifications.csv")
    @staff_required
    def verifications_csv():
        if not can_edit():
            abort(403)
        where, args = sites.scope("r.location_id")
        rows = _record_rows(where, args)
        names = sites.names()
        buf = io.StringIO()
        w = ReadableCSV(buf)
        w.writerow(["Resident", "Category", "Site", "Type", "Status", "Name / Employer", "Address", "Phone",
                    "Contact", "Relationship / Title", "Other Occupants", "Purpose", "Position", "Schedule", "Pay",
                    "Start Date", "Last Verified", "Last Check", "Notices", "Status Reason", "Status Set By",
                    "Status Set"])
        for r in rows:
            w.writerow([r["resident"], CATEGORY_LABELS.get(r["category"], ""), names.get(r["location_id"], ""),
                        KINDS[r["kind"]], STATUSES[r["kind"]].get(r["status"], r["status"]),
                        *[r[k] for k in ALL_FIELDS], r["last_verified"] or "", r["last_check"] or "", r["notices"],
                        r["status_reason"], r["status_by"] or "", r["status_at"] or ""])
        name = f"verifications-{now():%Y-%m-%d}.csv"
        audit("export", "vf_records", "", {"file": name, "rows": len(rows)})
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={name}"})

    # ---------------------------------------------------------------- one resident

    def resident_page(emp, **kw):
        recs = []
        for r in _record_rows(" AND r.employee_id = ?", [emp["id"]]):
            is_due, due = due_info(r, r["last_verified"])
            recs.append({"r": r, "due": is_due, "due_date": due})
        return render_template("verifications/resident.html", **ctx(emp=emp, recs=recs, **kw))

    @app.get("/verifications/resident/<int:emp_id>")
    @staff_required
    def vf_resident(emp_id):
        emp = get_resident(emp_id)
        return resident_page(emp, v={}, open_kind=request.args.get("add", ""))

    @app.post("/verifications/resident/<int:emp_id>")
    @staff_required
    def vf_add(emp_id):
        if not can_edit():
            abort(403)
        emp = get_resident(emp_id)
        kind = request.form.get("kind", "")
        if kind not in KINDS:
            abort(400)
        v, errors = read_form(kind)
        if errors:
            for e in errors:
                flash(e, "error")
            return resident_page(emp, v=v, open_kind=kind)
        by, at = actor_name(), fmt(now())
        db = get_db()
        rec_id = db.execute(
            f"""INSERT INTO vf_records (employee_id, location_id, kind, {", ".join(ALL_FIELDS)}, created_by, created_at)
                VALUES (?, ?, ?, {", ".join("?" * len(ALL_FIELDS))}, ?, ?)""",
            (emp_id, emp["location_id"], kind, *(v[k] for k in ALL_FIELDS), by, at)).lastrowid
        db.commit()
        audit("vf_added", "vf_records", rec_id, {"resident": emp["name"], "type": KINDS[kind],
                                                  **{k: v[k] for k in ALL_FIELDS if v[k]}}, site_id=emp["location_id"])
        flash(f"Added the {KIND_NOUNS[kind]}. Record the notice and the first verification below.", "ok")
        return redirect(url_for("vf_record", rec_id=rec_id))

    # ---------------------------------------------------------------- one residence / employer

    def record_page(rec, **kw):
        db = get_db()
        emp = get_resident(rec["employee_id"])
        checks = [(c, json.loads(c["checklist"])) for c in db.execute(
            "SELECT * FROM vf_checks WHERE record_id = ? ORDER BY checked_at DESC, id DESC", (rec["id"],))]
        notices = db.execute("SELECT * FROM vf_notices WHERE record_id = ? ORDER BY given_on DESC, id DESC",
                             (rec["id"],)).fetchall()
        last = next((c["checked_at"] for c, _ in checks if not c["voided_at"] and c["result"] == "VERIFIED"), None)
        is_due, due = due_info(rec, last)
        current = now()
        kw.setdefault("v", {k: rec[k] for k in ALL_FIELDS})
        kw.setdefault("c", {"date": current.strftime("%Y-%m-%d"), "time": current.strftime("%H:%M")})
        kw.setdefault("n", {"given_on": current.strftime("%Y-%m-%d"), "given_to": rec["contact"]})
        return render_template("verifications/record.html", **ctx(
            rec=rec, emp=emp, checks=checks, notices=notices, due=is_due, due_date=due, last_verified=last,
            today=current.strftime("%Y-%m-%d"), **kw))

    @app.route("/verifications/<int:rec_id>", methods=["GET", "POST"])
    @staff_required
    def vf_record(rec_id):
        rec = get_record(rec_id)
        if request.method == "GET":
            return record_page(rec)
        if not can_edit():
            abort(403)
        if rec["status"] in CLOSED:
            flash("This record is closed. Add the residence or employer again if it's back in use.", "error")
            return redirect(url_for("vf_record", rec_id=rec_id))
        v, errors = read_form(rec["kind"])
        reason = request.form.get("change_reason", "").strip()[:300]
        changes = {k: [rec[k], v[k]] for k in ALL_FIELDS if rec[k] != v[k]}
        if not errors and not changes:
            flash("Nothing changed.", "ok")
            return redirect(safe_back(url_for("vf_record", rec_id=rec_id)))
        if not reason:
            errors.append("Give a reason for the change, e.g. new supervisor, or moved within the building.")
        if errors:
            for e in errors:
                flash(e, "error")
            return record_page(rec, v=v, change_reason=reason, open_edit=True)
        db = get_db()
        db.execute(f"""UPDATE vf_records SET {", ".join(k + " = ?" for k in ALL_FIELDS)}, updated_by = ?,
                       updated_at = ? WHERE id = ?""", (*(v[k] for k in ALL_FIELDS), actor_name(), fmt(now()), rec_id))
        db.commit()
        audit("vf_changed", "vf_records", rec_id, {"changes": changes, "reason": reason}, site_id=rec["location_id"])
        flash("Saved. The change and reason are in the audit log.", "ok")
        return redirect(safe_back(url_for("vf_record", rec_id=rec_id)))

    @app.post("/verifications/<int:rec_id>/status")
    @staff_required
    def vf_status(rec_id):
        if not can_edit():
            abort(403)
        rec = get_record(rec_id)
        status = request.form.get("status", "")
        reason = request.form.get("reason", "").strip()[:500]
        if status not in STATUSES[rec["kind"]] or status == rec["status"]:
            flash("Pick a new status.", "error")
        elif not reason:
            flash("Give the reason for the status.", "error")
        elif rec["status"] in CLOSED:
            flash("This record is closed. Add the residence or employer again if it's back in use.", "error")
        elif status in GOOD and not get_db().execute(
                "SELECT 1 FROM vf_checks WHERE record_id = ? AND voided_at IS NULL AND result = 'VERIFIED'",
                (rec_id,)).fetchone():
            flash(f"Record a verification with the result “Verified” before marking it "
                  f"{STATUSES[rec['kind']][status].lower()}.", "error")
        else:
            db = get_db()
            db.execute("UPDATE vf_records SET status = ?, status_reason = ?, status_by = ?, status_at = ? WHERE id = ?",
                       (status, reason, actor_name(), fmt(now()), rec_id))
            db.commit()
            audit("vf_status", "vf_records", rec_id, {"from": rec["status"], "to": status, "reason": reason},
                  site_id=rec["location_id"])
            flash(f"Status set to {STATUSES[rec['kind']][status]}.", "ok")
        return redirect(url_for("vf_record", rec_id=rec_id))

    @app.post("/verifications/<int:rec_id>/notice")
    @staff_required
    def vf_notice(rec_id):
        rec = get_record(rec_id)
        f = request.form
        n = {"given_to": f.get("given_to", "").strip()[:120], "given_on": f.get("given_on", "").strip(),
             "method": f.get("method", ""), "acknowledged": 1 if f.get("acknowledged") else 0,
             "note": f.get("note", "").strip()[:500]}
        errors = []
        if not n["given_to"]:
            errors.append("Enter who was given the notice.")
        if n["method"] not in NOTICE_METHODS:
            errors.append("Pick how the notice was given.")
        try:
            if datetime.strptime(n["given_on"], "%Y-%m-%d").date() > now().date():
                errors.append("The notice date can't be in the future.")
        except ValueError:
            errors.append("Enter the date the notice was given.")
        if errors:
            for e in errors:
                flash(e, "error")
            return record_page(rec, n=n, open_notice=True)
        db = get_db()
        nid = db.execute("""INSERT INTO vf_notices (record_id, given_to, given_on, method, acknowledged, note, by_name,
                            recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                         (rec_id, n["given_to"], n["given_on"], n["method"], n["acknowledged"], n["note"],
                          actor_name(), fmt(now()))).lastrowid
        db.commit()
        audit("vf_notice", "vf_notices", nid, {"record": rec_id, **n}, site_id=rec["location_id"])
        flash("Notice recorded.", "ok")
        return redirect(url_for("vf_record", rec_id=rec_id))

    @app.post("/verifications/<int:rec_id>/check")
    @staff_required
    def vf_check(rec_id):
        rec = get_record(rec_id)
        kind = rec["kind"]
        f = request.form
        c = {"date": f.get("date", "").strip(), "time": f.get("time", "").strip(), "method": f.get("method", ""),
             "contact_name": f.get("contact_name", "").strip()[:120], "result": f.get("result", ""),
             "note": f.get("note", "").strip()[:2000]}
        checklist = {k: f.get("q_" + k, "") for k, _ in CHECKLISTS[kind]}
        errors = []
        if rec["status"] in CLOSED:
            errors.append("This record is closed.")
        if c["method"] not in METHODS[kind]:
            errors.append("Pick how it was verified.")
        if c["result"] not in RESULTS:
            errors.append("Pick the result.")
        if any(a not in ANSWERS for a in checklist.values()):
            errors.append("Answer every checklist question (N/A if it doesn't apply).")
        checked_at = None
        try:
            checked_at = datetime.strptime(f"{c['date']} {c['time']}", "%Y-%m-%d %H:%M")
            if checked_at > now() + timedelta(minutes=5):
                errors.append("The time can't be in the future.")
        except ValueError:
            errors.append("Enter the date and time.")
        if c["result"] == "VERIFIED" and "NO" in checklist.values():
            errors.append("A checklist answer is No, so the result can't be Verified. Pick Discrepancy found.")
        if c["result"] in ("DISCREPANCY", "UNABLE") and not c["note"]:
            errors.append("Add a note saying what was wrong or why it couldn't be verified.")
        if c["method"] == "Other" and not c["note"]:
            errors.append("Add a note describing how it was verified.")
        if errors:
            for e in errors:
                flash(e, "error")
            return record_page(rec, c={**c, "checklist": checklist}, open_check=True)
        db = get_db()
        cid = db.execute(
            """INSERT INTO vf_checks (record_id, checked_at, method, contact_name, result, checklist, note, by_name,
                                      recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (rec_id, fmt(checked_at), c["method"], c["contact_name"], c["result"], json.dumps(checklist),
             c["note"], actor_name(), fmt(now()))).lastrowid
        db.commit()
        audit("vf_checked", "vf_checks", cid, {"record": rec_id, "type": KINDS[kind], "checked_at": fmt(checked_at),
                                               "method": c["method"], "result": c["result"],
                                               "checklist": checklist}, site_id=rec["location_id"])
        msg = f"{RESULTS[c['result']]} recorded."
        if rec["status"] == "PENDING" and c["result"] == "VERIFIED" and can_edit():
            msg += f" Set the status to {STATUSES[kind]['APPROVED' if kind == 'home' else 'VERIFIED']} when it's ready."
        flash(msg, "ok")
        return redirect(url_for("vf_record", rec_id=rec_id))

    @app.post("/verifications/checks/<int:check_id>/void")
    @staff_required
    def vf_check_void(check_id):
        chk = get_db().execute("SELECT * FROM vf_checks WHERE id = ?", (check_id,)).fetchone()
        if chk is None:
            abort(404)
        rec = get_record(chk["record_id"])
        reason = request.form.get("reason", "").strip()[:300]
        if chk["voided_at"]:
            flash("Already voided.", "error")
        elif not reason:
            flash("Give the reason for voiding the verification.", "error")
        else:
            get_db().execute("UPDATE vf_checks SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
                             (fmt(now()), actor_name(), reason, check_id))
            get_db().commit()
            audit("vf_check_voided", "vf_checks", check_id, {"record": rec["id"], "reason": reason,
                                                             "result": chk["result"], "checked_at": chk["checked_at"]},
                  site_id=rec["location_id"])
            flash("Verification voided. It stays on the record, struck through.", "ok")
        return redirect(url_for("vf_record", rec_id=rec["id"]))
