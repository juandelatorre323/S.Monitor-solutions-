"""Medication administration log (MAR) and controlled substance counts.

Doses
    Each active medication's times (e.g. "08:00, 20:00") are its scheduled doses. A dose can be
    recorded from MED_WINDOW_MINUTES before its time; after MED_WINDOW_MINUTES past it, it is
    overdue and shows in the alert bar until it is recorded. Staff record each dose as Taken,
    Refused, Held or Not available, with the time and a note (required for anything but Taken).
    As-needed (PRN) and other unscheduled doses can be recorded at any time, with a reason.
    Doses scheduled before a medication was added to the app are shown as not tracked.

Corrections
    Records are never edited or deleted. A wrong entry is voided with a reason (database
    triggers allow only that, once) and the dose recorded again.

Controlled substance counts
    Two people count each controlled medication held by staff, typically at every shift change.
    The app works out the expected amount: the last count, plus any amount received, minus the
    doses recorded as taken since then. If the count doesn't match, a note is required and the
    count is flagged.

Every dose, void and count is written to the audit log. All staff can record doses and
counts; anyone can void with a reason.
"""
import re
from datetime import datetime, timedelta

from flask import abort, current_app, flash, redirect, render_template, request, session, url_for

from . import sites
from .db import RESIDENT_CATEGORIES, fmt, get_db, now, parse
from .security import actor_name, audit, audit_seen

STATUSES = {"TAKEN": "Taken", "REFUSED": "Refused", "HELD": "Held", "UNAVAILABLE": "Not available"}
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_AMOUNT = re.compile(r"^\s*(\d+(?:\.\d+)?)")


def med_times(med):
    return [t for t in re.split(r"[,;\s]+", med["times"] or "") if _HHMM.match(t)]


def is_prn(med):
    return not med_times(med) or "prn" in (med["frequency"] or "").lower() or "needed" in (med["frequency"] or "").lower()


def amount(dose):
    """Leading number of a dose ('2 tablets' -> 2.0), or None."""
    m = _AMOUNT.match(dose or "")
    return float(m.group(1)) if m else None


def _window():
    return timedelta(minutes=current_app.config["MED_WINDOW_MINUTES"])


def slots(med, day, records):
    """The scheduled doses of one medication on one day (a date), each with its status:
    recorded, due, upcoming, late (overdue / not recorded) or untracked."""
    d = f"{day:%Y-%m-%d}"
    if med["start_date"] > d or (med["end_date"] and med["end_date"] < d):
        return []
    current, win = now(), _window()
    out = []
    for t in med_times(med):
        slot = datetime.strptime(f"{d}T{t}", "%Y-%m-%dT%H:%M")
        key = fmt(slot)
        if med["discontinued_at"] and key > med["discontinued_at"]:
            continue
        rec = records.get((med["id"], key))
        if rec:
            status = "recorded"
        elif key < med["created_at"][:16] + ":00":
            status = "untracked"
        elif current < slot - win:
            status = "upcoming"
        elif current <= slot + win:
            status = "due"
        else:
            status = "late"
        out.append({"slot": slot, "key": key, "time": t, "status": status, "record": rec})
    return out


def _meds_in_scope(site_id, day=None):
    """Medications of active residents (at one site, or all), active on `day` if given."""
    marks = ",".join("?" * len(RESIDENT_CATEGORIES))
    sql = f"""SELECT m.*, e.name AS resident, e.location_id, p.allergies FROM medications m
              JOIN employees e ON e.id = m.employee_id
              LEFT JOIN medication_profiles p ON p.employee_id = e.id
              WHERE e.active = 1 AND e.category IN ({marks})"""
    args = [*RESIDENT_CATEGORIES]
    if site_id:
        sql += " AND e.location_id = ?"
        args.append(site_id)
    if day:
        sql += " AND (m.status = 'ACTIVE' OR m.discontinued_at >= ?)"
        args.append(f"{day:%Y-%m-%d}")
    else:
        sql += " AND m.status = 'ACTIVE'"
    return get_db().execute(sql + " ORDER BY e.name COLLATE NOCASE, m.name COLLATE NOCASE", args).fetchall()


