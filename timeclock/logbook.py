"""Log Book: a time-stamped record of onsite activity and offsite verifications.

Staff write entries; nobody can edit or delete them. The admin can void an entry with a
reason, and it stays visible, struck through. The timeline can also show system events
(scans, BA/UA results, Secondary Log entries, ETA verifications and extensions) so the book
reads as one complete record of the shift.
"""
import re
from datetime import datetime, timedelta

from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for

from . import eta, homedetention, sites
from .security import actor_name, audit, audit_seen
from .call_log import ALL_ENTRIES_SQL, ENTRY_TYPE
from .db import (CATEGORY_LABELS, DIRECTION_LABELS, RESIDENT_CATEGORIES, SECONDARY_TYPES, TEST_RESULTS,
                 fmt, get_db, now)

# "Incident" is a quick one-line note; full reports go through the incident report form.
ONSITE_TYPES = ["Headcount / Wellness", "Incident", "Visitor", "Delivery", "Maintenance", "Shift change",
                "General note"]
VERIFY_METHODS = ["Phone call to resident", "Call to employer / destination", "Site visit",
                  "GPS / electronic monitoring", "Other"]
RESULTS = {"VERIFIED": "Verified", "UNVERIFIED": "Not verified"}
KINDS = {"onsite": "Onsite activity", "offsite": "Offsite verification"}
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def system_events(start, end, employee_id=None, site_id=None):
    """Events recorded elsewhere in the app, as timeline rows (for one site's people, or all)."""
    db = get_db()
    lo, hi = start + "T00:00:00", end + "T23:59:59"
    emp_sql = (" AND e.id = ?" if employee_id else "") + (" AND e.location_id = ?" if site_id else "")
    emp_arg = tuple(x for x in (employee_id, site_id) if x)
    events = []

    for p in db.execute(f"""SELECT p.*, e.name, e.category FROM punches p JOIN employees e ON e.id = p.employee_id
                            WHERE p.ts BETWEEN ? AND ? AND p.voided_at IS NULL{emp_sql}""", (lo, hi, *emp_arg)):
        events.append({"ts": p["ts"], "kind": "scan", "label": "Scan", "name": p["name"], "category": p["category"],
                       "details": f"{DIRECTION_LABELS[p['direction']]}" + (" (manual punch)" if p["source"] == "manual" else ""),
                       "by": "Kiosk" if p["source"] == "rfid" else (p["created_by"] or "Admin"), "flag": False})
    for p in db.execute(f"""SELECT p.*, e.name, e.category FROM punches p JOIN employees e ON e.id = p.employee_id
                            WHERE p.tests_at BETWEEN ? AND ? AND p.voided_at IS NULL{emp_sql}
                              AND (p.ba_result IS NOT NULL OR p.ua_result IS NOT NULL)""", (lo, hi, *emp_arg)):
        parts = [f"{k.upper()} {TEST_RESULTS[p[k + '_result']]}" for k in ("ba", "ua") if p[k + "_result"]]
        events.append({"ts": p["tests_at"], "kind": "tests", "label": "BA / UA", "name": p["name"],
                       "category": p["category"], "details": ", ".join(parts), "by": p["tests_by"],
                       "flag": "POS" in (p["ba_result"], p["ua_result"])})
    for s in db.execute(f"""SELECT s.*, e.name, e.category FROM {ALL_ENTRIES_SQL} s JOIN employees e ON e.id = s.employee_id
                            WHERE s.ts BETWEEN ? AND ? AND s.voided_at IS NULL{emp_sql}""", (lo, hi, *emp_arg)):
        t = {**SECONDARY_TYPES, "official_call": ENTRY_TYPE}.get(s["kind"], {"label": s["kind"], "results": {}, "flag": None})
        res = t["results"].get(s["result"], "no result yet")
        events.append({"ts": s["ts"], "kind": "secondary", "label": t["label"], "name": s["name"],
                       "category": s["category"], "details": res + (f" · {s['note']}" if s["note"] else ""),
                       "by": s["created_by"], "flag": s["result"] == t["flag"]})
    for v in db.execute(f"""SELECT l.*, e.name, e.category FROM eta_log l JOIN employees e ON e.id = l.employee_id
                            WHERE l.verified = 1 AND l.verified_at BETWEEN ? AND ?{emp_sql}""", (lo, hi, *emp_arg)):
        events.append({"ts": v["verified_at"], "kind": "eta", "label": "ETA verified", "name": v["name"],
                       "category": v["category"], "details": "Whereabouts verified on the ETA Log",
                       "by": v["verified_by"], "flag": False})
    for x in db.execute(f"""SELECT x.*, e.name, e.category FROM eta_extensions x JOIN eta_log l ON l.id = x.eta_id
                            JOIN employees e ON e.id = l.employee_id WHERE x.at BETWEEN ? AND ?{emp_sql}""",
                        (lo, hi, *emp_arg)):
        new = datetime.strptime(x["new_eta"], "%Y-%m-%dT%H:%M:%S").strftime("%b %d %H:%M")
        events.append({"ts": x["at"], "kind": "eta", "label": "ETA extended" if x["old_eta"] else "ETA set",
                       "name": x["name"], "category": x["category"], "details": f"to {new} · {x['reason']}",
                       "by": x["by_name"], "flag": False})
    events += homedetention.system_events(lo, hi, emp_sql, emp_arg)
    return events


