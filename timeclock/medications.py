"""Resident medication lists, with a complete, tamper-resistant history.

What makes it auditable:
- Nothing is deleted. A medication that stops is discontinued with a reason and stays on file.
  A database trigger refuses deletes.
- Every add, change and discontinue needs a reason and writes a numbered version to
  medication_history: who, when, the reason, what changed (before and after) and a snapshot
  of the whole record. Triggers make that history append-only, so any earlier version can be
  shown exactly as it was.
- Allergies and medication notes are versioned the same way.
- Every change, every time someone opens a resident's medication record, and every export is
  written to the audit log (hash-chained, see security.py).

Who can do what: all staff and the admin can view (Security Monitors often observe residents
taking their medication). Only the admin, Administrative staff and Case Managers can add,
change or discontinue.
"""
import io
import json
import re
from datetime import datetime

from flask import Response, abort, flash, redirect, render_template, request, session, url_for

from . import sites
from .db import ReadableCSV, CATEGORY_LABELS, RESIDENT_CATEGORIES, fmt, get_db, now
from .security import actor_name, audit, audit_seen, safe_back

EDITOR_CATEGORIES = ("administrative", "case_manager")
ROUTES = ["Oral", "Sublingual", "Topical", "Inhaled", "Injection", "Eye drops", "Ear drops", "Nasal", "Patch",
          "Other"]
FREQUENCIES = ["Once daily", "Twice daily", "Three times daily", "Four times daily", "Every morning",
               "At bedtime", "Every 4 hours", "Every 6 hours", "Every 8 hours", "Every 12 hours", "Weekly",
               "As needed (PRN)"]
STORAGE = {"staff": "Held by staff", "self": "Resident keeps it"}
FIELDS = ["name", "strength", "dose", "route", "frequency", "times", "reason", "prescriber", "pharmacy",
          "rx_number", "start_date", "end_date", "controlled", "storage", "instructions"]
LABELS = {"name": "Medication", "strength": "Strength", "dose": "Dose", "route": "Route", "frequency": "Frequency",
          "times": "Times", "reason": "Reason / condition", "prescriber": "Prescriber", "pharmacy": "Pharmacy",
          "rx_number": "Rx number", "start_date": "Start date", "end_date": "End date",
          "controlled": "Controlled substance", "storage": "Storage", "instructions": "Instructions",
          "status": "Status", "allergies": "Allergies", "notes": "Medication notes"}
LIMITS = {"name": 120, "strength": 60, "dose": 80, "route": 40, "frequency": 80, "times": 100, "reason": 200,
          "prescriber": 120, "pharmacy": 120, "rx_number": 60, "instructions": 1000}
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _shown(field, value):
    """A stored value as people should read it in the history."""
    if field == "controlled":
        return "Yes" if value else "No"
    if field == "storage":
        return STORAGE.get(value, value)
    return value if value not in (None, "") else "—"


_ORDER = {k: i for i, k in enumerate([*FIELDS, "status", "allergies", "notes"])}


def _ordered(changes_json):
    """[(field, [before, after])] in form order, from the stored JSON."""
    return sorted(json.loads(changes_json).items(), key=lambda kv: _ORDER.get(kv[0], 99))


def _snapshot(row, fields):
    return {k: row[k] for k in fields}