def _records(med_ids, start, end):
    """{(medication_id, scheduled_for): record} for non-voided scheduled doses in [start, end]."""
    if not med_ids:
        return {}
    rows = get_db().execute(
        f"""SELECT * FROM med_admin WHERE voided_at IS NULL AND scheduled_for BETWEEN ? AND ?
            AND medication_id IN ({",".join("?" * len(med_ids))})""", (start, end, *med_ids)).fetchall()
    return {(r["medication_id"], r["scheduled_for"]): r for r in rows}


def overdue(site_id=None):
    """Scheduled doses in the last 24 hours that are overdue and not recorded."""
    current = now()
    meds = _meds_in_scope(site_id)
    days = (current.date() - timedelta(days=1), current.date())
    recs = _records([m["id"] for m in meds], f"{days[0]:%Y-%m-%d}", f"{days[1]:%Y-%m-%d}T23:59:59")
    out = []
    for m in meds:
        for day in days:
            for s in slots(m, day, recs):
                if s["status"] == "late" and s["slot"] >= current - timedelta(hours=24):
                    out.append({"med": m, **s})
    return sorted(out, key=lambda x: x["key"])


def day_tally(site_id):
    """How many of today's scheduled doses are recorded, due, late (overdue) and upcoming."""
    today = now().date()
    d = f"{today:%Y-%m-%d}"
    meds = _meds_in_scope(site_id, today)
    recs = _records([m["id"] for m in meds], d, d + "T23:59:59")
    states = [s["status"] for m in meds for s in slots(m, today, recs)]
    return {k: states.count(k) for k in ("recorded", "due", "late", "upcoming")}