def register(app, staff_required, current_staff):

    who = actor_name

    def residents():
        marks = ",".join("?" * len(RESIDENT_CATEGORIES))
        where, args = sites.scope("location_id")
        return get_db().execute(
            f"SELECT id, name, category FROM employees WHERE category IN ({marks}){where} ORDER BY active DESC, "
            "name COLLATE NOCASE", (*RESIDENT_CATEGORIES, *args)).fetchall()

    @app.get("/logbook")
    @staff_required
    def logbook():
        today = now().strftime("%Y-%m-%d")
        start = request.args.get("start") or today
        end = request.args.get("end") or start
        if end < start:
            start, end = end, start
        kind = request.args.get("kind", "")
        emp_id = request.args.get("employee", type=int)
        # "system" is a checkbox: present in the query string only when ticked. Default on.
        show_system = "system" in request.args or not request.args

        site_where, site_args = sites.scope("b.location_id")
        sql = ["""SELECT b.*, e.name, e.category AS emp_category FROM logbook b
                  LEFT JOIN employees e ON e.id = b.employee_id WHERE b.ts BETWEEN ? AND ?""" + site_where]
        args = [start + "T00:00:00", end + "T23:59:59", *site_args]
        if kind in KINDS:
            sql.append("AND b.kind = ?")
            args.append(kind)
        if emp_id:
            sql.append("AND b.employee_id = ?")
            args.append(emp_id)
        entries = [dict(r, source="entry") for r in get_db().execute(" ".join(sql), args)]
        if show_system and kind in ("", "system"):
            eta.sync()
            audit_seen("tests_viewed", "logbook", "", {"employee_id": emp_id, "start": start, "end": end})
            entries += [dict(ev, source="system")
                        for ev in system_events(start, end, emp_id, sites.current_site_id())]
        if kind == "system":
            entries = [e for e in entries if e["source"] == "system"]
        entries.sort(key=lambda e: e["ts"], reverse=True)

        return render_template(
            "logbook.html", entries=entries[:3000], residents=residents(),
            open_incidents=get_db().execute("SELECT COUNT(*) FROM incidents i WHERE status != 'CLOSED'"
                                            + site_where.replace("b.", "i."), site_args).fetchone()[0],
            onsite_types=ONSITE_TYPES, verify_methods=VERIFY_METHODS, results=RESULTS, kinds=KINDS,
            f={"start": start, "end": end, "kind": kind, "employee": emp_id, "system": show_system},
            today=today, now_hm=now().strftime("%H:%M"),
            counts={k: sum(1 for e in entries if e.get("kind") == k and e["source"] == "entry") for k in KINDS})

    @app.post("/logbook")
    @staff_required
    def logbook_add():
        f = request.form
        kind = f.get("kind", "")
        date, time = f.get("date", "").strip(), f.get("time", "").strip()
        details = f.get("details", "").strip()[:4000]
        contact = f.get("contact", "").strip()[:200]
        result = f.get("result", "") or None
        emp_id = f.get("employee_id", type=int)
        category = f.get("onsite_type" if kind == "onsite" else "method", "")
        try:
            ts = fmt(datetime.strptime(f"{date}T{time}", "%Y-%m-%dT%H:%M")) if _HHMM.match(time) else None
        except ValueError:
            ts = None

        errors = []
        if kind not in KINDS:
            errors.append("Pick an entry type.")
        if not ts:
            errors.append("Enter a date and a 24-hour time (HH:MM).")
        elif ts > fmt(now() + timedelta(minutes=5)):
            errors.append("The time can't be in the future.")
        if not details:
            errors.append("Describe what happened.")
        emp = get_db().execute("SELECT * FROM employees WHERE id = ?", (emp_id,)).fetchone() if emp_id else None
        if emp is not None and not sites.in_scope(emp["location_id"]):
            emp = None
        if kind == "onsite":
            if category not in ONSITE_TYPES:
                errors.append("Pick an activity type.")
            if emp_id and emp is None:
                errors.append("Unknown person.")
            result = None
        elif kind == "offsite":
            if category not in VERIFY_METHODS:
                errors.append("Pick how it was verified.")
            if emp is None or emp["category"] not in RESIDENT_CATEGORIES:
                errors.append("Offsite verifications need an In House or Home Detention Resident.")
            if result and result not in RESULTS:
                errors.append("Invalid result.")
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("logbook"))

        by, at = who(), fmt(now())
        db = get_db()
        site_id = sites.site_for_new_record(f.get("site_id", type=int), emp)
        cur = db.execute("""INSERT INTO logbook (ts, kind, category, employee_id, contact, details, result,
                                         result_by, result_at, created_by, created_at, location_id)
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                   (ts, kind, category, emp_id, contact, details, result,
                    by if result else None, at if result else None, by, at, site_id))
        msg = f"{KINDS[kind]} added to the Log Book."
        if result == "VERIFIED":
            msg += _mark_eta_verified(emp_id, by, at)
        db.commit()
        audit("logbook_added", "logbook", cur.lastrowid, {"kind": kind, "category": category, "ts": ts,
                                                          "employee_id": emp_id, "result": result}, site_id=site_id)
        flash(msg, "ok")
        return redirect(url_for("logbook"))

    def _mark_eta_verified(emp_id, by, at):
        """A verified offsite check also ticks Verified on the resident's open ETA entry."""
        eta.sync()
        row = get_db().execute("SELECT id FROM eta_log WHERE employee_id = ? AND returned_at IS NULL "
                               "ORDER BY left_at DESC LIMIT 1", (emp_id,)).fetchone()
        if not row:
            return ""
        get_db().execute("UPDATE eta_log SET verified = 1, verified_by = ?, verified_at = ? WHERE id = ?",
                         (by, at, row["id"]))
        return " Their ETA Log entry is now marked Verified."

    @app.post("/logbook/<int:entry_id>/result")
    @staff_required
    def logbook_result(entry_id):
        row = get_db().execute("SELECT * FROM logbook WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            abort(404)
        sites.require(row["location_id"])
        if row["kind"] != "offsite" or row["voided_at"]:
            abort(400)
        result = request.form.get("result", "") or None
        if result and result not in RESULTS:
            abort(400)
        by, at = who(), fmt(now())
        get_db().execute("UPDATE logbook SET result = ?, result_by = ?, result_at = ? WHERE id = ?",
                         (result, by, at, entry_id))
        if result == "VERIFIED" and row["employee_id"]:
            _mark_eta_verified(row["employee_id"], by, at)
        get_db().commit()
        audit("logbook_result", "logbook", entry_id, {"result": result, "before": row["result"]},
              site_id=row["location_id"])
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify({"ok": True, "result": result, "by": by, "at": at})
        return redirect(url_for("logbook"))

    @app.post("/logbook/<int:entry_id>/void")
    def logbook_void(entry_id):
        if not session.get("admin"):
            abort(403)
        row = get_db().execute("SELECT location_id FROM logbook WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            abort(404)
        sites.require(row["location_id"])
        reason = request.form.get("reason", "").strip()[:300]
        if not reason:
            flash("Give a reason for voiding the entry.", "error")
        else:
            get_db().execute("UPDATE logbook SET voided_by = ?, voided_at = ?, void_reason = ? "
                             "WHERE id = ? AND voided_at IS NULL", (actor_name(), fmt(now()), reason, entry_id))
            get_db().commit()
            audit("logbook_voided", "logbook", entry_id, {"reason": reason}, site_id=row["location_id"])
            flash("Entry voided. It stays in the Log Book, struck through.", "ok")
        return redirect(request.referrer or url_for("logbook"))