def _history(employee_id, medication_id, version, action, changes, snapshot, reason):
    get_db().execute(
        """INSERT INTO medication_history (employee_id, medication_id, version, action, changes, snapshot, reason,
                                           by_name, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (employee_id, medication_id, version, action, json.dumps(changes, sort_keys=True),
         json.dumps(snapshot, sort_keys=True), reason, actor_name(), fmt(now())))


def register(app, staff_required, current_staff):

    def can_edit():
        staff = current_staff()
        return bool(session.get("admin")) or bool(staff and staff["category"] in EDITOR_CATEGORIES)

    @app.context_processor
    def _med_ctx():
        # med_form: what medications/_form.html needs, for the Add Medication form on other pages.
        return {"med_editor_categories": EDITOR_CATEGORIES,
                "med_form": {"routes": ROUTES, "frequencies": FREQUENCIES, "storage": STORAGE}}

    def get_resident(emp_id):
        emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone()
        if emp is None or emp["category"] not in RESIDENT_CATEGORIES:
            abort(404)
        sites.require(emp["location_id"])
        return emp

    def get_med(med_id):
        med = get_db().execute("SELECT m.*, e.location_id FROM medications m JOIN employees e ON e.id = m.employee_id "
                               "WHERE m.id = ?", (med_id,)).fetchone()
        if med is None:
            abort(404)
        sites.require(med["location_id"])
        return med

    def read_form():
        f = request.form
        v = {k: f.get(k, "").strip()[:LIMITS.get(k, 20)] for k in FIELDS if k != "controlled"}
        v["controlled"] = 1 if f.get("controlled") else 0
        errors = []
        if not v["name"]:
            errors.append("Enter the medication name.")
        if not v["dose"]:
            errors.append("Enter the dose, e.g. 1 tablet or 10 mL.")
        if v["route"] not in ROUTES:
            errors.append("Pick a route.")
        if not v["frequency"]:
            errors.append("Enter how often it's taken.")
        if v["storage"] not in STORAGE:
            errors.append("Pick where it's kept.")
        times = [t for t in re.split(r"[,;\s]+", v["times"]) if t]
        if any(not _HHMM.match(t) for t in times):
            errors.append("Times must be 24-hour HH:MM separated by commas, e.g. 08:00, 20:00.")
        else:
            v["times"] = ", ".join(sorted(set(times)))
        for key in ("start_date", "end_date"):
            if v[key]:
                try:
                    datetime.strptime(v[key], "%Y-%m-%d")
                except ValueError:
                    errors.append(f"{LABELS[key]} isn't a valid date.")
        if not v["start_date"]:
            errors.append("Enter the start date.")
        if v["start_date"] and v["end_date"] and v["end_date"] < v["start_date"]:
            errors.append("The end date can't be before the start date.")
        return v, errors

    def form_ctx(**kw):
        return dict(routes=ROUTES, frequencies=FREQUENCIES, storage=STORAGE, labels=LABELS, editable=can_edit(), **kw)

    # ---------------------------------------------------------------- list

    @app.get("/medications")
    @staff_required
    def medications():
        q = request.args.get("q", "").strip()
        marks = ",".join("?" * len(RESIDENT_CATEGORIES))
        where, args = sites.scope("e.location_id")
        sql = f"""SELECT e.id, e.name, e.category, e.location_id, e.active, p.allergies,
                         (SELECT COUNT(*) FROM medications m WHERE m.employee_id = e.id AND m.status = 'ACTIVE') AS active_meds,
                         (SELECT COUNT(*) FROM medications m WHERE m.employee_id = e.id AND m.status = 'ACTIVE'
                            AND m.controlled = 1) AS controlled,
                         (SELECT MAX(at) FROM medication_history h WHERE h.employee_id = e.id) AS last_change
                  FROM employees e LEFT JOIN medication_profiles p ON p.employee_id = e.id
                  WHERE e.category IN ({marks}) AND e.active = 1{where}"""
        params = [*RESIDENT_CATEGORIES, *args]
        if q:
            sql += """ AND (e.name LIKE ? OR EXISTS (SELECT 1 FROM medications m WHERE m.employee_id = e.id
                       AND m.status = 'ACTIVE' AND m.name LIKE ?))"""
            params += [f"%{q}%", f"%{q}%"]
        rows = get_db().execute(sql + " ORDER BY e.name COLLATE NOCASE", params).fetchall()
        audit_seen("med_viewed", "medications", "", {"record": "Medication lists", **({"search": q[:60]} if q else {})})
        from .mar import day_tally           # mar.py builds on this module
        return render_template("medications/list.html", rows=rows, q=q, editable=can_edit(),
                               tally=day_tally(sites.current_site_id()))

    @app.get("/medications.csv")
    @staff_required
    def medications_csv():
        if not can_edit():
            abort(403)
        where, args = sites.scope("e.location_id")
        rows = get_db().execute(
            f"""SELECT m.*, e.name AS resident, e.category, e.location_id, p.allergies FROM medications m
                JOIN employees e ON e.id = m.employee_id LEFT JOIN medication_profiles p ON p.employee_id = e.id
                WHERE 1=1{where} ORDER BY e.name COLLATE NOCASE, m.status, m.name COLLATE NOCASE""", args).fetchall()
        names = sites.names()
        buf = io.StringIO()
        w = ReadableCSV(buf)
        w.writerow(["Resident", "Category", "Site", "Allergies", *[LABELS[k] for k in FIELDS], "Status",
                    "Discontinued", "Discontinued By", "Discontinue Reason", "Version", "Last Changed By",
                    "Last Changed"])
        for r in rows:
            w.writerow([r["resident"], CATEGORY_LABELS.get(r["category"], ""), names.get(r["location_id"], ""),
                        r["allergies"] or "", *[_shown(k, r[k]) if k in ("controlled", "storage") else r[k]
                                                 for k in FIELDS],
                        r["status"].title(), r["discontinued_at"] or "", r["discontinued_by"] or "",
                        r["discontinue_reason"], r["version"], r["updated_by"] or r["created_by"],
                        r["updated_at"] or r["created_at"]])
        name = f"medications-{now():%Y-%m-%d}.csv"
        audit("export", "medications", "", {"file": name, "rows": len(rows)})
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={name}"})

    # ---------------------------------------------------------------- one resident

    @app.get("/medications/resident/<int:emp_id>")
    @staff_required
    def resident_meds(emp_id):
        emp = get_resident(emp_id)
        db = get_db()
        meds = db.execute("SELECT * FROM medications WHERE employee_id = ? ORDER BY status, name COLLATE NOCASE",
                          (emp_id,)).fetchall()
        profile = db.execute("SELECT * FROM medication_profiles WHERE employee_id = ?", (emp_id,)).fetchone()
        history = db.execute("""SELECT h.*, m.name AS med_name FROM medication_history h
                                LEFT JOIN medications m ON m.id = h.medication_id
                                WHERE h.employee_id = ? ORDER BY h.at DESC, h.id DESC""", (emp_id,)).fetchall()
        # Health information: record who looked at it.
        audit("med_viewed", "employees", emp_id, {"resident": emp["name"]}, site_id=emp["location_id"])
        return render_template("medications/resident.html", **form_ctx(
            emp=emp, meds=meds, profile=profile, history=[(h, _ordered(h["changes"])) for h in history],
            v={"start_date": now().strftime("%Y-%m-%d"), "storage": "staff"}, today=now().strftime("%Y-%m-%d"),
            shown=_shown))

    @app.post("/medications/resident/<int:emp_id>")
    @staff_required
    def med_add(emp_id):
        if not can_edit():
            abort(403)
        emp = get_resident(emp_id)
        v, errors = read_form()
        reason = request.form.get("change_reason", "").strip()[:300]
        if not reason:
            errors.append("Give the source or reason, e.g. prescription from Dr. Lee, or intake list.")
        if errors:
            for e in errors:
                flash(e, "error")
            db = get_db()
            return render_template("medications/resident.html", **form_ctx(
                emp=emp, v=v, change_reason=reason, open_add=True, today=now().strftime("%Y-%m-%d"), shown=_shown,
                meds=db.execute("SELECT * FROM medications WHERE employee_id = ? ORDER BY status, name", (emp_id,)).fetchall(),
                profile=db.execute("SELECT * FROM medication_profiles WHERE employee_id = ?", (emp_id,)).fetchone(),
                history=[]))
        by, at = actor_name(), fmt(now())
        db = get_db()
        med_id = db.execute(
            f"""INSERT INTO medications (employee_id, {", ".join(FIELDS)}, created_by, created_at)
                VALUES (?, {", ".join("?" * len(FIELDS))}, ?, ?)""", (emp_id, *(v[k] for k in FIELDS), by, at)).lastrowid
        snap = {**v, "status": "ACTIVE"}
        _history(emp_id, med_id, 1, "added", {k: [None, v[k]] for k in FIELDS if v[k] not in ("", 0)}, snap, reason)
        db.commit()
        audit("med_added", "medications", med_id, {"resident": emp["name"], "medication": v["name"],
                                                   "dose": v["dose"], "reason": reason}, site_id=emp["location_id"])
        flash(f"Added {v['name']}.", "ok")
        if request.form.get("back") == "edit":                               # added from the Edit page
            return redirect(url_for("edit_employee", emp_id=emp_id) + "#medications")
        return redirect(safe_back(url_for("resident_meds", emp_id=emp_id)))  # or the Employees list

    @app.post("/medications/resident/<int:emp_id>/profile")
    @staff_required
    def med_profile(emp_id):
        if not can_edit():
            abort(403)
        emp = get_resident(emp_id)
        db = get_db()
        old = db.execute("SELECT * FROM medication_profiles WHERE employee_id = ?", (emp_id,)).fetchone()
        new = {"allergies": request.form.get("allergies", "").strip()[:1000],
               "notes": request.form.get("notes", "").strip()[:2000]}
        reason = request.form.get("change_reason", "").strip()[:300]
        before = {k: (old[k] if old else "") for k in new}
        changes = {k: [before[k], new[k]] for k in new if before[k] != new[k]}
        if not changes:
            flash("Nothing changed.", "ok")
        elif not reason:
            flash("Give a reason for the change.", "error")
        else:
            by, at = actor_name(), fmt(now())
            db.execute("""INSERT INTO medication_profiles (employee_id, allergies, notes, updated_by, updated_at)
                          VALUES (?, ?, ?, ?, ?) ON CONFLICT(employee_id) DO UPDATE SET allergies = excluded.allergies,
                          notes = excluded.notes, updated_by = excluded.updated_by, updated_at = excluded.updated_at""",
                       (emp_id, new["allergies"], new["notes"], by, at))
            version = db.execute("SELECT COUNT(*) FROM medication_history WHERE employee_id = ? AND medication_id IS NULL",
                                 (emp_id,)).fetchone()[0] + 1
            _history(emp_id, None, version, "profile", changes, new, reason)
            db.commit()
            audit("med_profile_changed", "employees", emp_id, {"changes": changes, "reason": reason},
                  site_id=emp["location_id"])
            flash("Allergies and notes saved.", "ok")
        return redirect(url_for("resident_meds", emp_id=emp_id))

    # ---------------------------------------------------------------- one medication

    @app.route("/medications/<int:med_id>", methods=["GET", "POST"])
    @staff_required
    def med_edit(med_id):
        med = get_med(med_id)
        emp = get_resident(med["employee_id"])
        db = get_db()
        if request.method == "POST":
            if not can_edit():
                abort(403)
            if med["status"] != "ACTIVE":
                flash("A discontinued medication can't be changed. Add it again if it's restarted.", "error")
                return redirect(url_for("med_edit", med_id=med_id))
            v, errors = read_form()
            reason = request.form.get("change_reason", "").strip()[:300]
            changes = {k: [med[k], v[k]] for k in FIELDS if med[k] != v[k]}
            if not errors and not changes:
                flash("Nothing changed.", "ok")
                return redirect(safe_back(url_for("med_edit", med_id=med_id)))
            if not reason:
                errors.append("Give a reason for the change, e.g. dose increased per Dr. Lee.")
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_template("medications/edit.html", **form_ctx(
                    med=med, emp=emp, v=v, change_reason=reason, versions=versions(med_id), shown=_shown,
                    fields=FIELDS))
            by, at, version = actor_name(), fmt(now()), med["version"] + 1
            db.execute(f"""UPDATE medications SET {", ".join(k + " = ?" for k in FIELDS)}, version = ?,
                           updated_by = ?, updated_at = ? WHERE id = ?""",
                       (*(v[k] for k in FIELDS), version, by, at, med_id))
            _history(emp["id"], med_id, version, "changed", changes, {**v, "status": "ACTIVE"}, reason)
            db.commit()
            audit("med_changed", "medications", med_id, {"resident": emp["name"], "changes": changes, "reason": reason},
                  site_id=emp["location_id"])
            flash(f"Saved {v['name']} (version {version}).", "ok")
            return redirect(safe_back(url_for("resident_meds", emp_id=emp["id"])))
        audit("med_viewed", "medications", med_id, {"resident": emp["name"], "medication": med["name"]},
              site_id=emp["location_id"])
        return render_template("medications/edit.html", **form_ctx(
            med=med, emp=emp, v={k: med[k] for k in FIELDS}, versions=versions(med_id), shown=_shown, fields=FIELDS))

    def versions(med_id):
        return [(h, _ordered(h["changes"]), json.loads(h["snapshot"])) for h in get_db().execute(
            "SELECT * FROM medication_history WHERE medication_id = ? ORDER BY version DESC", (med_id,))]

    @app.post("/medications/<int:med_id>/discontinue")
    @staff_required
    def med_discontinue(med_id):
        if not can_edit():
            abort(403)
        med = get_med(med_id)
        emp = get_resident(med["employee_id"])
        reason = request.form.get("reason", "").strip()[:300]
        if med["status"] != "ACTIVE":
            flash("Already discontinued.", "error")
        elif not reason:
            flash("Give the reason it was discontinued.", "error")
        else:
            by, at, version = actor_name(), fmt(now()), med["version"] + 1
            db = get_db()
            db.execute("""UPDATE medications SET status = 'DISCONTINUED', discontinued_at = ?, discontinued_by = ?,
                          discontinue_reason = ?, version = ?, updated_by = ?, updated_at = ? WHERE id = ?""",
                       (at, by, reason, version, by, at, med_id))
            _history(emp["id"], med_id, version, "discontinued", {"status": ["ACTIVE", "DISCONTINUED"]},
                     {**_snapshot(med, FIELDS), "status": "DISCONTINUED"}, reason)
            db.commit()
            audit("med_discontinued", "medications", med_id,
                  {"resident": emp["name"], "medication": med["name"], "reason": reason}, site_id=emp["location_id"])
            flash(f"Discontinued {med['name']}. It stays on the record.", "ok")
        return redirect(safe_back(url_for("resident_meds", emp_id=emp["id"])))