def register(app, staff_required, current_staff):

    app.jinja_env.filters["num"] = lambda x: "" if x is None else f"{x:g}"

    @app.context_processor
    def _mar_ctx():
        ctx = {"mar_statuses": STATUSES}
        if (session.get("admin") or current_staff()) and request.endpoint not in (
                None, "kiosk", "site_kiosk", "admin_login", "staff_login", "static"):
            ctx["mar_overdue"] = overdue(sites.current_site_id())
        return ctx

    def get_med(med_id):
        med = get_db().execute(
            """SELECT m.*, e.name AS resident, e.location_id, e.category, p.allergies FROM medications m
               JOIN employees e ON e.id = m.employee_id LEFT JOIN medication_profiles p ON p.employee_id = e.id
               WHERE m.id = ?""", (med_id,)).fetchone()
        if med is None:
            abort(404)
        sites.require(med["location_id"])
        return med

    # The Med Log used to be its own module at /mar: old links and open forms keep working.
    @app.route("/mar", methods=["GET", "POST"])
    @app.route("/mar/<path:rest>", methods=["GET", "POST"])
    def mar_old(rest=""):
        query = request.query_string.decode()
        return redirect("/medications/log" + (f"/{rest}" if rest else "") + (f"?{query}" if query else ""), code=308)

    # ---------------------------------------------------------------- the day's doses

    @app.get("/medications/log")
    @staff_required
    def mar():
        try:
            day = datetime.strptime(request.args.get("date", ""), "%Y-%m-%d").date()
        except ValueError:
            day = now().date()
        sid = sites.current_site_id()
        meds = _meds_in_scope(sid, day)
        d = f"{day:%Y-%m-%d}"
        audit_seen("med_viewed", "medications", "", {"record": "Med Log", "date": d})
        recs = _records([m["id"] for m in meds], d, d + "T23:59:59")
        residents = {}
        for m in meds:
            day_slots = slots(m, day, recs)
            if not day_slots and not is_prn(m) and m["status"] != "ACTIVE":
                continue
            r = residents.setdefault(m["employee_id"], {"name": m["resident"], "allergies": m["allergies"],
                                                         "location_id": m["location_id"], "meds": []})
            r["meds"].append({"med": m, "slots": day_slots, "prn": is_prn(m)})
        where, args = sites.scope("a.location_id")
        log = get_db().execute(
            f"""SELECT a.*, m.name AS med_name, m.strength, e.name AS resident FROM med_admin a
                JOIN medications m ON m.id = a.medication_id JOIN employees e ON e.id = a.employee_id
                WHERE a.given_at BETWEEN ? AND ?{where} ORDER BY a.given_at DESC, a.id DESC""",
            (d, d + "T23:59:59", *args)).fetchall()
        tally = {k: sum(1 for r in residents.values() for m in r["meds"] for s in m["slots"] if s["status"] == k)
                 for k in ("recorded", "due", "late", "upcoming")}
        return render_template("mar/day.html", residents=list(residents.values()), log=log, day=day, tally=tally,
                               today=now().date(), prev=day - timedelta(days=1), next=day + timedelta(days=1),
                               window=current_app.config["MED_WINDOW_MINUTES"])

    # ---------------------------------------------------------------- record a dose

    @app.route("/medications/log/record/<int:med_id>", methods=["GET", "POST"])
    @staff_required
    def mar_record(med_id):
        med = get_med(med_id)
        slot_key = request.values.get("slot", "")
        slot = None
        if slot_key:
            try:
                slot_dt = parse(slot_key)
            except ValueError:
                abort(400)
            day_recs = _records([med_id], f"{slot_dt:%Y-%m-%d}", f"{slot_dt:%Y-%m-%d}T23:59:59")
            slot = next((s for s in slots(med, slot_dt.date(), day_recs) if s["key"] == slot_key), None)
            if slot is None:
                abort(404)
            if slot["record"]:
                flash("That dose has already been recorded. Void it first to record it again.", "error")
                return redirect(url_for("mar", date=f"{slot_dt:%Y-%m-%d}"))
        current = now()
        v = {"status": request.form.get("status", ""), "date": request.form.get("date", (slot["slot"] if slot else current).strftime("%Y-%m-%d")),
             "time": request.form.get("time", current.strftime("%H:%M")).strip(),
             "dose": request.form.get("dose", med["dose"]).strip()[:80], "note": request.form.get("note", "").strip()[:500]}
        if request.method == "POST":
            errors = []
            if med["status"] != "ACTIVE":
                errors.append("This medication has been discontinued.")
            if v["status"] not in STATUSES:
                errors.append("Pick what happened: Taken, Refused, Held or Not available.")
            given_at = None
            try:
                given_at = fmt(datetime.strptime(f"{v['date']}T{v['time']}", "%Y-%m-%dT%H:%M")) \
                    if _HHMM.match(v["time"]) else None
            except ValueError:
                pass
            if not given_at:
                errors.append("Enter the date and 24-hour time (HH:MM).")
            elif given_at > fmt(current + timedelta(minutes=5)):
                errors.append("That time is in the future.")
            elif slot and abs((parse(given_at) - slot["slot"]).total_seconds()) > 12 * 3600:
                errors.append("The time must be within 12 hours of the scheduled dose.")
            if not v["dose"]:
                errors.append("Enter the dose given.")
            if v["status"] != "TAKEN" and not v["note"]:
                errors.append("Add a note saying why (refused, held or not available).")
            elif not slot and not v["note"]:
                errors.append("Add the reason for this as-needed or unscheduled dose.")
            if not errors:
                db = get_db()
                try:
                    rec_id = db.execute(
                        """INSERT INTO med_admin (medication_id, employee_id, location_id, scheduled_for, given_at, status,
                                                  dose, note, by_name, recorded_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (med_id, med["employee_id"], med["location_id"], slot["key"] if slot else None, given_at,
                         v["status"], v["dose"], v["note"], actor_name(), fmt(current))).lastrowid
                    db.commit()
                except Exception:                                  # unique index: someone just recorded it
                    db.rollback()
                    flash("That dose has already been recorded.", "error")
                    return redirect(url_for("mar", date=v["date"]))
                audit("mar_recorded", "med_admin", rec_id,
                      {"resident": med["resident"], "medication": med["name"], "scheduled_for": slot["key"] if slot else None,
                       "given_at": given_at, "status": v["status"], "dose": v["dose"]}, site_id=med["location_id"])
                flash(f"Recorded {med['name']} for {med['resident']}: {STATUSES[v['status']]}.", "ok")
                return redirect(url_for("mar", date=given_at[:10]))
            for e in errors:
                flash(e, "error")
        audit_seen("med_viewed", "medications", med_id, {"resident": med["resident"], "medication": med["name"]},
                   site_id=med["location_id"])
        return render_template("mar/record.html", med=med, slot=slot, v=v, prn=is_prn(med))

    @app.post("/medications/log/<int:rec_id>/void")
    @staff_required
    def mar_void(rec_id):
        rec = get_db().execute("SELECT * FROM med_admin WHERE id = ?", (rec_id,)).fetchone()
        if rec is None:
            abort(404)
        sites.require(rec["location_id"])
        reason = request.form.get("reason", "").strip()[:300]
        if rec["voided_at"]:
            flash("Already voided.", "error")
        elif not reason:
            flash("Give the reason for voiding the entry.", "error")
        else:
            get_db().execute("UPDATE med_admin SET voided_at = ?, voided_by = ?, void_reason = ? WHERE id = ?",
                             (fmt(now()), actor_name(), reason, rec_id))
            get_db().commit()
            audit("mar_voided", "med_admin", rec_id, {"reason": reason, "status": rec["status"],
                                                       "given_at": rec["given_at"]}, site_id=rec["location_id"])
            flash("Entry voided. It stays in the log, struck through. Record the dose again if needed.", "ok")
        return redirect(request.form.get("next") if (request.form.get("next") or "").startswith("/medications/log")
                        else url_for("mar", date=rec["given_at"][:10]))

    # ---------------------------------------------------------------- one resident's record

    @app.get("/medications/log/resident/<int:emp_id>")
    @staff_required
    def mar_resident(emp_id):
        emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone()
        if emp is None or emp["category"] not in RESIDENT_CATEGORIES:
            abort(404)
        sites.require(emp["location_id"])
        today = now().date()
        try:
            end = datetime.strptime(request.args.get("end", ""), "%Y-%m-%d").date()
        except ValueError:
            end = today
        try:
            start = datetime.strptime(request.args.get("start", ""), "%Y-%m-%d").date()
        except ValueError:
            start = end.replace(day=1)
        if start > end:
            start, end = end, start
        if (end - start).days > 92:
            start = end - timedelta(days=92)
        db = get_db()
        meds = db.execute("SELECT * FROM medications WHERE employee_id = ? ORDER BY status, name COLLATE NOCASE",
                          (emp_id,)).fetchall()
        recs = _records([m["id"] for m in meds], f"{start:%Y-%m-%d}", f"{end:%Y-%m-%d}T23:59:59")
        summary = []
        for m in meds:
            counts = {"scheduled": 0, "not_recorded": 0, **{k: 0 for k in STATUSES}}
            day = start
            while day <= end:
                for s in slots(m, day, recs):
                    if s["status"] in ("untracked", "upcoming", "due"):
                        continue
                    counts["scheduled"] += 1
                    if s["record"]:
                        counts[s["record"]["status"]] += 1
                    else:
                        counts["not_recorded"] += 1
                day += timedelta(days=1)
            prn = db.execute("SELECT COUNT(*) FROM med_admin WHERE medication_id = ? AND scheduled_for IS NULL "
                             "AND voided_at IS NULL AND given_at BETWEEN ? AND ?",
                             (m["id"], f"{start:%Y-%m-%d}", f"{end:%Y-%m-%d}T23:59:59")).fetchone()[0]
            if counts["scheduled"] or prn or m["status"] == "ACTIVE":
                summary.append({"med": m, "prn": prn, **counts})
        log = db.execute(
            """SELECT a.*, m.name AS med_name, m.strength FROM med_admin a JOIN medications m ON m.id = a.medication_id
               WHERE a.employee_id = ? AND a.given_at BETWEEN ? AND ? ORDER BY a.given_at, a.id""",
            (emp_id, f"{start:%Y-%m-%d}", f"{end:%Y-%m-%d}T23:59:59")).fetchall()
        profile = db.execute("SELECT * FROM medication_profiles WHERE employee_id = ?", (emp_id,)).fetchone()
        audit("med_viewed", "employees", emp_id, {"resident": emp["name"], "record": "administration log",
                                                  "start": f"{start:%Y-%m-%d}", "end": f"{end:%Y-%m-%d}"},
              site_id=emp["location_id"])
        return render_template("mar/resident.html", emp=emp, summary=summary, log=log, profile=profile,
                               start=start, end=end, generated=fmt(now()), by=actor_name())

    # ---------------------------------------------------------------- controlled substance counts

    def count_state(med):
        """Last count, doses taken since, and the expected amount now (None if unknown)."""
        db = get_db()
        last = db.execute("SELECT * FROM med_counts WHERE medication_id = ? ORDER BY counted_at DESC, id DESC LIMIT 1",
                          (med["id"],)).fetchone()
        since = last["counted_at"] if last else ""
        taken = db.execute("""SELECT dose FROM med_admin WHERE medication_id = ? AND status = 'TAKEN'
                              AND voided_at IS NULL AND given_at > ?""", (med["id"], since)).fetchall()
        amounts = [amount(t["dose"]) for t in taken]
        used = None if any(a is None for a in amounts) else sum(amounts)
        expected = (last["counted"] - used) if (last and used is not None) else None
        return {"last": last, "doses": len(taken), "used": used, "expected": expected}

    def controlled():
        sid = sites.current_site_id()
        return [m for m in _meds_in_scope(sid) if m["controlled"] and m["storage"] == "staff"]

    @app.get("/medications/log/counts")
    @staff_required
    def med_counts():
        audit_seen("med_viewed", "medications", "", {"record": "Controlled counts"})
        meds = [{"med": m, **count_state(m)} for m in controlled()]
        where, args = sites.scope("c.location_id")
        history = get_db().execute(
            f"""SELECT c.*, m.name AS med_name, m.strength, e.name AS resident FROM med_counts c
                JOIN medications m ON m.id = c.medication_id JOIN employees e ON e.id = c.employee_id
                WHERE 1=1{where} ORDER BY c.counted_at DESC, c.id DESC LIMIT 100""", args).fetchall()
        return render_template("mar/counts.html", meds=meds, history=history, me=actor_name())

    @app.post("/medications/log/counts/<int:med_id>")
    @staff_required
    def med_count_save(med_id):
        med = get_med(med_id)
        if not (med["controlled"] and med["storage"] == "staff" and med["status"] == "ACTIVE"):
            abort(404)
        f = request.form
        state = count_state(med)
        errors = []
        try:
            counted = float(f.get("counted", ""))
            received = float(f.get("received") or 0)
            if counted < 0 or received < 0:
                raise ValueError
        except ValueError:
            counted = received = None
            errors.append("Enter the amount counted (and received, if any) as numbers.")
        witness = f.get("witness", "").strip()[:120]
        note = f.get("note", "").strip()[:500]
        if not witness:
            errors.append("A second person must witness the count. Enter their name.")
        elif witness.lower() == actor_name().lower():
            errors.append("The witness must be someone other than you.")
        expected = None
        if counted is not None and state["expected"] is not None:
            expected = state["expected"] + received
        if counted is not None and expected is not None and abs(counted - expected) > 1e-9 and not note:
            errors.append(f"The count ({counted:g}) doesn't match the expected {expected:g}. "
                          "Add a note explaining the difference, and report it.")
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("med_counts"))
        at = fmt(now())
        rec_id = get_db().execute(
            """INSERT INTO med_counts (medication_id, employee_id, location_id, counted_at, received, expected, counted,
                                       note, by_name, witness, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (med_id, med["employee_id"], med["location_id"], at, received, expected, counted, note, actor_name(),
             witness, at)).lastrowid
        get_db().commit()
        mismatch = expected is not None and abs(counted - expected) > 1e-9
        audit("med_count_recorded", "med_counts", rec_id,
              {"resident": med["resident"], "medication": med["name"], "counted": counted, "expected": expected,
               "received": received, "witness": witness, "discrepancy": mismatch}, site_id=med["location_id"])
        flash(f"Count saved for {med['name']} ({med['resident']})."
              + (" The count doesn't match: report the discrepancy." if mismatch else ""),
              "error" if mismatch else "ok")
        return redirect(url_for("med_counts"))
